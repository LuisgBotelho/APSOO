from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import asyncio
import os
import logging
import sqlite3
from pathlib import Path
from urllib.parse import urlencode, urlsplit
import uuid

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from src.application.use_cases import (
    AdicionarLoteUseCase, AdicionarWorkshopUseCase, CancelarInscricaoUseCase,
    ConfigurarPagamentoEventoUseCase, ConfirmarReembolsoUseCase, CriarEventoUseCase,
    ExpirarReservasUseCase, GeradorCredencialObserver, RegistrarPagamentoUseCase,
    RevisarPagamentoUseCase, RealizarCheckInUseCase, RealizarInscricaoUseCase,
)
from src.domain.exceptions import AcessoNegadoException, DomainException
from src.domain.models import Evento, Lote, StatusInscricao, StatusPagamento, Workshop
from src.domain.strategies import CalculadoraPreco, DescontoComboWorkshop, DescontoEstudante
from src.infrastructure.repositories import (
    SQLiteAuthRepository, SQLiteCheckInRepository, SQLiteCredencialRepository,
    SQLiteDatabase, SQLiteEventoRepository, SQLiteInscricaoRepository,
    SQLitePagamentoRepository,
)

DATABASE_PATH = os.environ.get("APP_DATABASE_PATH", "data/eventos.sqlite3")
db = SQLiteDatabase(DATABASE_PATH)
auth_repo = SQLiteAuthRepository(db)
evento_repo = SQLiteEventoRepository(db)
inscricao_repo = SQLiteInscricaoRepository(db, evento_repo)
credencial_repo = SQLiteCredencialRepository(db)
checkin_repo = SQLiteCheckInRepository(db)
pagamento_repo = SQLitePagamentoRepository(db)
calculadora = CalculadoraPreco([DescontoEstudante(), DescontoComboWorkshop()])
gerador_credencial = GeradorCredencialObserver(credencial_repo)
uc_inscricao = RealizarInscricaoUseCase(
    evento_repo, inscricao_repo, calculadora, db, observadores=[gerador_credencial]
)
uc_registrar_pagamento = RegistrarPagamentoUseCase(inscricao_repo, pagamento_repo, evento_repo, db)
uc_revisar_pagamento = RevisarPagamentoUseCase(
    inscricao_repo, evento_repo, pagamento_repo, [gerador_credencial], db
)
uc_confirmar_reembolso = ConfirmarReembolsoUseCase(pagamento_repo, db)
uc_criar_evento = CriarEventoUseCase(evento_repo, db)
uc_adicionar_lote = AdicionarLoteUseCase(evento_repo, db)
uc_adicionar_workshop = AdicionarWorkshopUseCase(evento_repo, db)
uc_configurar_pagamento = ConfigurarPagamentoEventoUseCase(evento_repo, db)
uc_checkin = RealizarCheckInUseCase(
    credencial_repo, checkin_repo, inscricao_repo, evento_repo, db
)
uc_cancelar = CancelarInscricaoUseCase(inscricao_repo, evento_repo, pagamento_repo, db)
uc_expirar = ExpirarReservasUseCase(inscricao_repo, evento_repo, db)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


async def expiry_worker():
    while True:
        await asyncio.sleep(5)
        try:
            await asyncio.to_thread(uc_expirar.executar, datetime.now())
        except Exception:
            logging.exception("Falha temporária ao expirar reservas; nova tentativa em 5 segundos")


@asynccontextmanager
async def lifespan(application: FastAPI):
    auth_repo.ensure_admin(os.environ.get("APP_ADMIN_PASSWORD"))
    await asyncio.to_thread(uc_expirar.executar, datetime.now())
    task = asyncio.create_task(expiry_worker())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Sistema de Inscrições para Eventos Acadêmicos",
    description="Inscrições, lotes, workshops, conferência manual de transferências e check-in.",
    lifespan=lifespan,
)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).parent / "static")),
    name="static",
)


@app.exception_handler(sqlite3.IntegrityError)
async def registro_duplicado(request: Request, exc):
    return PlainTextResponse(
        "O registro já existe ou a referência de transferência já foi utilizada.", status_code=409
    )


@app.middleware("http")
async def reject_cross_site_writes(request: Request, call_next):
    """Protege formulários contra envios iniciados por outro site."""
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        source = origin or (
            urlsplit(referer).scheme + "://" + urlsplit(referer).netloc if referer else None
        )
        expected = request.url.scheme + "://" + request.url.netloc
        if fetch_site == "cross-site" or (source and source.rstrip("/") != expected.rstrip("/")):
            return PlainTextResponse("Origem da requisição não permitida.", status_code=403)
    return await call_next(request)


def usuario_logado(request: Request):
    return auth_repo.usuario_da_sessao(request.cookies.get("sid"))


def responder_template(request: Request, nome: str, **context):
    return templates.TemplateResponse(
        request=request, name=nome, context={"request": request, "user": usuario_logado(request), **context}
    )


def redirecionar(caminho: str, mensagem: str, erro: bool = False):
    chave = "erro" if erro else "msg"
    return RedirectResponse(
        url=caminho + "?" + urlencode({chave: mensagem}), status_code=303
    )


def exigir_perfil(request: Request, perfil: str):
    user = usuario_logado(request)
    if not user:
        return redirecionar("/login", "Entre na sua conta para continuar.", True)
    if user["perfil"] != perfil:
        return PlainTextResponse("Acesso não autorizado.", status_code=403)
    return user


def criar_resposta_login(user: dict, request: Request):
    token = auth_repo.criar_sessao(user["id"])
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        "sid", token, max_age=12 * 60 * 60, httponly=True,
        secure=request.url.scheme == "https", samesite="lax", path="/",
    )
    return response


def participante_da_conta(user: dict) -> dict:
    return {
        "id": user["id"], "nome": user["nome"], "cpf": user.get("cpf", ""),
        "email": user["email"], "eh_estudante": user["eh_estudante"],
    }


@app.get("/", response_class=HTMLResponse)
def index(request: Request, msg: str = "", erro: str = ""):
    uc_expirar.executar(datetime.now())
    rows = []
    for event in evento_repo.listar_todos():
        try:
            lot = event.obter_lote_vigente(datetime.now())
        except DomainException:
            lot = None
        rows.append({
            "evento": event, "lote": lot,
            "vagas_workshops": {str(w.id): w.capacidade - w.vagas_ocupadas
                                for w in event.workshops},
        })
    return responder_template(request, "index.html", eventos=rows, msg=msg, erro=erro)


@app.get("/cadastro", response_class=HTMLResponse)
def tela_cadastro(request: Request, erro: str = ""):
    return responder_template(request, "register.html", erro=erro)


@app.post("/cadastro")
def cadastrar_participante(
    request: Request, nome: str = Form(...), email: str = Form(...),
    senha: str = Form(...), estudante: str = Form(""),
):
    try:
        auth_repo.cadastrar_participante(
            nome, email, senha, estudante=estudante.lower() in {"1", "true", "on", "sim"}
        )
        user = auth_repo.autenticar(email, senha)
        return criar_resposta_login(user, request)
    except ValueError as exc:
        return redirecionar("/cadastro", str(exc), True)
    except sqlite3.IntegrityError:
        return redirecionar("/cadastro", "Esse e-mail já está cadastrado.", True)
    except Exception:
        logging.exception("Falha ao cadastrar participante")
        return redirecionar("/cadastro", "Não foi possível criar a conta.", True)


@app.get("/login", response_class=HTMLResponse)
def tela_login(request: Request, erro: str = ""):
    return responder_template(request, "login.html", erro=erro)


@app.post("/login")
def login(request: Request, email: str = Form(...), senha: str = Form(...)):
    user = auth_repo.autenticar(email, senha)
    if user is None:
        return redirecionar("/login", "E-mail ou senha inválidos.", True)
    # Rotaciona qualquer sessão anterior para evitar fixação de sessão.
    auth_repo.encerrar_sessao(request.cookies.get("sid"))
    return criar_resposta_login(user, request)


@app.post("/logout")
def logout(request: Request):
    auth_repo.encerrar_sessao(request.cookies.get("sid"))
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie("sid", path="/")
    return response


@app.get("/eventos/novo", response_class=HTMLResponse)
def tela_novo_evento(request: Request, erro: str = ""):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    return responder_template(request, "event_new.html", erro=erro)


@app.post("/eventos")
def criar_evento(
    request: Request, nome: str = Form(...), local: str = Form(...),
    data_evento: str = Form(...), hora_inicio: str = Form(...),
    hora_fim: str = Form(...), lote_ordem: int = Form(...),
    lote_preco: str = Form(...), lote_capacidade: int = Form(...),
    lote_inicio: str = Form(...), lote_fim: str = Form(...),
    instrucoes_pagamento: str = Form(""),
):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    try:
        event_date = date.fromisoformat(data_evento)
        start_time = time.fromisoformat(hora_inicio)
        end_time = time.fromisoformat(hora_fim)
        event = Evento(
            nome.strip(), event_date, start_time, end_time, local.strip(),
            instrucoes_pagamento=instrucoes_pagamento,
        )
        lot = Lote(
            numero_ordem=lote_ordem, preco=Decimal(lote_preco), capacidade=lote_capacidade,
            inicio_venda=datetime.fromisoformat(lote_inicio),
            fim_venda=datetime.fromisoformat(lote_fim),
        )
        uc_criar_evento.executar(event, lot, datetime.now())
        return RedirectResponse(f"/eventos/{event.id}/gerenciar", status_code=303)
    except (ValueError, InvalidOperation, DomainException) as exc:
        return redirecionar("/eventos/novo", str(exc), True)


@app.get("/eventos/{event_id}/gerenciar", response_class=HTMLResponse)
def gerenciar_evento(request: Request, event_id: str, erro: str = "", msg: str = ""):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    try:
        event = evento_repo.buscar_por_id(uuid.UUID(event_id))
    except ValueError:
        event = None
    if event is None:
        return redirecionar("/", "Evento não encontrado.", True)
    return responder_template(request, "event_manage.html", evento=event, erro=erro, msg=msg)


@app.post("/eventos/{event_id}/lotes")
def adicionar_lote(
    request: Request, event_id: str, numero_ordem: int = Form(...),
    preco: str = Form(...), capacidade: int = Form(...),
    inicio_venda: str = Form(...), fim_venda: str = Form(...),
):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    try:
        lot = Lote(
            numero_ordem=numero_ordem, preco=Decimal(preco), capacidade=capacidade,
            inicio_venda=datetime.fromisoformat(inicio_venda),
            fim_venda=datetime.fromisoformat(fim_venda),
        )
        uc_adicionar_lote.executar(uuid.UUID(event_id), lot, datetime.now())
        return redirecionar(f"/eventos/{event_id}/gerenciar", "Lote adicionado.")
    except (ValueError, InvalidOperation, DomainException) as exc:
        return redirecionar(f"/eventos/{event_id}/gerenciar", str(exc), True)


@app.post("/eventos/{event_id}/workshops")
def adicionar_workshop(
    request: Request, event_id: str, titulo: str = Form(...),
    hora_inicio: str = Form(...), hora_fim: str = Form(...), capacidade: int = Form(...),
):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    try:
        workshop = Workshop(
            titulo=titulo.strip(), hora_inicio=time.fromisoformat(hora_inicio),
            hora_fim=time.fromisoformat(hora_fim), capacidade=capacidade,
        )
        uc_adicionar_workshop.executar(uuid.UUID(event_id), workshop, datetime.now())
        return redirecionar(f"/eventos/{event_id}/gerenciar", "Workshop adicionado.")
    except (ValueError, DomainException) as exc:
        return redirecionar(f"/eventos/{event_id}/gerenciar", str(exc), True)


@app.post("/eventos/{event_id}/pagamento-config")
def configurar_pagamento_evento(request: Request, event_id: str, instrucoes_pagamento: str = Form(...)):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    try:
        uc_configurar_pagamento.executar(uuid.UUID(event_id), instrucoes_pagamento, datetime.now())
        return redirecionar(f"/eventos/{event_id}/gerenciar", "Dados de recebimento atualizados.")
    except (ValueError, DomainException) as exc:
        return redirecionar(f"/eventos/{event_id}/gerenciar", str(exc), True)


@app.get("/eventos/{event_id}/inscrever", response_class=HTMLResponse)
def tela_inscricao(request: Request, event_id: str, erro: str = ""):
    user = exigir_perfil(request, "participant")
    if not isinstance(user, dict):
        return user
    uc_expirar.executar(datetime.now())
    try:
        event = evento_repo.buscar_por_id(uuid.UUID(event_id))
    except ValueError:
        event = None
    if event is None:
        return redirecionar("/", "Evento não encontrado.", True)
    try:
        lot = event.obter_lote_vigente(datetime.now())
        if lot.preco > 0 and not event.instrucoes_pagamento.strip():
            raise DomainException("A organização precisa configurar os dados de pagamento antes das inscrições.")
    except DomainException as exc:
        return redirecionar("/", str(exc), True)
    return responder_template(request, "enroll.html", evento=event, lote=lot, erro=erro)


@app.post("/eventos/{event_id}/inscricoes")
def realizar_inscricao(
    request: Request, event_id: str,
    workshops: list[str] = Form(default=[]),
):
    user = exigir_perfil(request, "participant")
    if not isinstance(user, dict):
        return user
    try:
        ids = [uuid.UUID(value) for value in workshops]
        item = uc_inscricao.executar(
            uuid.UUID(event_id), participante_da_conta(user), ids, datetime.now()
        )
        mensagem = "Inscrição gratuita confirmada e credencial emitida." if item.valor_final == 0 else \
            f"Reserva criada. O recebimento precisa ser conferido pela organização antes de {item.expira_em:%H:%M}."
        return redirecionar("/minhas-inscricoes", mensagem)
    except (ValueError, DomainException) as exc:
        return redirecionar("/", str(exc), True)


@app.get("/minhas-inscricoes", response_class=HTMLResponse)
def minhas_inscricoes(request: Request, msg: str = "", erro: str = ""):
    user = exigir_perfil(request, "participant")
    if not isinstance(user, dict):
        return user
    uc_expirar.executar(datetime.now())
    registrations = inscricao_repo.listar_por_participante(uuid.UUID(user["id"]))
    rows = [{
        "inscricao": item,
        "credencial": credencial_repo.buscar_por_inscricao(item.id),
        "pagamentos": pagamento_repo.listar_por_inscricao(item.id),
    } for item in registrations]
    return responder_template(request, "registrations.html", registros=rows,
                              organizer=False, msg=msg, erro=erro)


@app.get("/organizacao/inscricoes", response_class=HTMLResponse)
def inscricoes_da_organizacao(request: Request, msg: str = "", erro: str = ""):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    uc_expirar.executar(datetime.now())
    rows = [{
        "inscricao": item,
        "credencial": None,
        "pagamentos": pagamento_repo.listar_por_inscricao(item.id),
    } for item in inscricao_repo.listar_todos()]
    return responder_template(request, "registrations.html", registros=rows,
                              organizer=True, msg=msg, erro=erro)


@app.post("/inscricoes/{inscricao_id}/pagamento")
def informar_pagamento(
    request: Request, inscricao_id: str, referencia: str = Form(...),
    valor_pago: str = Form(...),
):
    user = exigir_perfil(request, "participant")
    if not isinstance(user, dict):
        return user
    try:
        uc_registrar_pagamento.executar(
            uuid.UUID(inscricao_id), user, referencia, valor_pago, datetime.now()
        )
        return redirecionar("/minhas-inscricoes", "Referência registrada. Aguarde a conferência do recebimento pela organização.")
    except AcessoNegadoException as exc:
        return PlainTextResponse(str(exc), status_code=403)
    except (ValueError, DomainException) as exc:
        return redirecionar("/minhas-inscricoes", str(exc), True)


@app.post("/pagamentos/{pagamento_id}/revisao")
def revisar_pagamento(
    request: Request, pagamento_id: str, decisao: str = Form(...), motivo: str = Form(""),
):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    try:
        if decisao not in {"aprovar", "rejeitar"}:
            raise DomainException("Decisão de conferência inválida.")
        pagamento = uc_revisar_pagamento.executar(
            uuid.UUID(pagamento_id), user, decisao == "aprovar", motivo, datetime.now()
        )
        if pagamento.status == StatusPagamento.REEMBOLSO_PENDENTE:
            mensagem = "Recebimento confirmado após o prazo. Devolução pendente; não foi emitida credencial."
        elif pagamento.status == StatusPagamento.APROVADO:
            mensagem = "Recebimento conferido. Inscrição confirmada e credencial emitida."
        else:
            mensagem = "Informação de transferência rejeitada. O motivo está disponível ao participante."
        return redirecionar("/organizacao/inscricoes", mensagem)
    except AcessoNegadoException as exc:
        return PlainTextResponse(str(exc), status_code=403)
    except (ValueError, DomainException) as exc:
        return redirecionar("/organizacao/inscricoes", str(exc), True)


@app.post("/pagamentos/{pagamento_id}/reembolso")
def confirmar_reembolso(
    request: Request, pagamento_id: str, referencia_estorno: str = Form(...),
):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    try:
        uc_confirmar_reembolso.executar(
            uuid.UUID(pagamento_id), user, referencia_estorno, datetime.now()
        )
        return redirecionar("/organizacao/inscricoes", "Comprovante da devolução efetuada registrado.")
    except AcessoNegadoException as exc:
        return PlainTextResponse(str(exc), status_code=403)
    except (ValueError, DomainException) as exc:
        return redirecionar("/organizacao/inscricoes", str(exc), True)


@app.post("/inscricoes/{inscricao_id}/cancelar")
def cancelar_inscricao(request: Request, inscricao_id: str):
    user = usuario_logado(request)
    if not user:
        return redirecionar("/login", "Entre na sua conta para continuar.", True)
    try:
        item = inscricao_repo.buscar_por_id(uuid.UUID(inscricao_id))
        if item is None:
            raise DomainException("Inscrição não encontrada.")
        if user["perfil"] == "participant" and str(item.participante.id) != user["id"]:
            return PlainTextResponse("Acesso não autorizado.", status_code=403)
        if user["perfil"] not in {"participant", "organizer"}:
            return PlainTextResponse("Acesso não autorizado.", status_code=403)
        refund = uc_cancelar.executar(item.id, datetime.now())
        message = "Inscrição cancelada; devolução solicitada à organização, ainda pendente de execução." if refund else \
                  "Inscrição cancelada sem estorno; vaga liberada."
        destination = "/minhas-inscricoes" if user["perfil"] == "participant" else "/organizacao/inscricoes"
        return redirecionar(destination, message)
    except (ValueError, DomainException) as exc:
        destination = "/minhas-inscricoes" if user["perfil"] == "participant" else "/organizacao/inscricoes"
        return redirecionar(destination, str(exc), True)


@app.get("/checkin", response_class=HTMLResponse)
def tela_checkin(request: Request, msg: str = "", erro: str = ""):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    return responder_template(request, "checkin.html", msg=msg, erro=erro)


@app.post("/checkin")
def realizar_checkin(request: Request, token: str = Form(...)):
    user = exigir_perfil(request, "organizer")
    if not isinstance(user, dict):
        return user
    try:
        now = datetime.now()
        uc_checkin.executar(token.strip(), now.date(), now)
        return redirecionar("/checkin", "Check-in confirmado.")
    except DomainException as exc:
        return redirecionar("/checkin", str(exc), True)


@app.get("/health")
def health():
    return {"status": "ok"}

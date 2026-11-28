"""Rotas e HTML reais com sessões SQLite, sem abrir sockets ou banco de produção."""
from datetime import datetime, timedelta
import importlib
from types import SimpleNamespace
import sys
import uuid

import pytest
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from conftest import Ambiente
from src.domain.models import StatusInscricao, StatusPagamento


@pytest.fixture
def web(monkeypatch, tmp_path):
    # O módulo inicializa seus repositórios no import; o caminho deve ser definido antes.
    monkeypatch.setenv("APP_DATABASE_PATH", str(tmp_path / "web.sqlite3"))
    nome_modulo = "src.presentation.app"
    modulo = importlib.reload(sys.modules[nome_modulo]) if nome_modulo in sys.modules else importlib.import_module(nome_modulo)
    agora = datetime(2026, 10, 15, 10)

    class RelogioFixo(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is None
            return agora

    monkeypatch.setattr(modulo, "datetime", RelogioFixo)
    contexto = Ambiente(
        modulo.db, modulo.evento_repo, modulo.inscricao_repo, modulo.credencial_repo,
        modulo.checkin_repo, modulo.pagamento_repo, agora,
    )
    senha = "senha-segura-para-testes-123"
    modulo.auth_repo.ensure_admin(senha)
    modulo.auth_repo.cadastrar_participante("Ana", "ana@example.com", senha)
    modulo.auth_repo.cadastrar_participante("Bruno", "bruno@example.com", senha)
    contas = {
        "organizador": modulo.auth_repo.autenticar("admin@eventos.local", senha),
        "ana": modulo.auth_repo.autenticar("ana@example.com", senha),
        "bruno": modulo.auth_repo.autenticar("bruno@example.com", senha),
    }
    tokens = {chave: modulo.auth_repo.criar_sessao(conta["id"]) for chave, conta in contas.items()}
    contexto.organizador = contas["organizador"]

    def requisicao(conta=None, path="/", method="GET", headers=()):
        cabecalhos = [(b"host", b"testserver"), *headers]
        if conta:
            cabecalhos.append((b"cookie", f"sid={tokens[conta]}".encode()))
        return Request({
            "type": "http", "scheme": "http", "method": method,
            "path": path, "raw_path": path.encode(), "root_path": "",
            "query_string": b"", "headers": cabecalhos,
            "server": ("testserver", 80), "client": ("127.0.0.1", 12345),
            "app": modulo.app,
        })

    yield SimpleNamespace(modulo=modulo, contexto=contexto, contas=contas, request=requisicao)
    modulo.db.close()


def reservar(web, conta="ana"):
    evento = web.contexto.criar_evento()
    participante = web.contas[conta]
    inscricao = web.contexto.inscrever.executar(
        evento.id, participante, [evento.workshops[0].id], web.contexto.agora,
    )
    return evento, inscricao


def test_rotas_financeiras_e_checkin_recusam_perfil_participante(web):
    request = web.request("ana", method="POST")
    inexistente = str(uuid.uuid4())
    assert web.modulo.revisar_pagamento(request, inexistente, "aprovar", "").status_code == 403
    assert web.modulo.confirmar_reembolso(request, inexistente, "DEV-001").status_code == 403
    assert web.modulo.realizar_checkin(request, "token").status_code == 403
    assert web.modulo.inscricoes_da_organizacao(request).status_code == 403


def test_usuario_anonimo_e_redirecionado_ao_login(web):
    response = web.modulo.minhas_inscricoes(web.request())
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?")


def test_pagamento_de_outra_pessoa_e_recusado_pela_rota(web):
    evento, inscricao = reservar(web)
    response = web.modulo.informar_pagamento(
        web.request("bruno", method="POST"), str(inscricao.id), "PIX-001", "100.00",
    )
    assert response.status_code == 403
    assert web.contexto.pagamentos.listar_todos() == []


def test_fluxo_web_exige_conferencia_da_organizacao_antes_da_credencial(web):
    evento, inscricao = reservar(web)
    response = web.modulo.informar_pagamento(
        web.request("ana", method="POST"), str(inscricao.id), "PIX-WEB-001", "100.00",
    )
    assert response.status_code == 303
    pagamento = web.contexto.pagamentos.listar_por_inscricao(inscricao.id)[0]
    assert pagamento.status == StatusPagamento.EM_ANALISE
    assert web.contexto.credenciais.buscar_por_inscricao(inscricao.id) is None
    html = web.modulo.minhas_inscricoes(web.request("ana", "/minhas-inscricoes")).body.decode()
    assert "Recebimento em conferência" in html
    assert 'value="aprovar"' not in html
    assert 'href="/organizacao/inscricoes"' not in html
    assert 'href="/minhas-inscricoes"' in html

    painel = web.modulo.inscricoes_da_organizacao(
        web.request("organizador", "/organizacao/inscricoes"),
    ).body.decode()
    assert f'action="/pagamentos/{pagamento.id}/revisao"' in painel
    assert 'value="aprovar"' in painel
    response = web.modulo.revisar_pagamento(
        web.request("organizador", method="POST"), str(pagamento.id), "aprovar", "Extrato conferido",
    )
    assert response.status_code == 303
    assert web.contexto.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.CONFIRMED
    credencial = web.contexto.credenciais.buscar_por_inscricao(inscricao.id)
    html = web.modulo.minhas_inscricoes(web.request("ana", "/minhas-inscricoes")).body.decode()
    assert credencial.token in html


def test_cancelamento_oculta_token_e_devolucao_aparece_apos_registro_da_organizacao(web):
    evento, inscricao = reservar(web)
    pagamento = web.contexto.aprovar(inscricao, web.contas["ana"], web.contexto.agora)
    credencial = web.contexto.credenciais.buscar_por_inscricao(inscricao.id)
    negado = web.modulo.cancelar_inscricao(web.request("bruno", method="POST"), str(inscricao.id))
    assert negado.status_code == 403
    response = web.modulo.cancelar_inscricao(web.request("ana", method="POST"), str(inscricao.id))
    assert response.status_code == 303
    html = web.modulo.minhas_inscricoes(web.request("ana", "/minhas-inscricoes")).body.decode()
    assert "Credencial revogada" in html
    assert credencial.token not in html
    assert "Devolução pendente" in html
    assert 'name="referencia_estorno"' not in html

    painel = web.modulo.inscricoes_da_organizacao(
        web.request("organizador", "/organizacao/inscricoes"),
    ).body.decode()
    assert f'action="/pagamentos/{pagamento.id}/reembolso"' in painel
    response = web.modulo.confirmar_reembolso(
        web.request("organizador", method="POST"), str(pagamento.id), "DEV-WEB-001",
    )
    assert response.status_code == 303
    html = web.modulo.minhas_inscricoes(web.request("ana", "/minhas-inscricoes")).body.decode()
    assert "Devolução registrada" in html
    assert "DEV-WEB-001" in html


def test_pagina_do_participante_nao_expoe_inscricoes_de_outro_usuario(web):
    evento, inscricao = reservar(web, "bruno")
    html = web.modulo.minhas_inscricoes(web.request("ana", "/minhas-inscricoes")).body.decode()
    assert "bruno@example.com" not in html
    assert str(inscricao.id) not in html


def test_formulario_de_evento_com_fuso_retorna_validacao_sem_criar_evento(web):
    response = web.modulo.criar_evento(
        request=web.request("organizador", method="POST"), nome="Evento", local="Auditório",
        data_evento="2026-10-20", hora_inicio="09:00", hora_fim="18:00",
        lote_ordem=1, lote_preco="100", lote_capacidade=5,
        lote_inicio="2026-10-14T10:00:00+00:00", lote_fim="2026-10-16T10:00:00",
        instrucoes_pagamento="Conta do organizador.",
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/eventos/novo?erro=")
    assert web.contexto.eventos.listar_todos() == []


def test_dados_de_eventos_e_mensagens_sao_escapados_no_html(web):
    evento = web.contexto.criar_evento()
    evento.nome = '<script>alert("evento")</script>'
    web.contexto.eventos.salvar(evento)
    html = web.modulo.index(web.request(), msg='<script>alert("mensagem")</script>').body.decode()
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_middleware_recusa_envio_de_formulario_iniciado_em_outro_site(web):
    chamado = False

    async def proximo(request):
        nonlocal chamado
        chamado = True
        return PlainTextResponse("ok")

    request = web.request("ana", method="POST", headers=[(b"origin", b"https://site-externo.example")])
    # A recusa deve ocorrer antes de qualquer await; isso também evita sockets
    # internos de um laço de eventos em ambientes de execução com rede restrita.
    coroutine = web.modulo.reject_cross_site_writes(request, proximo)
    with pytest.raises(StopIteration) as encerramento:
        coroutine.send(None)
    response = encerramento.value.value
    assert response.status_code == 403
    assert chamado is False

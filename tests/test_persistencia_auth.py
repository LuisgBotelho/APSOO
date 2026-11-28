"""Persistência, migração, concorrência e autenticação em arquivos temporários."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import hashlib
import sqlite3
import uuid

import pytest

from conftest import Ambiente, criar_repositorios_sqlite
from src.application.use_cases import RealizarInscricaoUseCase, RevisarPagamentoUseCase
from src.domain.exceptions import DomainException
from src.domain.models import Lote, StatusInscricao, StatusPagamento
from src.domain.strategies import CalculadoraPreco
from src.infrastructure.repositories import SQLiteAuthRepository, SQLiteDatabase, SQLitePagamentoRepository


def ambiente_sqlite(path):
    return Ambiente(*criar_repositorios_sqlite(path), agora=datetime(2026, 10, 15, 10))


def test_inscricao_credencial_e_auditoria_financeira_sobrevivem_a_reabertura(tmp_path):
    path = tmp_path / "eventos.sqlite3"
    ambiente = ambiente_sqlite(path)
    evento = ambiente.criar_evento()
    evento.instrucoes_pagamento = "Transferência para a conta do organizador."
    ambiente.eventos.salvar(evento)
    participante = ambiente.participante()
    inscricao = ambiente.inscrever.executar(
        evento.id, participante, [evento.workshops[0].id], ambiente.agora,
    )
    pagamento = ambiente.aprovar(inscricao, participante)
    credencial = ambiente.credenciais.buscar_por_inscricao(inscricao.id)
    ambiente.database.close()

    reaberto = ambiente_sqlite(path)
    salvo = reaberto.inscricoes.buscar_por_id(inscricao.id)
    recebido = reaberto.pagamentos.buscar_por_id(pagamento.id)
    assert salvo.status == StatusInscricao.CONFIRMED
    assert salvo.evento.instrucoes_pagamento == evento.instrucoes_pagamento
    assert salvo.evento.lotes[0].vagas_ocupadas == 1
    assert salvo.evento.workshops[0].vagas_ocupadas == 1
    assert recebido.status == StatusPagamento.APROVADO
    assert recebido.valor_pago == Decimal("100")
    assert recebido.referencia.startswith("PIX-")
    assert str(recebido.revisado_por) == ambiente.organizador["id"]
    assert reaberto.credenciais.buscar_por_token(credencial.token).id == credencial.id
    reaberto.database.close()


def test_ativacao_antecipada_do_lote_sobrevive_a_reabertura(tmp_path):
    path = tmp_path / "lotes.sqlite3"
    ambiente = ambiente_sqlite(path)
    evento = ambiente.criar_evento(capacidade=1)
    primeiro = evento.lotes[0]
    segundo = Lote(2, Decimal("120"), 2, primeiro.fim_venda,
                   primeiro.fim_venda + timedelta(days=1))
    evento.adicionar_lote(segundo)
    ambiente.eventos.salvar(evento)
    ambiente.inscrever.executar(evento.id, ambiente.participante(), [], ambiente.agora)
    ambiente.database.close()

    reaberto = ambiente_sqlite(path)
    salvo = reaberto.eventos.buscar_por_id(evento.id)
    assert salvo.lotes[1].aberto_em == ambiente.agora
    assert salvo.obter_lote_vigente(ambiente.agora).id == segundo.id
    reaberto.database.close()


def test_cancelamento_e_devolucao_persistem_etapas_e_referencias_separadas(tmp_path):
    path = tmp_path / "reembolso.sqlite3"
    ambiente = ambiente_sqlite(path)
    evento = ambiente.criar_evento()
    participante = ambiente.participante()
    inscricao = ambiente.inscrever.executar(evento.id, participante, [], ambiente.agora)
    pagamento = ambiente.aprovar(inscricao, participante)
    ambiente.cancelar.executar(inscricao.id, ambiente.agora + timedelta(minutes=10))
    ambiente.database.close()

    reaberto = ambiente_sqlite(path)
    assert reaberto.pagamentos.buscar_por_id(pagamento.id).status == StatusPagamento.REEMBOLSO_PENDENTE
    reaberto.reembolsar.executar(
        pagamento.id, reaberto.organizador, "DEVOLUCAO-PIX-001", ambiente.agora + timedelta(minutes=11),
    )
    reaberto.database.close()

    final = ambiente_sqlite(path)
    salvo = final.pagamentos.buscar_por_id(pagamento.id)
    assert salvo.status == StatusPagamento.ESTORNADO
    assert salvo.referencia == pagamento.referencia
    assert salvo.referencia_estorno == "DEVOLUCAO-PIX-001"
    assert str(salvo.estornado_por) == reaberto.organizador["id"]
    assert final.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.CANCELLED
    assert final.eventos.buscar_por_id(evento.id).lotes[0].vagas_ocupadas == 0
    final.database.close()


def test_ultima_vaga_nao_e_vendida_duas_vezes_em_requisicoes_concorrentes(tmp_path):
    ambiente = ambiente_sqlite(tmp_path / "concorrencia.sqlite3")
    evento = ambiente.criar_evento(capacidade=1)

    def tentar_inscricao(_):
        try:
            return ambiente.inscrever.executar(
                evento.id, ambiente.participante(), [evento.workshops[0].id], ambiente.agora,
            ).id
        except DomainException:
            return None

    with ThreadPoolExecutor(max_workers=6) as executor:
        resultados = list(executor.map(tentar_inscricao, range(6)))

    assert sum(item is not None for item in resultados) == 1
    assert len(ambiente.inscricoes.listar_todos()) == 1
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert salvo.lotes[0].vagas_ocupadas == 1
    assert salvo.workshops[0].vagas_ocupadas == 1
    ambiente.database.close()


class ObserverComFalha:
    def notificar(self, evento):
        raise RuntimeError("Falha de emissão para verificar rollback")


def test_falha_ao_emitir_credencial_nao_aprova_pagamento_parcialmente(tmp_path):
    ambiente = ambiente_sqlite(tmp_path / "rollback.sqlite3")
    evento = ambiente.criar_evento()
    participante = ambiente.participante()
    inscricao = ambiente.inscrever.executar(evento.id, participante, [], ambiente.agora)
    pagamento = ambiente.registrar.executar(
        inscricao.id, participante, "PIX-001", inscricao.valor_final, ambiente.agora,
    )
    revisar = RevisarPagamentoUseCase(
        ambiente.inscricoes, ambiente.eventos, ambiente.pagamentos,
        [ObserverComFalha()], ambiente.database,
    )

    with pytest.raises(RuntimeError, match="Falha de emissão"):
        revisar.executar(pagamento.id, ambiente.organizador, True, "", ambiente.agora)

    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.PENDING_PAYMENT
    assert ambiente.pagamentos.buscar_por_id(pagamento.id).status == StatusPagamento.EM_ANALISE
    assert ambiente.credenciais.buscar_por_inscricao(inscricao.id) is None
    ambiente.database.close()


def test_falha_em_inscricao_gratuita_nao_deixa_vaga_reservada(tmp_path):
    ambiente = ambiente_sqlite(tmp_path / "gratuito.sqlite3")
    evento = ambiente.criar_evento(preco=Decimal("0"))
    inscrever = RealizarInscricaoUseCase(
        ambiente.eventos, ambiente.inscricoes, CalculadoraPreco(), ambiente.database,
        observadores=[ObserverComFalha()],
    )

    with pytest.raises(RuntimeError, match="Falha de emissão"):
        inscrever.executar(evento.id, ambiente.participante(), [], ambiente.agora)

    assert ambiente.inscricoes.listar_todos() == []
    assert ambiente.eventos.buscar_por_id(evento.id).lotes[0].vagas_ocupadas == 0
    ambiente.database.close()


def test_migracao_do_banco_antigo_preserva_pagamentos_existentes(tmp_path):
    path = tmp_path / "legado.sqlite3"
    pagamento_id, inscricao_id = uuid.uuid4(), uuid.uuid4()
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE payments(id TEXT PRIMARY KEY, registration_id TEXT NOT NULL, "
                     "status TEXT NOT NULL, processed_at TEXT NOT NULL, amount TEXT NOT NULL)")
        conn.execute("INSERT INTO payments VALUES(?,?,?,?,?)", (
            str(pagamento_id), str(inscricao_id), "APROVADO", "2026-10-15T10:00:00", "100.00",
        ))

    database = SQLiteDatabase(str(path))
    pagamento = SQLitePagamentoRepository(database).buscar_por_id(pagamento_id)
    assert pagamento.id == pagamento_id
    assert pagamento.valor_pago == Decimal("100")
    assert pagamento.status == StatusPagamento.APROVADO
    assert pagamento.referencia == ""
    database.close()

    database2 = SQLiteDatabase(str(path))
    assert len(SQLitePagamentoRepository(database2).listar_todos()) == 1
    database2.close()


def test_sqlite_em_memoria_mantem_estado_entre_conexoes_e_isola_instancias():
    primeiro, segundo = SQLiteDatabase(":memory:"), SQLiteDatabase(":memory:")
    primeiro.execute("INSERT INTO events(id,payload) VALUES(?,?)", ("um", "{}"))
    assert primeiro.fetchone("SELECT id FROM events")["id"] == "um"
    assert segundo.fetchone("SELECT id FROM events") is None
    primeiro.close()
    segundo.close()


def test_senhas_sao_hashes_e_sessao_pode_ser_revogada(tmp_path):
    database = SQLiteDatabase(str(tmp_path / "auth.sqlite3"))
    auth = SQLiteAuthRepository(database)
    senha = "senha-super-forte-123"
    user_id = auth.cadastrar_participante("Ana", "ANA@example.com", senha, estudante=True)
    row = database.fetchone("SELECT password_hash FROM users WHERE id=?", (str(user_id),))
    assert senha not in row["password_hash"]
    assert auth.autenticar("ana@example.com", "senha-errada") is None
    usuario = auth.autenticar("ana@example.com", senha)
    assert usuario["id"] == user_id
    assert usuario["perfil"] == "participant"

    token = auth.criar_sessao(user_id)
    salvo = database.fetchone("SELECT token_digest FROM sessions")["token_digest"]
    assert token != salvo
    assert salvo == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert auth.usuario_da_sessao(token)["id"] == user_id
    assert auth.usuario_da_sessao(str(user_id)) is None
    auth.encerrar_sessao(token)
    assert auth.usuario_da_sessao(token) is None
    database.close()


def test_senha_minima_cadastro_duplicado_e_bootstrap_de_organizador(tmp_path):
    database = SQLiteDatabase(str(tmp_path / "bootstrap.sqlite3"))
    auth = SQLiteAuthRepository(database)
    with pytest.raises(ValueError):
        auth.cadastrar_participante("Ana", "ana@example.com", "curta")
    with pytest.raises(RuntimeError):
        auth.ensure_admin(None)
    auth.ensure_admin("senha-de-admin-forte-123")
    auth.ensure_admin(None)
    assert auth.autenticar("admin@eventos.local", "senha-de-admin-forte-123")["perfil"] == "organizer"
    auth.cadastrar_participante("Ana", "ana@example.com", "senha-super-forte-123")
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        auth.cadastrar_participante("Outra Ana", "ANA@example.com", "outra-senha-forte-123")
    database.close()

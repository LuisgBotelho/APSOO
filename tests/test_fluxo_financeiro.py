"""A referência informada pelo participante nunca aprova seu próprio pagamento."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import uuid

import pytest

from src.domain.exceptions import CheckInInvalidoException, DomainException
from src.domain.models import StatusInscricao, StatusPagamento


def inscricao_paga_pendente(ambiente):
    evento = ambiente.criar_evento()
    participante = ambiente.participante()
    inscricao = ambiente.inscrever.executar(
        evento.id, participante, [evento.workshops[0].id], ambiente.agora,
    )
    return evento, participante, inscricao


def test_informar_transferencia_nao_confirma_inscricao_nem_emite_credencial(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    pagamento = ambiente.registrar.executar(
        inscricao.id, participante, "PIX-001", inscricao.valor_final, ambiente.agora,
    )

    assert pagamento.status == StatusPagamento.EM_ANALISE
    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.PENDING_PAYMENT
    assert ambiente.credenciais.buscar_por_inscricao(inscricao.id) is None
    assert len(ambiente.pagamentos.listar_por_inscricao(inscricao.id)) == 1


def test_somente_organizador_confirma_recebimento_e_gera_uma_credencial(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    pagamento = ambiente.registrar.executar(
        inscricao.id, participante, "PIX-001", inscricao.valor_final, ambiente.agora,
    )

    with pytest.raises(DomainException):
        ambiente.revisar.executar(pagamento.id, participante, True, "", ambiente.agora)
    assert ambiente.credenciais.buscar_por_inscricao(inscricao.id) is None

    aprovado = ambiente.revisar.executar(
        pagamento.id, ambiente.organizador, True, "Recebimento conferido", ambiente.agora,
    )
    assert aprovado.status == StatusPagamento.APROVADO
    assert str(aprovado.revisado_por) == ambiente.organizador["id"]
    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.CONFIRMED
    credencial = ambiente.credenciais.buscar_por_inscricao(inscricao.id)
    assert credencial is not None
    assert len(credencial.token) >= 40

    with pytest.raises(DomainException):
        ambiente.revisar.executar(pagamento.id, ambiente.organizador, True, "", ambiente.agora)
    assert ambiente.credenciais.buscar_por_inscricao(inscricao.id).id == credencial.id


def test_participante_nao_pode_informar_pagamento_de_outra_pessoa(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    with pytest.raises(DomainException):
        ambiente.registrar.executar(
            inscricao.id, ambiente.participante("Outra pessoa"), "PIX-001",
            inscricao.valor_final, ambiente.agora,
        )
    assert ambiente.pagamentos.listar_todos() == []


@pytest.mark.parametrize("valor", [Decimal("0"), Decimal("-1"), Decimal("99.99"),
                                    Decimal("100.001"), Decimal("NaN"), Decimal("Infinity")])
def test_valor_informado_deve_ser_monetario_e_igual_ao_total(ambiente, valor):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    with pytest.raises(DomainException):
        ambiente.registrar.executar(inscricao.id, participante, "PIX-001", valor, ambiente.agora)
    assert ambiente.pagamentos.listar_todos() == []
    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.PENDING_PAYMENT


def test_referencia_ja_utilizada_nao_pode_confirmar_duas_pessoas(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    ambiente.registrar.executar(
        inscricao.id, participante, " PIX-ABC123 ", inscricao.valor_final, ambiente.agora,
    )
    outra_pessoa = ambiente.participante("Bruno")
    outra = ambiente.inscrever.executar(evento.id, outra_pessoa, [], ambiente.agora)

    with pytest.raises(DomainException):
        ambiente.registrar.executar(
            outra.id, outra_pessoa, "pix-abc123", outra.valor_final, ambiente.agora,
        )
    assert len(ambiente.pagamentos.listar_todos()) == 1


def test_referencia_vazia_e_registro_financeiro_duplicado_sao_rejeitados(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    with pytest.raises(DomainException):
        ambiente.registrar.executar(inscricao.id, participante, " ", inscricao.valor_final, ambiente.agora)
    ambiente.registrar.executar(
        inscricao.id, participante, "PIX-001", inscricao.valor_final, ambiente.agora,
    )
    with pytest.raises(DomainException):
        ambiente.registrar.executar(
            inscricao.id, participante, "PIX-002", inscricao.valor_final, ambiente.agora,
        )
    assert len(ambiente.pagamentos.listar_por_inscricao(inscricao.id)) == 1


def test_rejeicao_exige_motivo_e_nao_altera_status_quando_vazio(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    pagamento = ambiente.registrar.executar(
        inscricao.id, participante, "PIX-001", inscricao.valor_final, ambiente.agora,
    )
    with pytest.raises(DomainException):
        ambiente.revisar.executar(pagamento.id, ambiente.organizador, False, " ", ambiente.agora)
    assert ambiente.pagamentos.buscar_por_id(pagamento.id).status == StatusPagamento.EM_ANALISE


def test_rejeicao_preserva_historico_e_permite_nova_referencia_antes_do_prazo(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    primeiro = ambiente.registrar.executar(
        inscricao.id, participante, "PIX-INCORRETO", inscricao.valor_final, ambiente.agora,
    )
    rejeitado = ambiente.revisar.executar(
        primeiro.id, ambiente.organizador, False, "Referência não localizada", ambiente.agora,
    )
    assert rejeitado.status == StatusPagamento.REJEITADO
    assert rejeitado.motivo == "Referência não localizada"
    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.PENDING_PAYMENT
    assert ambiente.credenciais.buscar_por_inscricao(inscricao.id) is None

    segundo = ambiente.registrar.executar(
        inscricao.id, participante, "PIX-CORRETO", inscricao.valor_final,
        ambiente.agora + timedelta(minutes=1),
    )
    ambiente.revisar.executar(
        segundo.id, ambiente.organizador, True, "Conferido", ambiente.agora + timedelta(minutes=2),
    )
    historico = {item.id: item.status for item in ambiente.pagamentos.listar_por_inscricao(inscricao.id)}
    assert historico == {primeiro.id: StatusPagamento.REJEITADO, segundo.id: StatusPagamento.APROVADO}


def test_recebimento_conferido_no_limite_de_expiracao_solicita_devolucao(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    pagamento = ambiente.registrar.executar(
        inscricao.id, participante, "PIX-001", inscricao.valor_final, ambiente.agora,
    )

    resultado = ambiente.revisar.executar(
        pagamento.id, ambiente.organizador, True, "Conferido após o prazo", inscricao.expira_em,
    )

    assert resultado.status == StatusPagamento.REEMBOLSO_PENDENTE
    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.EXPIRED
    assert ambiente.credenciais.buscar_por_inscricao(inscricao.id) is None
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert salvo.lotes[0].vagas_ocupadas == 0
    assert salvo.workshops[0].vagas_ocupadas == 0


def test_transferencia_tardia_e_registrada_para_reconciliacao_sem_recriar_vaga(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    tarde = inscricao.expira_em + timedelta(minutes=1)
    pagamento = ambiente.registrar.executar(
        inscricao.id, participante, "PIX-TARDIO", inscricao.valor_final, tarde,
    )
    assert pagamento.status == StatusPagamento.EM_ANALISE
    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.EXPIRED
    assert ambiente.eventos.buscar_por_id(evento.id).lotes[0].vagas_ocupadas == 0

    resultado = ambiente.revisar.executar(
        pagamento.id, ambiente.organizador, True, "Valor recebido", tarde,
    )
    assert resultado.status == StatusPagamento.REEMBOLSO_PENDENTE
    assert ambiente.credenciais.buscar_por_inscricao(inscricao.id) is None


@pytest.mark.parametrize("antecedencia,reembolso", [
    (timedelta(hours=48), True),
    (timedelta(hours=48) - timedelta(microseconds=1), False),
])
def test_rn03_corte_de_48_horas_solicita_reembolso_sem_marcar_estorno_efetuado(
    ambiente, antecedencia, reembolso,
):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    pagamento = ambiente.aprovar(inscricao, participante)
    momento = datetime.combine(evento.data_evento, evento.hora_inicio) - antecedencia

    assert ambiente.cancelar.executar(inscricao.id, momento) is reembolso
    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.CANCELLED
    salvo = ambiente.pagamentos.buscar_por_id(pagamento.id)
    esperado = StatusPagamento.REEMBOLSO_PENDENTE if reembolso else StatusPagamento.APROVADO
    assert salvo.status == esperado
    assert not salvo.referencia_estorno
    assert ambiente.eventos.buscar_por_id(evento.id).lotes[0].vagas_ocupadas == 0


def test_somente_organizador_registra_devolucao_com_referencia_unica(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    pagamento = ambiente.aprovar(inscricao, participante)
    ambiente.cancelar.executar(inscricao.id, ambiente.agora + timedelta(minutes=10))

    with pytest.raises(DomainException):
        ambiente.reembolsar.executar(pagamento.id, participante, "DEVOLUCAO-001", ambiente.agora)
    with pytest.raises(DomainException):
        ambiente.reembolsar.executar(pagamento.id, ambiente.organizador, " ", ambiente.agora)

    estornado = ambiente.reembolsar.executar(
        pagamento.id, ambiente.organizador, "DEVOLUCAO-001", ambiente.agora + timedelta(minutes=11),
    )
    assert estornado.status == StatusPagamento.ESTORNADO
    assert estornado.referencia_estorno == "DEVOLUCAO-001"
    assert str(estornado.estornado_por) == ambiente.organizador["id"]
    with pytest.raises(DomainException):
        ambiente.reembolsar.executar(pagamento.id, ambiente.organizador, "DEVOLUCAO-002", ambiente.agora)


def test_credencial_cancelada_e_recusada_no_checkin(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    ambiente.aprovar(inscricao, participante)
    credencial = ambiente.credenciais.buscar_por_inscricao(inscricao.id)
    ambiente.cancelar.executar(inscricao.id, ambiente.agora + timedelta(minutes=10))

    with pytest.raises(CheckInInvalidoException):
        ambiente.checkin.executar(credencial.token, evento.data_evento, datetime(2026, 10, 20, 9))


def test_rn05_checkin_exige_data_correta_token_valido_e_uso_unico(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    ambiente.aprovar(inscricao, participante)
    credencial = ambiente.credenciais.buscar_por_inscricao(inscricao.id)
    with pytest.raises(CheckInInvalidoException):
        ambiente.checkin.executar("token-inexistente", evento.data_evento, datetime(2026, 10, 20, 9))
    with pytest.raises(CheckInInvalidoException):
        ambiente.checkin.executar(credencial.token, date(2026, 10, 19), datetime(2026, 10, 19, 9))

    checkin = ambiente.checkin.executar(
        credencial.token, evento.data_evento, datetime(2026, 10, 20, 8, 30),
    )
    assert checkin.evento_id == evento.id
    with pytest.raises(CheckInInvalidoException):
        ambiente.checkin.executar(credencial.token, evento.data_evento, datetime(2026, 10, 20, 9))


def test_nao_pode_estornar_pagamento_que_nao_tem_devolucao_pendente(ambiente):
    evento, participante, inscricao = inscricao_paga_pendente(ambiente)
    pagamento = ambiente.aprovar(inscricao, participante)
    with pytest.raises(DomainException):
        ambiente.reembolsar.executar(
            pagamento.id, ambiente.organizador, "DEVOLUCAO-001", ambiente.agora,
        )


def test_referencia_de_devolucao_nao_pode_ser_reutilizada(ambiente):
    pagamentos = []
    for _ in range(2):
        evento, participante, inscricao = inscricao_paga_pendente(ambiente)
        pagamento = ambiente.aprovar(inscricao, participante)
        ambiente.cancelar.executar(inscricao.id, ambiente.agora + timedelta(minutes=10))
        pagamentos.append(pagamento)
    momento = ambiente.agora + timedelta(minutes=11)
    ambiente.reembolsar.executar(pagamentos[0].id, ambiente.organizador, "DEV-001", momento)
    with pytest.raises(DomainException):
        ambiente.reembolsar.executar(pagamentos[1].id, ambiente.organizador, "dev-001", momento)
    assert ambiente.pagamentos.buscar_por_id(pagamentos[1].id).status == StatusPagamento.REEMBOLSO_PENDENTE

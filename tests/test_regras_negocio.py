"""Regras de inscrição e capacidade verificadas com ambos repositórios."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import uuid

import pytest

from src.domain.exceptions import (
    ConflitoHorarioWorkshopException, DomainException, LoteIndisponivelException,
    WorkshopSemVagasException,
)
from src.domain.models import Lote, Participante, StatusInscricao
from src.domain.strategies import CalculadoraPreco, DescontoEstudante, DescontoComboWorkshop


def test_esgotamento_sem_proximo_lote_rejeita_sem_ultrapassar_capacidade(ambiente):
    evento = ambiente.criar_evento(capacidade=2)
    for _ in range(2):
        ambiente.inscrever.executar(evento.id, ambiente.participante(), [], ambiente.agora)

    with pytest.raises(LoteIndisponivelException):
        ambiente.inscrever.executar(evento.id, ambiente.participante(), [], ambiente.agora)

    assert ambiente.eventos.buscar_por_id(evento.id).lotes[0].vagas_ocupadas == 2
    assert len(ambiente.inscricoes.listar_todos()) == 2


def test_rn01_nova_inscricao_usa_proximo_lote_sem_esperar_data_programada(ambiente):
    evento = ambiente.criar_evento(capacidade=1)
    primeiro = evento.lotes[0]
    segundo = Lote(2, Decimal("150"), 3, primeiro.fim_venda,
                   primeiro.fim_venda + timedelta(days=1))
    evento.adicionar_lote(segundo)
    ambiente.eventos.salvar(evento)

    primeira = ambiente.inscrever.executar(evento.id, ambiente.participante(), [], ambiente.agora)
    segunda = ambiente.inscrever.executar(evento.id, ambiente.participante(), [], ambiente.agora)

    assert primeira.lote.id == primeiro.id
    assert segunda.lote.id == segundo.id
    assert segunda.valor_final == Decimal("150.00")
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert [lote.vagas_ocupadas for lote in salvo.lotes] == [1, 1]
    assert salvo.lotes[1].aberto_em == ambiente.agora


def test_rn02_workshops_consecutivos_sao_permitidos(ambiente):
    evento = ambiente.criar_evento()
    inscricao = ambiente.inscrever.executar(
        evento.id, ambiente.participante(), [item.id for item in evento.workshops[:2]], ambiente.agora,
    )
    assert inscricao.status == StatusInscricao.PENDING_PAYMENT
    assert len(inscricao.workshops) == 2


def test_rn02_workshops_sobrepostos_na_mesma_inscricao_sao_rejeitados(ambiente):
    evento = ambiente.criar_evento()
    with pytest.raises(ConflitoHorarioWorkshopException):
        ambiente.inscrever.executar(
            evento.id, ambiente.participante(),
            [evento.workshops[0].id, evento.workshops[2].id], ambiente.agora,
        )
    assert ambiente.eventos.buscar_por_id(evento.id).lotes[0].vagas_ocupadas == 0


def test_mesmo_participante_nao_pode_criar_duas_inscricoes_ativas_no_mesmo_evento(ambiente):
    evento = ambiente.criar_evento()
    participante = ambiente.participante()
    ambiente.inscrever.executar(evento.id, participante, [evento.workshops[0].id], ambiente.agora)

    with pytest.raises(DomainException):
        ambiente.inscrever.executar(
            evento.id, participante, [evento.workshops[1].id], ambiente.agora,
        )
    assert len(ambiente.inscricoes.listar_todos()) == 1


@pytest.mark.parametrize("confirmar_primeira", [False, True])
def test_atividades_sobrepostas_em_eventos_diferentes_no_mesmo_dia_sao_rejeitadas(
    ambiente, confirmar_primeira,
):
    primeiro = ambiente.criar_evento()
    segundo = ambiente.criar_evento()
    participante = ambiente.participante()
    inscricao = ambiente.inscrever.executar(
        primeiro.id, participante, [primeiro.workshops[0].id], ambiente.agora,
    )
    if confirmar_primeira:
        ambiente.aprovar(inscricao, participante)

    with pytest.raises(ConflitoHorarioWorkshopException):
        ambiente.inscrever.executar(
            segundo.id, participante, [segundo.workshops[2].id], ambiente.agora + timedelta(minutes=6),
        )
    assert ambiente.eventos.buscar_por_id(segundo.id).lotes[0].vagas_ocupadas == 0


@pytest.mark.parametrize("outro_dia", [False, True])
def test_atividades_consecutivas_ou_em_datas_distintas_nao_conflitam(ambiente, outro_dia):
    primeiro = ambiente.criar_evento()
    segundo = ambiente.criar_evento(data_evento=date(2026, 10, 21) if outro_dia else primeiro.data_evento)
    participante = ambiente.participante()
    ambiente.inscrever.executar(primeiro.id, participante, [primeiro.workshops[0].id], ambiente.agora)

    workshop = segundo.workshops[0] if outro_dia else segundo.workshops[1]
    outra = ambiente.inscrever.executar(segundo.id, participante, [workshop.id], ambiente.agora)
    assert outra.status == StatusInscricao.PENDING_PAYMENT


def test_cancelamento_permite_nova_inscricao_e_libera_todas_vagas(ambiente):
    evento = ambiente.criar_evento(capacidade=1)
    participante = ambiente.participante()
    primeira = ambiente.inscrever.executar(
        evento.id, participante, [evento.workshops[0].id], ambiente.agora,
    )
    ambiente.aprovar(primeira, participante)
    assert ambiente.cancelar.executar(primeira.id, ambiente.agora + timedelta(minutes=10)) is True

    segunda = ambiente.inscrever.executar(
        evento.id, participante, [evento.workshops[0].id], ambiente.agora + timedelta(minutes=11),
    )
    assert segunda.id != primeira.id
    assert ambiente.inscricoes.buscar_por_id(primeira.id).status == StatusInscricao.CANCELLED
    assert ambiente.eventos.buscar_por_id(evento.id).workshops[0].vagas_ocupadas == 1


def test_expiracao_no_limite_de_30_minutos_libera_uma_unica_vez(ambiente):
    evento = ambiente.criar_evento(capacidade=1)
    inscricao = ambiente.inscrever.executar(
        evento.id, ambiente.participante(), [evento.workshops[0].id], ambiente.agora,
    )

    assert ambiente.expirar.executar(inscricao.expira_em - timedelta(microseconds=1)) == 0
    assert ambiente.expirar.executar(inscricao.expira_em) == 1
    assert ambiente.expirar.executar(inscricao.expira_em + timedelta(minutes=1)) == 0
    assert ambiente.inscricoes.buscar_por_id(inscricao.id).status == StatusInscricao.EXPIRED
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert salvo.lotes[0].vagas_ocupadas == 0
    assert salvo.workshops[0].vagas_ocupadas == 0


def test_nova_inscricao_limpa_reserva_expirada_antes_de_consultar_vagas(ambiente):
    evento = ambiente.criar_evento(capacidade=1)
    participante = ambiente.participante()
    primeira = ambiente.inscrever.executar(
        evento.id, participante, [evento.workshops[0].id], ambiente.agora,
    )
    segunda = ambiente.inscrever.executar(
        evento.id, participante, [evento.workshops[0].id], primeira.expira_em,
    )
    assert segunda.id != primeira.id
    assert ambiente.inscricoes.buscar_por_id(primeira.id).status == StatusInscricao.EXPIRED
    assert ambiente.eventos.buscar_por_id(evento.id).lotes[0].vagas_ocupadas == 1


def test_reserva_nao_se_estende_alem_do_inicio_do_evento(ambiente):
    ambiente.agora = datetime(2026, 10, 20, 8, 50)
    evento = ambiente.criar_evento(workshops=False)
    inscricao = ambiente.inscrever.executar(evento.id, ambiente.participante(), [], ambiente.agora)
    assert inscricao.expira_em == datetime(2026, 10, 20, 9)

    with pytest.raises(DomainException):
        ambiente.inscrever.executar(
            evento.id, ambiente.participante(), [], datetime(2026, 10, 20, 9),
        )


@pytest.mark.parametrize("tipo", ["inexistente", "de_outro_evento", "duplicado", "uuid_invalido"])
def test_workshop_invalido_nao_consome_capacidade(ambiente, tipo):
    evento = ambiente.criar_evento()
    if tipo == "inexistente":
        ids = [uuid.uuid4()]
    elif tipo == "de_outro_evento":
        ids = [ambiente.criar_evento().workshops[0].id]
    elif tipo == "duplicado":
        ids = [evento.workshops[0].id, evento.workshops[0].id]
    else:
        ids = ["nao-e-uuid"]
    with pytest.raises(DomainException):
        ambiente.inscrever.executar(evento.id, ambiente.participante(), ids, ambiente.agora)
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert salvo.lotes[0].vagas_ocupadas == 0
    assert all(workshop.vagas_ocupadas == 0 for workshop in salvo.workshops)
    assert ambiente.inscricoes.listar_todos() == []


def test_workshop_esgotado_nao_deixa_reserva_parcial(ambiente):
    evento = ambiente.criar_evento()
    evento.workshops[1].capacidade = 1
    evento.workshops[1].reservar_vaga()
    ambiente.eventos.salvar(evento)

    with pytest.raises(WorkshopSemVagasException):
        ambiente.inscrever.executar(
            evento.id, ambiente.participante(), [item.id for item in evento.workshops[:2]], ambiente.agora,
        )
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert salvo.lotes[0].vagas_ocupadas == 0
    assert [workshop.vagas_ocupadas for workshop in salvo.workshops] == [0, 1, 0]


def test_use_case_rejeita_momento_com_fuso_com_erro_de_dominio(ambiente):
    evento = ambiente.criar_evento()
    with pytest.raises(DomainException):
        ambiente.inscrever.executar(
            evento.id, ambiente.participante(), [], ambiente.agora.replace(tzinfo=timezone.utc),
        )


def test_participante_com_identificador_invalido_retorna_erro_de_dominio(ambiente):
    evento = ambiente.criar_evento()
    participante = ambiente.participante()
    participante["id"] = "nao-e-uuid"
    with pytest.raises(DomainException):
        ambiente.inscrever.executar(evento.id, participante, [], ambiente.agora)
    assert ambiente.inscricoes.listar_todos() == []


def test_strategy_aplica_maior_desconto_sem_acumular(ambiente):
    evento = ambiente.criar_evento()
    calculadora = CalculadoraPreco([
        DescontoEstudante(Decimal("0.20")), DescontoComboWorkshop(percentual=Decimal("0.15")),
    ])
    estudante = Participante("Ana", "", "ana@example.com", eh_estudante=True)
    original, desconto, final = calculadora.calcular(estudante, evento.lotes[0], evento.workshops[:2])
    assert (original, desconto, final) == (Decimal("100"), Decimal("20"), Decimal("80"))


def test_evento_gratuito_confirma_sem_simular_pagamento_e_emite_credencial(ambiente):
    evento = ambiente.criar_evento(preco=Decimal("0"))
    inscricao = ambiente.inscrever.executar(evento.id, ambiente.participante(), [], ambiente.agora)
    assert inscricao.status == StatusInscricao.CONFIRMED
    assert ambiente.credenciais.buscar_por_inscricao(inscricao.id) is not None
    assert ambiente.pagamentos.listar_por_inscricao(inscricao.id) == []


def test_cancelamento_de_evento_gratuito_libera_vagas_sem_inventar_estorno(ambiente):
    evento = ambiente.criar_evento(preco=Decimal("0"))
    inscricao = ambiente.inscrever.executar(
        evento.id, ambiente.participante(), [evento.workshops[0].id], ambiente.agora,
    )
    assert ambiente.cancelar.executar(inscricao.id, ambiente.agora + timedelta(minutes=1)) is False
    with pytest.raises(DomainException):
        ambiente.cancelar.executar(inscricao.id, ambiente.agora + timedelta(minutes=2))
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert salvo.lotes[0].vagas_ocupadas == 0
    assert salvo.workshops[0].vagas_ocupadas == 0
    assert ambiente.pagamentos.listar_todos() == []

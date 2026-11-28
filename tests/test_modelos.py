"""Invariantes do domínio e limites temporais, sem interface ou banco real."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from src.domain.exceptions import DomainException, LoteIndisponivelException
from src.domain.models import Evento, Lote, Workshop


AGORA = datetime(2026, 10, 15, 10)


def evento_base():
    return Evento("Congresso OO", date(2026, 10, 20), time(9), time(18), "Auditório")


def novo_lote(ordem=1, **alteracoes):
    valores = {
        "numero_ordem": ordem, "preco": Decimal("100.00"), "capacidade": 2,
        "inicio_venda": AGORA - timedelta(days=1),
        "fim_venda": AGORA + timedelta(days=1),
    }
    valores.update(alteracoes)
    return Lote(**valores)


def dois_lotes():
    evento = evento_base()
    primeiro = novo_lote(capacidade=1)
    segundo = novo_lote(2, inicio_venda=primeiro.fim_venda,
                        fim_venda=primeiro.fim_venda + timedelta(days=1))
    evento.adicionar_lote(primeiro)
    evento.adicionar_lote(segundo)
    return evento, primeiro, segundo


def test_esgotamento_abre_proximo_lote_antes_da_data_programada():
    evento, primeiro, segundo = dois_lotes()
    primeiro.reservar_vaga()

    assert AGORA < segundo.inicio_venda
    assert evento.obter_lote_vigente(AGORA).id == segundo.id
    assert segundo.aberto_em == AGORA


def test_prazo_abre_proximo_lote_mesmo_com_vagas_no_anterior():
    evento, primeiro, segundo = dois_lotes()

    assert evento.obter_lote_vigente(primeiro.fim_venda).id == segundo.id
    assert primeiro.vagas_ocupadas == 0
    assert segundo.aberto_em == primeiro.fim_venda


def test_vaga_liberada_retorna_ao_lote_original_enquanto_prazo_vigente():
    evento, primeiro, segundo = dois_lotes()
    primeiro.reservar_vaga()
    assert evento.obter_lote_vigente(AGORA).id == segundo.id

    primeiro.liberar_vaga()

    assert evento.obter_lote_vigente(AGORA + timedelta(minutes=1)).id == primeiro.id
    assert primeiro.vagas_ocupadas == 0
    assert segundo.aberto_em == AGORA


def test_vaga_liberada_nao_reabre_lote_cujo_prazo_ja_terminou():
    evento, primeiro, segundo = dois_lotes()
    primeiro.reservar_vaga()
    evento.obter_lote_vigente(AGORA)
    primeiro.liberar_vaga()

    assert evento.obter_lote_vigente(primeiro.fim_venda).id == segundo.id


def test_nao_existe_lote_antes_da_abertura_nem_no_fim_do_ultimo():
    evento, primeiro, segundo = dois_lotes()
    with pytest.raises(LoteIndisponivelException):
        evento.obter_lote_vigente(primeiro.inicio_venda - timedelta(microseconds=1))
    with pytest.raises(LoteIndisponivelException):
        evento.obter_lote_vigente(segundo.fim_venda)


@pytest.mark.parametrize("inicio_delta", [timedelta(seconds=-1), timedelta(seconds=1)])
def test_lotes_sucessivos_nao_permitem_sobreposicao_nem_intervalo_sem_vendas(inicio_delta):
    evento = evento_base()
    primeiro = novo_lote()
    evento.adicionar_lote(primeiro)
    seguinte = novo_lote(2, inicio_venda=primeiro.fim_venda + inicio_delta,
                        fim_venda=primeiro.fim_venda + timedelta(days=1))

    with pytest.raises(DomainException):
        evento.adicionar_lote(seguinte)
    assert evento.lotes == [primeiro]


def test_lote_nao_pode_terminar_depois_do_inicio_do_evento():
    evento = evento_base()
    lote = novo_lote(fim_venda=datetime(2026, 10, 20, 9, 1))
    with pytest.raises(DomainException):
        evento.adicionar_lote(lote)
    assert evento.lotes == []


@pytest.mark.parametrize("alteracoes", [
    {"preco": Decimal("-1")}, {"preco": Decimal("NaN")},
    {"preco": Decimal("Infinity")}, {"preco": Decimal("10.001")},
    {"capacidade": 0}, {"numero_ordem": 0}, {"vagas_ocupadas": 3},
    {"inicio_venda": AGORA, "fim_venda": AGORA},
])
def test_lote_rejeita_valores_que_violam_suas_invariantes(alteracoes):
    with pytest.raises(DomainException):
        novo_lote(**alteracoes)


@pytest.mark.parametrize("campo", ["inicio_venda", "fim_venda"])
def test_lote_rejeita_datetime_com_fuso(campo):
    with pytest.raises(DomainException):
        novo_lote(**{campo: AGORA.replace(tzinfo=timezone.utc)})


@pytest.mark.parametrize("classe", ["evento", "workshop"])
def test_horarios_com_fuso_sao_rejeitados_com_erro_de_dominio(classe):
    with pytest.raises(DomainException):
        if classe == "evento":
            Evento("Congresso", date(2026, 10, 20), time(9, tzinfo=timezone.utc),
                   time(18), "Auditório")
        else:
            Workshop("OO", time(9, tzinfo=timezone.utc), time(10), 2)


def test_workshop_fora_do_horario_do_evento_e_rejeitado():
    evento = evento_base()
    with pytest.raises(DomainException):
        evento.adicionar_workshop(Workshop("Muito cedo", time(8), time(10), 2))
    assert evento.workshops == []


def test_workshops_consecutivos_nao_conflitam():
    primeiro = Workshop("Manhã", time(9), time(12), 2)
    consecutivo = Workshop("Tarde", time(12), time(15), 2)
    sobreposto = Workshop("Sobreposto", time(11), time(13), 2)

    assert primeiro.conflita_com(consecutivo) is False
    assert primeiro.conflita_com(sobreposto) is True
    assert sobreposto.conflita_com(primeiro) is True

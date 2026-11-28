"""Fluxos de organização usam os mesmos serviços de domínio da aplicação web."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from src.application.use_cases import (
    AdicionarLoteUseCase, AdicionarWorkshopUseCase, ConfigurarPagamentoEventoUseCase,
    CriarEventoUseCase,
)
from src.domain.exceptions import DomainException
from src.domain.models import Evento, Lote, Workshop


def evento_novo():
    return Evento("Congresso", date(2026, 10, 20), time(9), time(18), "Auditório")


def primeiro_lote(ambiente, preco=Decimal("100")):
    return Lote(1, preco, 5, ambiente.agora - timedelta(days=1), ambiente.agora + timedelta(days=1))


def test_criacao_de_evento_pago_exige_destino_real_da_transferencia(ambiente):
    evento = evento_novo()
    criar = CriarEventoUseCase(ambiente.eventos, ambiente.database)
    with pytest.raises(DomainException):
        criar.executar(evento, primeiro_lote(ambiente), ambiente.agora)
    assert ambiente.eventos.listar_todos() == []

    evento.configurar_pagamento("Transferência para a conta da organização.")
    criar.executar(evento, primeiro_lote(ambiente), ambiente.agora)
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert len(salvo.lotes) == 1
    assert salvo.instrucoes_pagamento == evento.instrucoes_pagamento


def test_evento_gratuito_nao_exige_instrucoes_financeiras(ambiente):
    evento = evento_novo()
    CriarEventoUseCase(ambiente.eventos, ambiente.database).executar(
        evento, primeiro_lote(ambiente, Decimal("0")), ambiente.agora,
    )
    assert ambiente.eventos.buscar_por_id(evento.id).lotes[0].preco == Decimal("0")


@pytest.mark.parametrize("operacao", ["criar", "lote", "workshop", "pagamento"])
def test_evento_iniciado_nao_pode_ser_criado_ou_alterado(ambiente, operacao):
    evento = ambiente.criar_evento()
    momento = datetime.combine(evento.data_evento, evento.hora_inicio)
    with pytest.raises(DomainException):
        if operacao == "criar":
            CriarEventoUseCase(ambiente.eventos, ambiente.database).executar(
                evento_novo(), primeiro_lote(ambiente), momento,
            )
        elif operacao == "lote":
            anterior = evento.lotes[0]
            novo = Lote(2, Decimal("150"), 5, anterior.fim_venda,
                        anterior.fim_venda + timedelta(days=1))
            AdicionarLoteUseCase(ambiente.eventos, ambiente.database).executar(evento.id, novo, momento)
        elif operacao == "workshop":
            AdicionarWorkshopUseCase(ambiente.eventos, ambiente.database).executar(
                evento.id, Workshop("Novo", time(15), time(17), 5), momento,
            )
        else:
            ConfigurarPagamentoEventoUseCase(ambiente.eventos, ambiente.database).executar(
                evento.id, "Novas instruções", momento,
            )


def test_gestor_adiciona_lote_e_workshop_persistindo_regras_de_horario(ambiente):
    evento = ambiente.criar_evento(workshops=False)
    anterior = evento.lotes[0]
    novo = Lote(2, Decimal("150"), 5, anterior.fim_venda,
                anterior.fim_venda + timedelta(days=1))
    AdicionarLoteUseCase(ambiente.eventos, ambiente.database).executar(evento.id, novo, ambiente.agora)
    workshop = Workshop("Design OO", time(10), time(12), 3)
    AdicionarWorkshopUseCase(ambiente.eventos, ambiente.database).executar(
        evento.id, workshop, ambiente.agora,
    )
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert [lote.id for lote in salvo.lotes] == [anterior.id, novo.id]
    assert [item.id for item in salvo.workshops] == [workshop.id]


def test_gestor_configura_pagamento_de_evento_existente_sem_apagar_dados(ambiente):
    evento = ambiente.criar_evento()
    ConfigurarPagamentoEventoUseCase(ambiente.eventos, ambiente.database).executar(
        evento.id, "  Dados bancários atualizados pela organização.  ", ambiente.agora,
    )
    salvo = ambiente.eventos.buscar_por_id(evento.id)
    assert salvo.instrucoes_pagamento == "Dados bancários atualizados pela organização."
    assert len(salvo.lotes) == 1
    assert len(salvo.workshops) == 3

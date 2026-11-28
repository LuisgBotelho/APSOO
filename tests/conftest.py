"""Ambientes isolados: os mesmos casos de uso operam com memória e SQLite."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import uuid

import pytest

from src.application.use_cases import (
    CancelarInscricaoUseCase, ConfirmarReembolsoUseCase, ExpirarReservasUseCase,
    GeradorCredencialObserver, RealizarCheckInUseCase, RealizarInscricaoUseCase,
    RegistrarPagamentoUseCase, RevisarPagamentoUseCase,
)
from src.domain.models import Evento, Lote, Workshop
from src.domain.strategies import CalculadoraPreco, DescontoComboWorkshop, DescontoEstudante
from src.infrastructure.repositories import (
    InMemoryCheckInRepository, InMemoryCredencialRepository, InMemoryEventoRepository,
    InMemoryInscricaoRepository, InMemoryPagamentoRepository, SQLiteCheckInRepository,
    SQLiteCredencialRepository, SQLiteDatabase, SQLiteEventoRepository,
    SQLiteInscricaoRepository, SQLitePagamentoRepository,
)


@dataclass
class Ambiente:
    database: object
    eventos: object
    inscricoes: object
    credenciais: object
    checkins: object
    pagamentos: object
    agora: datetime

    def __post_init__(self):
        self.observer = GeradorCredencialObserver(self.credenciais)
        self.inscrever = RealizarInscricaoUseCase(
            self.eventos, self.inscricoes,
            CalculadoraPreco([DescontoEstudante(), DescontoComboWorkshop()]),
            self.database, observadores=[self.observer],
        )
        self.registrar = RegistrarPagamentoUseCase(
            self.inscricoes, self.pagamentos, self.eventos, self.database,
        )
        self.revisar = RevisarPagamentoUseCase(
            self.inscricoes, self.eventos, self.pagamentos, [self.observer], self.database,
        )
        self.reembolsar = ConfirmarReembolsoUseCase(self.pagamentos, self.database)
        self.cancelar = CancelarInscricaoUseCase(
            self.inscricoes, self.eventos, self.pagamentos, self.database,
        )
        self.expirar = ExpirarReservasUseCase(self.inscricoes, self.eventos, self.database)
        self.checkin = RealizarCheckInUseCase(
            self.credenciais, self.checkins, self.inscricoes, self.eventos, self.database,
        )
        self.organizador = {"id": str(uuid.uuid4()), "perfil": "organizer"}

    def criar_evento(self, capacidade=4, preco=Decimal("100"), data_evento=date(2026, 10, 20),
                     workshops=True, hora_inicio=time(9), hora_fim=time(18)):
        evento = Evento("Congresso OO", data_evento, hora_inicio, hora_fim, "Auditório",
                        instrucoes_pagamento="Transferência para a organização: conta de teste.")
        inicio_evento = datetime.combine(data_evento, hora_inicio)
        lote = Lote(1, preco, capacidade, self.agora - timedelta(days=1),
                    min(self.agora + timedelta(days=1), inicio_evento))
        evento.adicionar_lote(lote)
        if workshops:
            for titulo, inicio, fim in [
                ("Manhã", time(9), time(12)), ("Tarde", time(12), time(15)),
                ("Sobreposto", time(10), time(13)),
            ]:
                evento.adicionar_workshop(Workshop(titulo, inicio, fim, capacidade))
        self.eventos.salvar(evento)
        return evento

    def participante(self, nome="Ana", estudante=False):
        identificador = uuid.uuid4()
        return {"id": str(identificador), "nome": nome, "cpf": "",
                "email": f"{identificador.hex}@example.com", "eh_estudante": estudante,
                "perfil": "participant"}

    def aprovar(self, inscricao, participante, momento=None):
        momento = momento or self.agora + timedelta(minutes=5)
        pagamento = self.registrar.executar(
            inscricao.id, participante, f"PIX-{uuid.uuid4().hex}", inscricao.valor_final, momento,
        )
        return self.revisar.executar(pagamento.id, self.organizador, True, "", momento)


def criar_repositorios_sqlite(path):
    database = SQLiteDatabase(str(path))
    eventos = SQLiteEventoRepository(database)
    return (database, eventos, SQLiteInscricaoRepository(database, eventos),
            SQLiteCredencialRepository(database), SQLiteCheckInRepository(database),
            SQLitePagamentoRepository(database))


@pytest.fixture(params=["memoria", "sqlite"])
def ambiente(request, tmp_path):
    if request.param == "sqlite":
        repositorios = criar_repositorios_sqlite(tmp_path / "eventos.sqlite3")
    else:
        repositorios = (None, InMemoryEventoRepository(), InMemoryInscricaoRepository(),
                        InMemoryCredencialRepository(), InMemoryCheckInRepository(),
                        InMemoryPagamentoRepository())
    contexto = Ambiente(*repositorios, agora=datetime(2026, 10, 15, 10))
    yield contexto
    if contexto.database is not None:
        contexto.database.close()

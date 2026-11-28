"""Entidades, estados e invariantes do domínio de eventos."""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum
import re
import uuid
from typing import List, Optional
from src.domain.exceptions import (
    CancelamentoInvalidoException, ConflitoHorarioWorkshopException,
    DomainException, InscricaoExpiradaException, LoteIndisponivelException,
    WorkshopSemVagasException,
)


def validar_momento_local(momento: datetime) -> None:
    if not isinstance(momento, datetime) or momento.tzinfo is not None:
        raise DomainException("Informe data e hora locais, sem fuso ou offset UTC.")


def validar_horario_local(horario: time) -> None:
    if not isinstance(horario, time) or horario.tzinfo is not None:
        raise DomainException("Informe um horário local, sem fuso ou offset UTC.")


def valor_monetario(valor) -> Decimal:
    try:
        convertido = Decimal(str(valor))
        if not convertido.is_finite():
            raise InvalidOperation
        centavos = convertido.quantize(Decimal("0.01"))
        if convertido < 0 or centavos != convertido:
            raise InvalidOperation
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise DomainException("Informe um valor não negativo com até duas casas decimais.") from exc
    return centavos


def normalizar_referencia(referencia: str) -> str:
    referencia = " ".join(str(referencia).strip().split()).upper()
    if not 3 <= len(referencia) <= 160:
        raise DomainException("A referência da transferência deve ter entre 3 e 160 caracteres.")
    return referencia


def validar_capacidade(capacidade: int, ocupadas: int) -> None:
    if isinstance(capacidade, bool) or not isinstance(capacidade, int) or capacidade <= 0:
        raise DomainException("A capacidade deve ser um número inteiro maior que zero.")
    if not isinstance(ocupadas, int) or not 0 <= ocupadas <= capacidade:
        raise DomainException("As vagas ocupadas estão fora da capacidade.")


class StatusInscricao(str, Enum):
    PENDING_PAYMENT = "PENDING_PAYMENT"
    CONFIRMED = "CONFIRMED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class StatusPagamento(str, Enum):
    EM_ANALISE = "EM_ANALISE"
    APROVADO = "APROVADO"
    REJEITADO = "REJEITADO"
    REEMBOLSO_PENDENTE = "REEMBOLSO_PENDENTE"
    ESTORNADO = "ESTORNADO"


@dataclass
class Participante:
    nome: str
    cpf: str
    email: str
    eh_estudante: bool = False
    id: uuid.UUID = field(default_factory=uuid.uuid4)

    def __post_init__(self):
        self.nome, self.email = self.nome.strip(), self.email.strip().lower()
        if not self.nome or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", self.email):
            raise DomainException("Nome e e-mail válido do participante são obrigatórios.")


@dataclass
class Workshop:
    titulo: str
    hora_inicio: time
    hora_fim: time
    capacidade: int
    vagas_ocupadas: int = 0
    id: uuid.UUID = field(default_factory=uuid.uuid4)

    def __post_init__(self) -> None:
        validar_horario_local(self.hora_inicio)
        validar_horario_local(self.hora_fim)
        validar_capacidade(self.capacidade, self.vagas_ocupadas)
        if not self.titulo.strip():
            raise DomainException("O título do workshop é obrigatório.")
        if self.hora_inicio >= self.hora_fim:
            raise DomainException("O início do workshop deve ocorrer antes do fim.")

    def possui_vaga(self) -> bool:
        return self.vagas_ocupadas < self.capacidade

    def reservar_vaga(self) -> None:
        if not self.possui_vaga():
            raise WorkshopSemVagasException(f"Workshop '{self.titulo}' não possui vagas disponíveis.")
        self.vagas_ocupadas += 1

    def liberar_vaga(self) -> None:
        if self.vagas_ocupadas > 0:
            self.vagas_ocupadas -= 1

    def conflita_com(self, outro: "Workshop") -> bool:
        return self.hora_inicio < outro.hora_fim and outro.hora_inicio < self.hora_fim


@dataclass
class Lote:
    numero_ordem: int
    preco: Decimal
    capacidade: int
    inicio_venda: datetime
    fim_venda: datetime
    vagas_ocupadas: int = 0
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    aberto_em: Optional[datetime] = None

    def __post_init__(self) -> None:
        self.preco = valor_monetario(self.preco)
        validar_capacidade(self.capacidade, self.vagas_ocupadas)
        validar_momento_local(self.inicio_venda)
        validar_momento_local(self.fim_venda)
        if self.aberto_em is not None:
            validar_momento_local(self.aberto_em)
        if not isinstance(self.numero_ordem, int) or isinstance(self.numero_ordem, bool) or self.numero_ordem <= 0:
            raise DomainException("A ordem do lote deve ser um inteiro maior que zero.")
        if self.inicio_venda >= self.fim_venda:
            raise DomainException("O início da venda deve ocorrer antes do fim.")

    def esta_vigente(self, momento: datetime) -> bool:
        validar_momento_local(momento)
        return (self.aberto_em or self.inicio_venda) <= momento < self.fim_venda

    def possui_vaga(self) -> bool:
        return self.vagas_ocupadas < self.capacidade

    def reservar_vaga(self) -> None:
        if not self.possui_vaga():
            raise LoteIndisponivelException("Lote esgotado.")
        self.vagas_ocupadas += 1

    def liberar_vaga(self) -> None:
        if self.vagas_ocupadas > 0:
            self.vagas_ocupadas -= 1


@dataclass
class Evento:
    nome: str
    data_evento: date
    hora_inicio: time
    hora_fim: time
    local: str
    lotes: List[Lote] = field(default_factory=list)
    workshops: List[Workshop] = field(default_factory=list)
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    instrucoes_pagamento: str = ""

    def __post_init__(self) -> None:
        validar_horario_local(self.hora_inicio)
        validar_horario_local(self.hora_fim)
        if not self.nome.strip() or not self.local.strip():
            raise DomainException("Nome e local do evento são obrigatórios.")
        if self.hora_inicio >= self.hora_fim:
            raise DomainException("O início do evento deve ocorrer antes do fim.")

    @property
    def inicio(self) -> datetime:
        return datetime.combine(self.data_evento, self.hora_inicio)

    def validar_agendamento(self, momento: datetime) -> None:
        validar_momento_local(momento)
        if self.inicio <= momento:
            raise DomainException("O início do evento deve estar no futuro.")

    def configurar_pagamento(self, instrucoes: str) -> None:
        instrucoes = instrucoes.strip()
        if not instrucoes or len(instrucoes) > 2000:
            raise DomainException("Informe as instruções de transferência, com até 2000 caracteres.")
        self.instrucoes_pagamento = instrucoes

    def adicionar_lote(self, lote: Lote) -> None:
        if any(item.numero_ordem == lote.numero_ordem for item in self.lotes):
            raise DomainException("Já existe um lote com essa ordem neste evento.")
        if lote.fim_venda > self.inicio:
            raise DomainException("A venda do lote deve terminar até o início do evento.")
        if self.lotes:
            anterior = max(self.lotes, key=lambda item: item.numero_ordem)
            if lote.numero_ordem <= anterior.numero_ordem:
                raise DomainException("Adicione o novo lote depois do último lote configurado.")
            if lote.inicio_venda != anterior.fim_venda:
                raise DomainException("O início previsto deve coincidir com o fim do lote anterior.")
        self.lotes.append(lote)
        self.lotes.sort(key=lambda item: item.numero_ordem)

    def adicionar_workshop(self, workshop: Workshop) -> None:
        if any(item.id == workshop.id for item in self.workshops):
            raise DomainException("Esse workshop já pertence ao evento.")
        if workshop.hora_inicio < self.hora_inicio or workshop.hora_fim > self.hora_fim:
            raise DomainException("O workshop deve ocorrer dentro do horário do evento.")
        self.workshops.append(workshop)

    def atualizar_lotes(self, momento: datetime) -> None:
        """Antecipa abertura; vagas liberadas continuam no lote original até o prazo."""
        validar_momento_local(momento)
        anterior = None
        for lote in sorted(self.lotes, key=lambda item: item.numero_ordem):
            if lote.aberto_em is None:
                abertura = lote.inicio_venda
                if anterior and anterior.aberto_em is not None:
                    if momento >= anterior.fim_venda:
                        abertura = min(abertura, anterior.fim_venda)
                    elif not anterior.possui_vaga():
                        abertura = min(abertura, momento)
                if momento >= abertura:
                    lote.aberto_em = abertura
            anterior = lote

    def obter_lote_vigente(self, momento: datetime) -> Lote:
        validar_momento_local(momento)
        if momento >= self.inicio:
            raise LoteIndisponivelException("As inscrições encerraram: o evento já começou.")
        self.atualizar_lotes(momento)
        for lote in sorted(self.lotes, key=lambda item: item.numero_ordem):
            if lote.esta_vigente(momento) and lote.possui_vaga():
                return lote
        raise LoteIndisponivelException("Não há lotes abertos com vagas disponíveis.")

    def validar_conflitos_workshops(self, selecionados: List[Workshop]) -> None:
        for i, primeiro in enumerate(selecionados):
            for segundo in selecionados[i + 1:]:
                if primeiro.conflita_com(segundo):
                    raise ConflitoHorarioWorkshopException(
                        f"Conflito entre '{primeiro.titulo}' e '{segundo.titulo}'."
                    )


@dataclass
class Credencial:
    inscricao_id: uuid.UUID
    token: str
    token_digest: str
    emitida_em: datetime
    id: uuid.UUID = field(default_factory=uuid.uuid4)


@dataclass
class CheckIn:
    credencial_id: uuid.UUID
    evento_id: uuid.UUID
    validado_em: datetime
    id: uuid.UUID = field(default_factory=uuid.uuid4)


@dataclass
class Pagamento:
    inscricao_id: uuid.UUID
    status: StatusPagamento
    processado_em: datetime
    valor_pago: Decimal
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    referencia: str = ""
    informado_por: Optional[uuid.UUID] = None
    revisado_por: Optional[uuid.UUID] = None
    revisado_em: Optional[datetime] = None
    motivo: str = ""
    referencia_estorno: str = ""
    estornado_por: Optional[uuid.UUID] = None
    estornado_em: Optional[datetime] = None

    def __post_init__(self):
        self.valor_pago = valor_monetario(self.valor_pago)
        validar_momento_local(self.processado_em)

    def revisar(self, aprovar: bool, organizador_id: uuid.UUID, momento: datetime, motivo: str = ""):
        validar_momento_local(momento)
        if self.status != StatusPagamento.EM_ANALISE:
            raise DomainException("Esse pagamento já foi conferido.")
        if momento < self.processado_em:
            raise DomainException("A conferência não pode anteceder o registro da transferência.")
        if not aprovar and not motivo.strip():
            raise DomainException("Informe o motivo da rejeição.")
        if len(motivo.strip()) > 500:
            raise DomainException("A observação da conferência deve ter até 500 caracteres.")
        self.status = StatusPagamento.APROVADO if aprovar else StatusPagamento.REJEITADO
        self.revisado_por, self.revisado_em = organizador_id, momento
        self.motivo = motivo.strip()

    def solicitar_reembolso(self, motivo: str):
        if self.status != StatusPagamento.APROVADO:
            raise DomainException("Somente um recebimento confirmado pode gerar reembolso.")
        self.status = StatusPagamento.REEMBOLSO_PENDENTE
        self.motivo = motivo

    def confirmar_reembolso(self, referencia: str, organizador_id: uuid.UUID, momento: datetime):
        validar_momento_local(momento)
        if self.status != StatusPagamento.REEMBOLSO_PENDENTE:
            raise DomainException("O pagamento não possui reembolso pendente.")
        if momento < (self.revisado_em or self.processado_em):
            raise DomainException("A devolução não pode anteceder a conferência do recebimento.")
        self.referencia_estorno = normalizar_referencia(referencia)
        self.estornado_por, self.estornado_em = organizador_id, momento
        self.status = StatusPagamento.ESTORNADO


@dataclass
class Inscricao:
    participante: Participante
    evento: Evento
    lote: Lote
    workshops: List[Workshop]
    valor_original: Decimal
    valor_desconto: Decimal
    valor_final: Decimal
    criado_em: datetime
    expira_em: datetime
    status: StatusInscricao = StatusInscricao.PENDING_PAYMENT
    id: uuid.UUID = field(default_factory=uuid.uuid4)

    def __post_init__(self):
        validar_momento_local(self.criado_em)
        validar_momento_local(self.expira_em)
        if self.expira_em <= self.criado_em:
            raise DomainException("O prazo da reserva deve ser posterior à criação.")
        self.valor_original = valor_monetario(self.valor_original)
        self.valor_desconto = valor_monetario(self.valor_desconto)
        self.valor_final = valor_monetario(self.valor_final)
        if self.valor_desconto > self.valor_original or self.valor_final != self.valor_original - self.valor_desconto:
            raise DomainException("Os valores da inscrição são inconsistentes.")

    def esta_expirada(self, momento: datetime) -> bool:
        validar_momento_local(momento)
        return momento >= self.expira_em

    def confirmar_pagamento(self, momento: datetime) -> None:
        validar_momento_local(momento)
        if momento < self.criado_em:
            raise DomainException("A confirmação não pode anteceder a criação da inscrição.")
        if self.status != StatusInscricao.PENDING_PAYMENT:
            raise DomainException(f"Inscrição não pode ser confirmada no estado '{self.status.value}'.")
        if self.esta_expirada(momento) or momento >= self.evento.inicio:
            raise InscricaoExpiradaException("A reserva expirou; não é possível emitir credencial.")
        self.status = StatusInscricao.CONFIRMED

    def expirar(self) -> bool:
        if self.status != StatusInscricao.PENDING_PAYMENT:
            return False
        self.status = StatusInscricao.EXPIRED
        self.liberar_vagas()
        return True

    def elegivel_reembolso(self, momento: datetime) -> bool:
        validar_momento_local(momento)
        return self.valor_final > 0 and self.evento.inicio - momento >= timedelta(hours=48)

    def cancelar(self, momento: datetime) -> bool:
        validar_momento_local(momento)
        if momento < self.criado_em:
            raise CancelamentoInvalidoException("O cancelamento não pode anteceder a inscrição.")
        if self.status != StatusInscricao.CONFIRMED:
            raise CancelamentoInvalidoException("Somente inscrições confirmadas podem ser canceladas.")
        if momento >= self.evento.inicio:
            raise CancelamentoInvalidoException("O evento já começou; a inscrição não pode ser cancelada.")
        reembolso = self.elegivel_reembolso(momento)
        self.status = StatusInscricao.CANCELLED
        self.liberar_vagas()
        return reembolso

    def liberar_vagas(self) -> None:
        self.lote.liberar_vaga()
        for workshop in self.workshops:
            workshop.liberar_vaga()

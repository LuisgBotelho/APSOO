"""Casos de uso: reservas atômicas e conferência financeira manual auditável."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import secrets
import uuid

from src.domain.events import InscricaoConfirmadaEvent, InscricaoObserver
from src.domain.exceptions import (
    AcessoNegadoException, CheckInInvalidoException, ConflitoHorarioWorkshopException,
    DomainException, WorkshopSemVagasException,
)
from src.domain.models import (
    CheckIn, Credencial, Evento, Inscricao, Lote, Pagamento, Participante,
    StatusInscricao, StatusPagamento, Workshop, normalizar_referencia,
    validar_momento_local, valor_monetario,
)


def _atomic(database):
    return database.transaction() if database is not None else nullcontext()


def _identificador(valor, nome="identificador"):
    try:
        return uuid.UUID(str(valor))
    except (ValueError, TypeError, AttributeError) as exc:
        raise DomainException(f"O {nome} informado é inválido.") from exc


def _ator_id(ator: dict, perfil: str) -> uuid.UUID:
    if not ator or ator.get("perfil") != perfil:
        raise AcessoNegadoException("Perfil sem permissão para realizar essa operação.")
    try:
        return uuid.UUID(str(ator["id"]))
    except (KeyError, ValueError, TypeError) as exc:
        raise AcessoNegadoException("Conta autenticada inválida.") from exc


def _notificar_confirmacao(inscricao, momento, observadores):
    evento = InscricaoConfirmadaEvent(
        inscricao_id=inscricao.id, evento_id=inscricao.evento.id,
        participante_nome=inscricao.participante.nome,
        participante_email=inscricao.participante.email, confirmado_em=momento,
    )
    for observer in observadores:
        observer.notificar(evento)


class GeradorCredencialObserver(InscricaoObserver):
    def __init__(self, credencial_repo):
        self.credencial_repo = credencial_repo

    def notificar(self, evento: InscricaoConfirmadaEvent):
        if self.credencial_repo.buscar_por_inscricao(evento.inscricao_id):
            return
        token = secrets.token_urlsafe(32)
        self.credencial_repo.salvar(Credencial(
            inscricao_id=evento.inscricao_id, token=token,
            token_digest=hashlib.sha256(token.encode()).hexdigest(),
            emitida_em=evento.confirmado_em,
        ))


class CriarEventoUseCase:
    def __init__(self, evento_repo, database=None):
        self.evento_repo, self.database = evento_repo, database

    def executar(self, evento: Evento, primeiro_lote: Lote, momento_atual: datetime):
        evento.validar_agendamento(momento_atual)
        if primeiro_lote.preco > 0 or evento.instrucoes_pagamento:
            evento.configurar_pagamento(evento.instrucoes_pagamento)
        if evento.lotes:
            raise DomainException("O evento novo deve receber seu primeiro lote pelo caso de uso.")
        evento.adicionar_lote(primeiro_lote)
        with _atomic(self.database):
            if self.evento_repo.buscar_por_id(evento.id):
                raise DomainException("Esse evento já foi criado.")
            self.evento_repo.salvar(evento)
        return evento


class AdicionarLoteUseCase:
    def __init__(self, evento_repo, database=None):
        self.evento_repo, self.database = evento_repo, database

    def executar(self, evento_id, lote: Lote, momento_atual: datetime):
        with _atomic(self.database):
            evento = self.evento_repo.buscar_por_id(evento_id)
            if evento is None:
                raise DomainException("Evento não encontrado.")
            evento.validar_agendamento(momento_atual)
            if lote.preco > 0 and not evento.instrucoes_pagamento.strip():
                raise DomainException("Configure os dados de recebimento antes de adicionar um lote pago.")
            evento.adicionar_lote(lote)
            evento.atualizar_lotes(momento_atual)
            self.evento_repo.salvar(evento)
            return evento


class AdicionarWorkshopUseCase:
    def __init__(self, evento_repo, database=None):
        self.evento_repo, self.database = evento_repo, database

    def executar(self, evento_id, workshop: Workshop, momento_atual: datetime):
        with _atomic(self.database):
            evento = self.evento_repo.buscar_por_id(evento_id)
            if evento is None:
                raise DomainException("Evento não encontrado.")
            evento.validar_agendamento(momento_atual)
            evento.adicionar_workshop(workshop)
            self.evento_repo.salvar(evento)
            return evento


class ConfigurarPagamentoEventoUseCase:
    def __init__(self, evento_repo, database=None):
        self.evento_repo, self.database = evento_repo, database

    def executar(self, evento_id, instrucoes: str, momento_atual: datetime):
        with _atomic(self.database):
            evento = self.evento_repo.buscar_por_id(evento_id)
            if evento is None:
                raise DomainException("Evento não encontrado.")
            evento.validar_agendamento(momento_atual)
            evento.configurar_pagamento(instrucoes)
            self.evento_repo.salvar(evento)
            return evento


class ExpirarReservasUseCase:
    def __init__(self, inscricao_repo, evento_repo, database=None):
        self.inscricao_repo, self.evento_repo = inscricao_repo, evento_repo
        self.database = database

    def executar(self, momento_atual: datetime) -> int:
        validar_momento_local(momento_atual)
        expiradas = 0
        with _atomic(self.database):
            for inscricao in self.inscricao_repo.listar_pendentes():
                if inscricao.esta_expirada(momento_atual) and inscricao.expirar():
                    self.inscricao_repo.salvar(inscricao)
                    self.evento_repo.salvar(inscricao.evento)
                    expiradas += 1
        return expiradas


class RealizarInscricaoUseCase:
    def __init__(self, evento_repo, inscricao_repo, calculadora, database=None, observadores=None):
        self.evento_repo, self.inscricao_repo = evento_repo, inscricao_repo
        self.calculadora, self.database = calculadora, database
        self.observadores = observadores or []

    def executar(self, evento_id, participante_dados: dict, workshops_ids, momento_atual: datetime):
        validar_momento_local(momento_atual)
        participante = Participante(
            nome=str(participante_dados.get("nome", "")),
            cpf=str(participante_dados.get("cpf", "")),
            email=str(participante_dados.get("email", "")),
            eh_estudante=bool(participante_dados.get("eh_estudante", False)),
            id=_identificador(participante_dados["id"], "participante") if participante_dados.get("id") else uuid.uuid4(),
        )
        with _atomic(self.database):
            ExpirarReservasUseCase(self.inscricao_repo, self.evento_repo, self.database).executar(momento_atual)
            evento = self.evento_repo.buscar_por_id(evento_id)
            if evento is None:
                raise DomainException("Evento não encontrado.")
            evento.validar_agendamento(momento_atual)
            ids = [_identificador(item, "workshop") for item in workshops_ids]
            if len(set(ids)) != len(ids):
                raise DomainException("Um workshop foi selecionado mais de uma vez.")
            por_id = {w.id: w for w in evento.workshops}
            if any(item not in por_id for item in ids):
                raise DomainException("A seleção contém workshop que não pertence a este evento.")
            workshops = [por_id[item] for item in ids]
            evento.validar_conflitos_workshops(workshops)
            for existente in self.inscricao_repo.listar_por_participante(participante.id):
                if existente.status not in {StatusInscricao.CONFIRMED, StatusInscricao.PENDING_PAYMENT}:
                    continue
                if existente.evento.id == evento.id:
                    raise DomainException("Você já possui uma inscrição ativa neste evento.")
                if existente.evento.data_evento == evento.data_evento:
                    for novo in workshops:
                        for anterior in existente.workshops:
                            if novo.conflita_com(anterior):
                                raise ConflitoHorarioWorkshopException(
                                    f"Conflito com '{anterior.titulo}' de outra inscrição ativa."
                                )
            lote = evento.obter_lote_vigente(momento_atual)
            if lote.preco > 0 and not evento.instrucoes_pagamento.strip():
                raise DomainException("A organização precisa configurar os dados de pagamento deste evento.")
            if any(not w.possui_vaga() for w in workshops):
                raise WorkshopSemVagasException("Um dos workshops selecionados não possui vagas.")
            original, desconto, final = self.calculadora.calcular(participante, lote, workshops)
            lote.reservar_vaga()
            for workshop in workshops:
                workshop.reservar_vaga()
            evento.atualizar_lotes(momento_atual)
            inscricao = Inscricao(
                participante=participante, evento=evento, lote=lote, workshops=workshops,
                valor_original=original, valor_desconto=desconto, valor_final=final,
                criado_em=momento_atual,
                expira_em=min(momento_atual + timedelta(minutes=30), evento.inicio),
            )
            if final == 0:
                inscricao.confirmar_pagamento(momento_atual)
            self.evento_repo.salvar(evento)
            self.inscricao_repo.salvar(inscricao)
            if final == 0:
                _notificar_confirmacao(inscricao, momento_atual, self.observadores)
            return inscricao


class RegistrarPagamentoUseCase:
    """Registra identificação de transferência já feita; não confirma recebimento."""
    def __init__(self, inscricao_repo, pagamento_repo, evento_repo, database=None):
        self.inscricao_repo, self.pagamento_repo = inscricao_repo, pagamento_repo
        self.evento_repo, self.database = evento_repo, database

    def executar(self, inscricao_id, participante: dict, referencia: str, valor_pago, momento_atual: datetime):
        user_id = _ator_id(participante, "participant")
        validar_momento_local(momento_atual)
        referencia, valor = normalizar_referencia(referencia), valor_monetario(valor_pago)
        with _atomic(self.database):
            inscricao = self.inscricao_repo.buscar_por_id(inscricao_id)
            if inscricao is None:
                raise DomainException("Inscrição não encontrada.")
            if inscricao.participante.id != user_id:
                raise AcessoNegadoException("Você só pode informar transferências de suas inscrições.")
            if momento_atual < inscricao.criado_em:
                raise DomainException("O registro da transferência não pode anteceder a inscrição.")
            if inscricao.status not in {StatusInscricao.PENDING_PAYMENT, StatusInscricao.EXPIRED}:
                raise DomainException("Essa inscrição não aceita novo registro de pagamento.")
            if valor <= 0 or valor != inscricao.valor_final:
                raise DomainException("O valor informado deve corresponder ao total positivo da inscrição. Em caso de divergência, procure a organização.")
            anteriores = self.pagamento_repo.listar_por_inscricao(inscricao.id)
            if any(p.status != StatusPagamento.REJEITADO for p in anteriores):
                raise DomainException("Essa inscrição já possui transferência registrada para conferência.")
            if self.pagamento_repo.referencia_existe(referencia):
                raise DomainException("Essa referência de transferência já foi registrada.")
            if inscricao.status == StatusInscricao.PENDING_PAYMENT and inscricao.esta_expirada(momento_atual):
                inscricao.expirar()
                self.inscricao_repo.salvar(inscricao)
                self.evento_repo.salvar(inscricao.evento)
            pagamento = Pagamento(
                inscricao_id=inscricao.id, status=StatusPagamento.EM_ANALISE,
                processado_em=momento_atual, valor_pago=valor, referencia=referencia,
                informado_por=user_id,
            )
            self.pagamento_repo.salvar(pagamento)
            return pagamento


class RevisarPagamentoUseCase:
    """Somente organização confere o recebimento real no extrato do recebedor."""
    def __init__(self, inscricao_repo, evento_repo, pagamento_repo, observadores, database=None):
        self.inscricao_repo, self.evento_repo = inscricao_repo, evento_repo
        self.pagamento_repo, self.observadores = pagamento_repo, observadores
        self.database = database

    def executar(self, pagamento_id, organizador: dict, aprovar: bool, motivo: str, momento_atual: datetime):
        organizer_id = _ator_id(organizador, "organizer")
        validar_momento_local(momento_atual)
        if not isinstance(aprovar, bool):
            raise DomainException("Informe uma decisão válida para a conferência.")
        with _atomic(self.database):
            pagamento = self.pagamento_repo.buscar_por_id(pagamento_id)
            if pagamento is None:
                raise DomainException("Pagamento não encontrado.")
            inscricao = self.inscricao_repo.buscar_por_id(pagamento.inscricao_id)
            if inscricao is None:
                raise DomainException("Inscrição não encontrada.")
            if aprovar and pagamento.valor_pago != inscricao.valor_final:
                raise DomainException("O valor recebido diverge do total da inscrição.")
            pagamento.revisar(aprovar, organizer_id, momento_atual, motivo)
            if inscricao.status == StatusInscricao.PENDING_PAYMENT and inscricao.esta_expirada(momento_atual):
                inscricao.expirar()
            if aprovar:
                if inscricao.status == StatusInscricao.PENDING_PAYMENT and momento_atual < inscricao.evento.inicio:
                    inscricao.confirmar_pagamento(momento_atual)
                    _notificar_confirmacao(inscricao, momento_atual, self.observadores)
                else:
                    pagamento.solicitar_reembolso("Recebimento confirmado após o encerramento da reserva; não foi emitida credencial.")
            self.inscricao_repo.salvar(inscricao)
            self.evento_repo.salvar(inscricao.evento)
            self.pagamento_repo.salvar(pagamento)
            return pagamento


class CancelarInscricaoUseCase:
    def __init__(self, inscricao_repo, evento_repo, pagamento_repo=None, database=None):
        self.inscricao_repo, self.evento_repo = inscricao_repo, evento_repo
        self.pagamento_repo, self.database = pagamento_repo, database

    def executar(self, inscricao_id, momento_atual: datetime) -> bool:
        validar_momento_local(momento_atual)
        with _atomic(self.database):
            inscricao = self.inscricao_repo.buscar_por_id(inscricao_id)
            if inscricao is None:
                raise DomainException("Inscrição não encontrada.")
            pagamento = None
            if inscricao.status == StatusInscricao.CONFIRMED and inscricao.elegivel_reembolso(momento_atual):
                pagamentos = self.pagamento_repo.listar_por_inscricao(inscricao.id) if self.pagamento_repo else []
                pagamento = next((p for p in pagamentos if p.status == StatusPagamento.APROVADO), None)
                if pagamento is None:
                    raise DomainException("Não há recebimento confirmado para solicitar esse reembolso.")
            reembolso = inscricao.cancelar(momento_atual)
            if reembolso:
                pagamento.solicitar_reembolso("Cancelamento solicitado com pelo menos 48 horas de antecedência.")
                self.pagamento_repo.salvar(pagamento)
            self.inscricao_repo.salvar(inscricao)
            self.evento_repo.salvar(inscricao.evento)
            return reembolso


class ConfirmarReembolsoUseCase:
    """Registra a transferência de devolução já efetuada pela organização."""
    def __init__(self, pagamento_repo, database=None):
        self.pagamento_repo, self.database = pagamento_repo, database

    def executar(self, pagamento_id, organizador: dict, referencia_estorno: str, momento_atual: datetime):
        organizer_id = _ator_id(organizador, "organizer")
        referencia = normalizar_referencia(referencia_estorno)
        with _atomic(self.database):
            pagamento = self.pagamento_repo.buscar_por_id(pagamento_id)
            if pagamento is None:
                raise DomainException("Pagamento não encontrado.")
            if self.pagamento_repo.referencia_estorno_existe(referencia, excluir_id=pagamento.id):
                raise DomainException("Essa referência de devolução já foi registrada.")
            pagamento.confirmar_reembolso(referencia, organizer_id, momento_atual)
            self.pagamento_repo.salvar(pagamento)
            return pagamento


class RealizarCheckInUseCase:
    def __init__(self, credencial_repo, checkin_repo, inscricao_repo, evento_repo, database=None):
        self.credencial_repo, self.checkin_repo = credencial_repo, checkin_repo
        self.inscricao_repo, self.evento_repo = inscricao_repo, evento_repo
        self.database = database

    def executar(self, token: str, data_atual: date, momento_atual: datetime):
        validar_momento_local(momento_atual)
        if data_atual != momento_atual.date():
            raise CheckInInvalidoException("A data informada não corresponde ao instante do check-in.")
        with _atomic(self.database):
            credencial = self.credencial_repo.buscar_por_token(token.strip())
            if credencial is None:
                raise CheckInInvalidoException("Credencial inválida ou inexistente.")
            inscricao = self.inscricao_repo.buscar_por_id(credencial.inscricao_id)
            if inscricao is None or inscricao.status != StatusInscricao.CONFIRMED:
                raise CheckInInvalidoException("A inscrição associada não está confirmada.")
            if inscricao.evento.data_evento != data_atual:
                raise CheckInInvalidoException("Check-in permitido apenas na data do evento.")
            if self.checkin_repo.existe_para_credencial(credencial.id):
                raise CheckInInvalidoException("Check-in duplicado proibido: credencial já utilizada.")
            checkin = CheckIn(credencial.id, inscricao.evento.id, momento_atual)
            self.checkin_repo.salvar(checkin)
            return checkin

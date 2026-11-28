"""Exceções específicas do domínio."""
class DomainException(Exception):
    pass


class AcessoNegadoException(DomainException):
    pass


class LoteIndisponivelException(DomainException):
    pass


class WorkshopSemVagasException(DomainException):
    pass


class ConflitoHorarioWorkshopException(DomainException):
    pass


class InscricaoExpiradaException(DomainException):
    pass


class CheckInInvalidoException(DomainException):
    pass


class CancelamentoInvalidoException(DomainException):
    pass

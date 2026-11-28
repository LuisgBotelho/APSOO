"""Interfaces dos repositórios usados pelos casos de uso."""
from abc import ABC, abstractmethod
from typing import List, Optional
import uuid

from src.domain.models import Evento, Inscricao, Credencial, CheckIn, Pagamento


class EventoRepository(ABC):
    @abstractmethod
    def buscar_por_id(self, evento_id: uuid.UUID) -> Optional[Evento]:
        raise NotImplementedError

    @abstractmethod
    def listar_todos(self) -> List[Evento]:
        raise NotImplementedError

    @abstractmethod
    def salvar(self, evento: Evento) -> None:
        raise NotImplementedError


class InscricaoRepository(ABC):
    @abstractmethod
    def buscar_por_id(self, inscricao_id: uuid.UUID) -> Optional[Inscricao]:
        raise NotImplementedError

    @abstractmethod
    def listar_todos(self) -> List[Inscricao]:
        raise NotImplementedError

    @abstractmethod
    def listar_pendentes(self) -> List[Inscricao]:
        raise NotImplementedError

    @abstractmethod
    def listar_por_participante(self, participante_id: uuid.UUID) -> List[Inscricao]:
        raise NotImplementedError

    @abstractmethod
    def salvar(self, inscricao: Inscricao) -> None:
        raise NotImplementedError


class CredencialRepository(ABC):
    @abstractmethod
    def buscar_por_token(self, token: str) -> Optional[Credencial]:
        raise NotImplementedError

    @abstractmethod
    def buscar_por_inscricao(self, inscricao_id: uuid.UUID) -> Optional[Credencial]:
        raise NotImplementedError

    @abstractmethod
    def salvar(self, credencial: Credencial) -> None:
        raise NotImplementedError


class CheckInRepository(ABC):
    @abstractmethod
    def existe_para_credencial(self, credencial_id: uuid.UUID) -> bool:
        raise NotImplementedError

    @abstractmethod
    def salvar(self, checkin: CheckIn) -> None:
        raise NotImplementedError


class PagamentoRepository(ABC):
    @abstractmethod
    def salvar(self, pagamento: Pagamento) -> None:
        raise NotImplementedError

    @abstractmethod
    def buscar_por_id(self, pagamento_id: uuid.UUID) -> Optional[Pagamento]:
        raise NotImplementedError

    @abstractmethod
    def listar_por_inscricao(self, inscricao_id: uuid.UUID) -> List[Pagamento]:
        raise NotImplementedError

    @abstractmethod
    def listar_todos(self) -> List[Pagamento]:
        raise NotImplementedError

    @abstractmethod
    def referencia_existe(self, referencia: str, excluir_id: Optional[uuid.UUID] = None) -> bool:
        raise NotImplementedError

    @abstractmethod
    def referencia_estorno_existe(self, referencia: str,
                                excluir_id: Optional[uuid.UUID] = None) -> bool:
        raise NotImplementedError

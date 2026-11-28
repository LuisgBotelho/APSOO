from dataclasses import dataclass
from datetime import datetime
import uuid
from abc import ABC, abstractmethod

@dataclass
class InscricaoConfirmadaEvent:
    """Evento de domínio publicado ao liquidar o pagamento com sucesso."""
    inscricao_id: uuid.UUID
    evento_id: uuid.UUID
    participante_nome: str
    participante_email: str
    confirmado_em: datetime

class InscricaoObserver(ABC):
    """Interface do padrão Observer."""
    @abstractmethod
    def notificar(self, evento: InscricaoConfirmadaEvent) -> None:
        pass

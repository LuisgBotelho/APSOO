"""Políticas substituíveis de desconto (Strategy)."""
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import List, Tuple

from src.domain.models import Participante, Lote, Workshop


class PoliticaDesconto(ABC):
    @abstractmethod
    def calcular_desconto(
        self, participante: Participante, lote: Lote, workshops: List[Workshop]
    ) -> Decimal:
        raise NotImplementedError


class DescontoEstudante(PoliticaDesconto):
    """20% de desconto sobre o ingresso para participantes estudantes."""
    def __init__(self, percentual: Decimal = Decimal("0.20")):
        if percentual < 0 or percentual > 1:
            raise ValueError("O percentual de desconto deve estar entre 0 e 1.")
        self.percentual = percentual

    def calcular_desconto(
        self, participante: Participante, lote: Lote, workshops: List[Workshop]
    ) -> Decimal:
        if not participante.eh_estudante:
            return Decimal("0.00")
        return (lote.preco * self.percentual).quantize(Decimal("0.01"))


class DescontoComboWorkshop(PoliticaDesconto):
    """15% de desconto sobre o ingresso ao selecionar pelo menos dois workshops."""
    def __init__(self, min_workshops: int = 2, percentual: Decimal = Decimal("0.15")):
        if min_workshops < 1 or percentual < 0 or percentual > 1:
            raise ValueError("Configuração de desconto de combo inválida.")
        self.min_workshops = min_workshops
        self.percentual = percentual

    def calcular_desconto(
        self, participante: Participante, lote: Lote, workshops: List[Workshop]
    ) -> Decimal:
        if len(workshops) < self.min_workshops:
            return Decimal("0.00")
        return (lote.preco * self.percentual).quantize(Decimal("0.01"))


class CalculadoraPreco:
    """Escolhe a maior política elegível; descontos não são cumulativos."""
    def __init__(self, politicas: List[PoliticaDesconto] = None):
        self.politicas = politicas if politicas is not None else [DescontoEstudante(), DescontoComboWorkshop()]

    def calcular(
        self, participante: Participante, lote: Lote, workshops: List[Workshop]
    ) -> Tuple[Decimal, Decimal, Decimal]:
        valor_original = lote.preco
        descontos = [politica.calcular_desconto(participante, lote, workshops)
                     for politica in self.politicas]
        maior_desconto = min(max(descontos, default=Decimal("0.00")), valor_original)
        valor_final = max(valor_original - maior_desconto, Decimal("0.00"))
        return valor_original, maior_desconto, valor_final

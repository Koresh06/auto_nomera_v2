from decimal import Decimal
from dataclasses import dataclass

from src.domain.entities.base import Entity
from src.domain.enums.publication_service import (
    PublicationServiceStatus,
    PublicationServiceType,
)


@dataclass(kw_only=True)
class PublicationService(Entity):
    type: PublicationServiceType
    status: PublicationServiceStatus = PublicationServiceStatus.ACTIVE
    price_paid: Decimal | None = None
    params: dict | None = None

    def __post_init__(self) -> None:
        if self.params is None:
            self.params = {}

    def mark_used(self) -> None:
        self.status = PublicationServiceStatus.USED
        self.touch()

    def cancel(self) -> None:
        self.status = PublicationServiceStatus.CANCELED
        self.touch()

    def to_dict(self) -> dict:
        return {
            "type": self.type.value,
            "status": self.status.value,
            "price_paid": self.price_paid,
            "params": self.params,
        }

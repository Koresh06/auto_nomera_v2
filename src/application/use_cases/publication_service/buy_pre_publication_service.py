from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from src.application.exceptions.service_definition import ServiceNotAvailableException
from src.application.exceptions.user import UserNotFoundException
from src.application.ports.balance.balance_ledger import BalanceLedger
from src.application.ports.publication_service.service_definition_repo import (
    ServiceDefinitionRepository,
)
from src.application.ports.user.user_repo import UserRepository
from src.application.use_cases.base import UseCase, UseCaseRequest
from src.domain.entities.balance_transaction import BalanceTransaction
from src.domain.enums.balance import BalanceTransactionKind
from src.domain.enums.publication_service import PublicationServiceType
from src.infrastructure.database.transaction_manager.base import TransactionManager


@dataclass(frozen=True, eq=False)
class BuyPrePublicationServiceRequest(UseCaseRequest):
    user_id: int
    days: int = 30
    request_id: UUID | None = None


@dataclass(kw_only=True)
class BuyPrePublicationServiceUseCase(UseCase[BuyPrePublicationServiceRequest, None]):
    user_repo: UserRepository
    ledger: BalanceLedger
    service_def_repo: ServiceDefinitionRepository
    transaction_manager: TransactionManager

    async def __call__(self, command: BuyPrePublicationServiceRequest) -> None:
        definition = await self.service_def_repo.get_by_type(
            PublicationServiceType.PRE_PUBLICATION
        )
        if not definition.is_active:
            raise ServiceNotAvailableException()

        user = await self.user_repo.get_by_id_for_update(command.user_id)
        if user is None:
            raise UserNotFoundException

        if command.request_id is not None and await self.ledger.get_by_request_id(
            command.request_id
        ):
            await self.transaction_manager.rollback()
            return

        price = Decimal(definition.price)
        user.charge(price)
        user.activate_pre_publication(days=command.days)
        await self.user_repo.save(user)
        await self.ledger.record(
            BalanceTransaction.of(
                user,
                amount=-price,
                request_id=command.request_id,
                kind=BalanceTransactionKind.PRE_PUBLICATION_PURCHASE,
                description=f"{definition.title}, {command.days} дн.",
            )
        )
        await self.transaction_manager.commit()

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from src.application.exceptions.ad import AdNotFoundException
from src.application.exceptions.publication import PublicationNotFoundException
from src.application.exceptions.service_definition import ServiceNotAvailableException
from src.application.exceptions.user import UserNotFoundException
from src.application.ports.ad.ad_repo import AdRepository
from src.application.ports.balance.balance_ledger import BalanceLedger
from src.application.ports.publication.publication_repo import PublicationRepository
from src.application.ports.publication_service.service_definition_repo import (
    ServiceDefinitionRepository,
)
from src.application.ports.user.user_repo import UserRepository
from src.application.use_cases.base import UseCase, UseCaseRequest
from src.domain.entities.balance_transaction import BalanceTransaction
from src.domain.entities.publication_service import PublicationService
from src.domain.enums.balance import BalanceTransactionKind
from src.domain.enums.publication_service import PublicationServiceType
from src.domain.services.publication.service_eligibility import (
    ensure_service_allowed_for_ad_type,
)
from src.infrastructure.database.transaction_manager.base import TransactionManager


@dataclass(frozen=True, eq=False)
class BuyPublicationServiceRequest(UseCaseRequest):
    publication_id: int
    service_type: PublicationServiceType
    user_id: int
    params: dict | None = None
    request_id: UUID | None = None


@dataclass(kw_only=True)
class BuyPublicationServiceUseCase(UseCase[BuyPublicationServiceRequest, bool]):
    user_repo: UserRepository
    publication_repo: PublicationRepository
    ad_repo: AdRepository
    ledger: BalanceLedger
    service_def_repo: ServiceDefinitionRepository
    transaction_manager: TransactionManager

    async def __call__(self, command: BuyPublicationServiceRequest) -> bool:
        definition = await self.service_def_repo.get_by_type(command.service_type)
        if not definition.is_active:
            raise ServiceNotAvailableException()

        user = await self.user_repo.get_by_id_for_update(command.user_id)
        if user is None:
            raise UserNotFoundException

        if command.request_id is not None and await self.ledger.get_by_request_id(
            command.request_id
        ):
            await self.transaction_manager.rollback()
            return False

        publication = await self.publication_repo.get_by_id_for_update(
            command.publication_id
        )
        if publication is None:
            raise PublicationNotFoundException(command.publication_id)

        ad = await self.ad_repo.get_by_id(publication.ad_id)
        if ad is None:
            raise AdNotFoundException(publication.ad_id)
        # id публикации приходит из callback_data, который клиент может
        # подделать: без этой проверки можно было купить «Вне очереди» для
        # чужого объявления и выпустить его в обход выбранного владельцем слота.
        if ad.user_id != command.user_id:
            raise PublicationNotFoundException(command.publication_id)

        # AUD-19: проверяем ДО списания денег — иначе пользователь платит за
        # услугу, которая не может быть применена к этому типу объявления.
        ensure_service_allowed_for_ad_type(
            service_type=command.service_type, ad_type=ad.ad_type
        )

        default_params = (
            {"days": definition.duration_days} if definition.duration_days else {}
        )
        params = {**default_params, **(command.params or {})}

        price = Decimal(definition.price)
        service = PublicationService(
            type=command.service_type,
            price_paid=price,
            params=params,
        )
        publication.add_service(service)
        user.charge(price)
        await self.user_repo.save(user)
        await self.ledger.record(
            BalanceTransaction.of(
                user,
                amount=-price,
                request_id=command.request_id,
                kind=BalanceTransactionKind.SERVICE_PURCHASE,
                region_id=publication.region_id,
                publication_id=publication.id,
                description=definition.title,
            )
        )
        await self.publication_repo.save(publication)

        await self.transaction_manager.commit()
        return True

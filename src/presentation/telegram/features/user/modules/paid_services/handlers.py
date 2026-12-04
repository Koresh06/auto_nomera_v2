from uuid import NAMESPACE_URL, uuid5
from decimal import Decimal
from typing import Any

from dishka.integrations.aiogram_dialog import inject, FromDishka
from aiogram.types import CallbackQuery
from aiogram_dialog import DialogManager
from aiogram_dialog.widgets.kbd import Button

from src.application.use_cases.service_difinition.get_by_id import (
    GetByIdServiceDefinitionRequest,
)
from src.domain.enums.payment import PaymentPurpose
from src.domain.enums.publication import PublicationStatus
from src.domain.enums.publication_service import PublicationServiceType
from src.domain.exceptions.user import InsufficientBalance
from src.application.dtos.publication import PublicationDTO
from src.application.dtos.service_definition import ServiceDefinitionDTO
from src.application.exceptions.publication import PublicationNotFoundException
from src.application.mediator import Mediator
from src.application.use_cases.publication.get_by_id import GetPublicationByIdRequest
from src.application.use_cases.publication_service.apply_service import (
    ApplyServiceToPublishedRequest,
)
from src.application.use_cases.publication_service.buy_pre_publication_service import (
    BuyPrePublicationServiceRequest,
)
from src.application.use_cases.publication_service.buy_publication_service import (
    BuyPublicationServiceRequest,
)
from src.application.use_cases.publication_service.priority_publish_publication import (
    PriorityPublishPublicationRequest,
)
from src.presentation.telegram.features.user.modules.payment.helpers import (
    PaymentStartParams,
    start_payment,
)


async def on_ad_selected_service(
    callback: CallbackQuery,
    widget: Any,
    dialog_manager: DialogManager,
    item_id: str,
) -> None:
    dialog_manager.dialog_data["selected_pub_id"] = int(item_id)
    await dialog_manager.next()


@inject
async def on_confirm_buy_service(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    mediator: FromDishka[Mediator],
) -> None:
    user_id: int = dialog_manager.dialog_data["user_id"]
    service_type_raw = dialog_manager.start_data["service_type"]
    service_type: PublicationServiceType = PublicationServiceType(service_type_raw)
    pub_id: int = dialog_manager.dialog_data["selected_pub_id"]
    definition_id: int = dialog_manager.dialog_data["definition_id"]
    definition: ServiceDefinitionDTO = await mediator.handle(
        GetByIdServiceDefinitionRequest(definition_id)
    )

    try:
        purchased: bool = await mediator.handle(
            BuyPublicationServiceRequest(
                user_id=user_id,
                publication_id=pub_id,
                service_type=service_type,
                request_id=uuid5(
                    NAMESPACE_URL,
                    f"telegram:service:{user_id}:{pub_id}:{service_type.value}:{dialog_manager.current_context().id}",
                ),
            )
        )
        if not purchased:
            await callback.answer("Эта покупка уже обработана.")
            return
        pub: PublicationDTO = await mediator.handle(
            GetPublicationByIdRequest(publication_id=pub_id)
        )
        if service_type == PublicationServiceType.PRIORITY_PUBLISH:
            await mediator.handle(
                PriorityPublishPublicationRequest(publication_id=pub_id)
            )
        elif pub.status == PublicationStatus.PUBLISHED:
            await mediator.handle(
                ApplyServiceToPublishedRequest(
                    publication_id=pub_id,
                    service_type=service_type,
                )
            )
        await callback.answer("✅ Услуга подключена!", show_alert=True)
        await dialog_manager.done()
    except PublicationNotFoundException:
        # публикацию успели удалить — или id подделан (чужая публикация)
        await callback.answer("⚠️ Объявление не найдено.", show_alert=True)
        await dialog_manager.done()
    except InsufficientBalance:
        await start_payment(
            dialog_manager,
            user_id=callback.from_user.id,
            chat_id=callback.message.chat.id,
            params=PaymentStartParams(
                purpose=PaymentPurpose.PUBLICATION_SERVICE,
                amount=Decimal(definition.price),
                description=definition.title,
                purpose_id=pub_id,
                return_state="PaidServiceSG:start",
                return_data={},
                meta={"service_type": service_type_raw},
            ),
        )


@inject
async def on_confirm_buy_pre_publication(
    callback: CallbackQuery,
    widget: Button,
    dialog_manager: DialogManager,
    mediator: FromDishka[Mediator],
) -> None:
    user_id: int = dialog_manager.dialog_data["user_id"]
    definition_id: int = dialog_manager.dialog_data["definition_id"]
    was_active = dialog_manager.dialog_data.get("already_active_flag", False)

    definition: ServiceDefinitionDTO = await mediator.handle(
        GetByIdServiceDefinitionRequest(definition_id)
    )

    try:
        await mediator.handle(
            BuyPrePublicationServiceRequest(
                user_id=user_id,
                days=definition.duration_days or 30,
                request_id=uuid5(
                    NAMESPACE_URL,
                    f"telegram:subscription:{user_id}:{callback.message.message_id}:{dialog_manager.current_context().id}",
                ),
            )
        )
        action_text = "продлена" if was_active else "подключена"
        await callback.answer(
            f"✅ Подписка {action_text} на {definition.duration_days} дн.!",
            show_alert=True,
        )
        await dialog_manager.done()
    except InsufficientBalance:
        await start_payment(
            dialog_manager,
            user_id=callback.from_user.id,
            chat_id=callback.message.chat.id,
            params=PaymentStartParams(
                purpose=PaymentPurpose.PRE_PUBLICATION,
                amount=Decimal(definition.price),
                description=definition.title,
                return_state="UserMenuSG:menu",
                return_data={},
                meta={"days": definition.duration_days or 30},
            ),
        )

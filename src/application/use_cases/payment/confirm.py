import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timezone

import sentry_sdk

from src.application.exceptions.payment import (
    PaymentNotFoundByExternalException,
    PaymentReceiptMismatch,
    PaymnetNotFountPurposeException,
)
from src.application.exceptions.user import UserNotFoundException
from src.application.ports.ad.ad_repo import AdRepository
from src.application.ports.balance.balance_ledger import BalanceLedger
from src.application.ports.dialog.teleport import DialogTeleporter
from src.application.ports.payment.payment_repo import PaymentRepository
from src.application.ports.publication.publication_repo import PublicationRepository
from src.application.ports.publication_service.service_definition_repo import (
    ServiceDefinitionRepository,
)
from src.application.ports.user.user_repo import UserRepository
from src.application.services.notification.notification_service import (
    NotificationService,
)
from src.application.services.payment_notifier import PaymentNotifier
from src.application.use_cases.base import UseCase, UseCaseRequest
from src.application.use_cases.publication.confirm_paid_slot_and_schedule_publication import (
    ConfirmPaidSlotAndSchedulePublicationRequest,
    ConfirmPaidSlotAndSchedulePublicationUseCase,
)
from src.application.use_cases.publication_service.apply_service import (
    ApplyServiceToPublishedRequest,
    ApplyServiceToPublishedUseCase,
)
from src.application.use_cases.publication_service.priority_publish_publication import (
    PriorityPublishPublicationRequest,
    PriorityPublishPublicationUseCase,
)
from src.domain.entities.balance_transaction import BalanceTransaction
from src.domain.entities.payment import Payment, PaymentStatus
from src.domain.entities.publication import Publication
from src.domain.entities.user import User
from src.domain.entities.publication_service import PublicationService
from src.domain.enums.balance import BalanceTransactionKind
from src.domain.enums.payment import PaymentPurpose
from src.domain.enums.publication import PublicationStatus
from src.domain.enums.publication_service import PublicationServiceType
from src.domain.exceptions.publication import ServiceAlreadyAdded, ServiceNotAllowed
from src.domain.services.publication.service_eligibility import (
    ensure_service_allowed_for_ad_type,
)
from src.domain.services.slots.slot_reservation_service import SlotReservationService
from src.domain.value_objects.slot_key import SlotKey
from src.infrastructure.database.transaction_manager.base import TransactionManager

logger = logging.getLogger(__name__)


@dataclass(frozen=True, eq=False)
class ConfirmPaymentRequest(UseCaseRequest):
    external_id: str
    now_utc: datetime | None = None
    stars_amount: int | None = None
    payer_tg_id: int | None = None


@dataclass(kw_only=True)
class ConfirmPaymentUseCase(UseCase[ConfirmPaymentRequest, None]):
    payment_repo: PaymentRepository
    user_repo: UserRepository
    ledger: BalanceLedger
    publication_repo: PublicationRepository
    ad_repo: AdRepository
    service_def_repo: ServiceDefinitionRepository
    confirm_paid_slot: ConfirmPaidSlotAndSchedulePublicationUseCase
    apply_service_to_published: ApplyServiceToPublishedUseCase
    priority_publish: PriorityPublishPublicationUseCase
    reservation_service: SlotReservationService
    teleporter: DialogTeleporter
    notification_service: NotificationService
    payment_notifier: PaymentNotifier
    transaction_manager: TransactionManager

    async def __call__(self, command: ConfirmPaymentRequest) -> None:
        logger.info(f"[ConfirmPayment:start] external_id={command.external_id}")
        now = command.now_utc or datetime.now(timezone.utc)

        # FOR UPDATE: блокируем строку платежа до конца транзакции, чтобы
        # повторный webhook / повторная доставка задачи confirm_payment для
        # того же external_id не смогли обработаться параллельно и задвоить
        # начисление баланса/услуги.
        payment = await self.payment_repo.get_by_external_id_for_update(
            command.external_id
        )
        if payment is None:
            logger.warning(
                f"[ConfirmPayment:not_found] external_id={command.external_id}"
            )
            raise PaymentNotFoundByExternalException(command.external_id)

        logger.info(
            f"[ConfirmPayment:loaded] payment_id={payment.id} status={payment.status} "
            f"purpose={payment.purpose}"
        )

        if command.stars_amount is not None and not payment.matches_stars_invoice(
            command.stars_amount
        ):
            raise PaymentReceiptMismatch()

        if payment.status == PaymentStatus.PAID:
            logger.info(
                f"[ConfirmPayment:already_paid] external_id={command.external_id}"
            )
            return

        user = await self.user_repo.get_by_id_for_update(payment.user_id)
        if user is None:
            raise UserNotFoundException(payment.user_id)
        if command.stars_amount is not None and user.tg_id != command.payer_tg_id:
            raise PaymentReceiptMismatch()

        payment.mark_paid(now)
        await self.payment_repo.save(payment)
        logger.info(f"[ConfirmPayment:marked_paid] payment_id={payment.id}")

        extra: dict = {}

        if payment.purpose == PaymentPurpose.BALANCE_TOPUP:
            logger.info("[ConfirmPayment:branch] BALANCE_TOPUP")
            user.top_up(payment.amount)
            await self.user_repo.save(user)
            await self.ledger.record(
                BalanceTransaction.of(
                    user,
                    amount=payment.amount,
                    kind=BalanceTransactionKind.TOPUP,
                    payment_id=payment.id,
                )
            )

        elif payment.purpose == PaymentPurpose.PUBLICATION_SERVICE:
            service_type_raw = payment.meta.get("service_type")
            if not service_type_raw:
                raise PaymnetNotFountPurposeException(command.external_id)
            service_type = PublicationServiceType(service_type_raw)

            publication = await self.publication_repo.get_by_id_for_update(
                payment.purpose_id
            )
            ad = (
                await self.ad_repo.get_by_id(publication.ad_id) if publication else None
            )
            if (
                publication is None
                or ad is None
                or ad.user_id != user.id
                or publication.status
                in (PublicationStatus.CANCELED, PublicationStatus.REPLACED)
                or (
                    service_type == PublicationServiceType.PRIORITY_PUBLISH
                    and publication.status
                    not in (PublicationStatus.SCHEDULED, PublicationStatus.PUBLISHED)
                )
            ):
                await self._compensate_purchase(
                    user, payment, publication, "Публикация для услуги недоступна"
                )
                return

            try:
                ensure_service_allowed_for_ad_type(
                    service_type=service_type, ad_type=ad.ad_type
                )
                definition = await self.service_def_repo.get_by_type(service_type)
                default_params = (
                    {"days": definition.duration_days}
                    if definition.duration_days
                    else {}
                )

                service = PublicationService(
                    type=service_type,
                    price_paid=payment.amount,
                    params=default_params,
                )
                publication.add_service(service)
            except (ServiceNotAllowed, ServiceAlreadyAdded):
                await self._compensate_purchase(
                    user, payment, publication, "Услуга недоступна или уже активна"
                )
                return

            await self.publication_repo.save(publication)
            await self.transaction_manager.commit()
            logger.info(
                f"[ConfirmPayment:service_applied] pub_id={publication.id} type={definition.type}"
            )

            effect_failed = False
            try:
                if definition.type == PublicationServiceType.PRIORITY_PUBLISH:
                    await self.priority_publish(
                        PriorityPublishPublicationRequest(publication_id=publication.id)
                    )
                    logger.info(
                        f"[ConfirmPayment:priority_published] pub_id={publication.id}"
                    )
                elif publication.status == PublicationStatus.PUBLISHED:
                    await self.apply_service_to_published(
                        ApplyServiceToPublishedRequest(
                            publication_id=publication.id,
                            service_type=definition.type,
                        )
                    )
            except Exception as e:
                effect_failed = True
                # Деньги списаны и услуга уже ACTIVE (закоммичено выше) — если
                # применение эффекта падает, НЕ роняем весь confirm_payment:
                # пользователь должен получить уведомление и вернуться в диалог,
                # а инцидент должен быть громко виден для ручной проверки.
                logger.error(
                    f"[ConfirmPayment:apply_effect_failed] pub_id={publication.id} "
                    f"service_type={definition.type} payment_id={payment.id}: {e}"
                )
                sentry_sdk.capture_exception(e)

            logger.info(f"[ConfirmPayment:before_notify] payment_id={payment.id}")
            await self.payment_notifier.notify_user(
                payment,
                extra={"title": definition.title, "effect_failed": effect_failed},
            )

            try:
                await self.payment_notifier.notify_admins(payment, user)
                logger.info(f"[ConfirmPayment:admin_notified] payment_id={payment.id}")
            except Exception as e:
                # AUD-22/28: деньги реально списаны/услуга применена — сбой
                # уведомления админа не должен быть виден только в обычных
                # логах, если никто их не читает в реальном времени.
                logger.error(f"[ConfirmPayment] admin notify failed: {e}")
                sentry_sdk.capture_exception(e)
            logger.info(f"[ConfirmPayment:before_teleport] payment_id={payment.id}")
            await self._teleport_back(payment)
            logger.info(f"[ConfirmPayment:after_teleport] payment_id={payment.id}")
            return

        elif payment.purpose == PaymentPurpose.PRE_PUBLICATION:
            logger.info("[ConfirmPayment:branch] PRE_PUBLICATION")
            days = payment.meta.get("days", 30)
            was_active = user.has_pre_publication
            user.activate_pre_publication(days)
            await self.user_repo.save(user)
            extra["days"] = days
            extra["was_active"] = was_active

        elif payment.purpose == PaymentPurpose.SLOT:
            logger.info("[ConfirmPayment:branch] SLOT")
            return_data = payment.meta.get("return_data", {})

            if payment.purpose_id:
                publication = await self.publication_repo.get_by_id_for_update(
                    payment.purpose_id
                )
                ad = (
                    await self.ad_repo.get_by_id(publication.ad_id)
                    if publication
                    else None
                )
                if (
                    publication is None
                    or ad is None
                    or ad.user_id != user.id
                    or publication.status
                    not in (PublicationStatus.AWAITING_PAYMENT, PublicationStatus.DRAFT)
                    or publication.slot is None
                    or publication.publish_at_utc is None
                ):
                    await self._compensate_purchase(
                        user,
                        payment,
                        publication,
                        "Слот для публикации недоступен или уже назначен",
                    )
                    return

                # Оплаченный слот выдаётся всегда — даже если его уже занял
                # другой пользователь (платный слот не эксклюзивный).
                await self.confirm_paid_slot(
                    ConfirmPaidSlotAndSchedulePublicationRequest(
                        publication_id=publication.id,
                        user_id=payment.user_id,
                        ad_id=publication.ad_id,
                    )
                )
                extra["slot_text"] = (
                    f"{publication.publish_at_utc:%d.%m}-{publication.publish_at_utc:%H:%M}"
                )
            elif "slot" in return_data:
                slot_dict = return_data["slot"]
                slot = SlotKey(
                    region_id=slot_dict["region_id"],
                    local_day=date.fromisoformat(slot_dict["slot_day"]),
                    local_time=time.fromisoformat(slot_dict["slot_time"]),
                )

                await self.reservation_service.converted_repo.mark_converted(
                    slot=slot,
                    user_id=payment.user_id,
                    ad_id=None,
                )
                extra["slot_text"] = f"{slot.local_day:%d.%m} {slot.local_time:%H:%M}"
                logger.info(
                    f"[ConfirmPayment:slot_converted] user_id={payment.user_id} "
                    f"slot={slot.local_day} {slot.local_time}"
                )
            else:
                raise PaymnetNotFountPurposeException(command.external_id)

        await self.transaction_manager.commit()

        logger.info(
            f"[ConfirmPayment:before_notify] payment_id={payment.id} extra={extra}"
        )
        await self.payment_notifier.notify_user(payment, extra)
        try:
            await self.payment_notifier.notify_admins(payment, user)
            logger.info(f"[ConfirmPayment:admin_notified] payment_id={payment.id}")
        except Exception as e:
            logger.error(f"[ConfirmPayment] admin notify failed: {e}")
            sentry_sdk.capture_exception(e)
        logger.info(f"[ConfirmPayment:before_teleport] payment_id={payment.id}")
        await self._teleport_back(payment)
        logger.info(f"[ConfirmPayment:after_teleport] payment_id={payment.id}")

        logger.info(
            f"[ConfirmPayment:done] external_id={command.external_id} purpose={payment.purpose}"
        )

    async def _compensate_purchase(
        self, user: User, payment: Payment, publication: Publication | None, reason: str
    ) -> None:
        user.top_up(payment.amount)
        await self.user_repo.save(user)
        transaction_id = await self.ledger.record(
            BalanceTransaction.of(
                user,
                amount=payment.amount,
                kind=BalanceTransactionKind.COMPENSATION,
                region_id=publication.region_id if publication else None,
                payment_id=payment.id,
                publication_id=publication.id if publication else None,
                description=reason,
            )
        )
        await self.transaction_manager.commit()
        logger.info(
            "payment_compensated payment_id=%s user_id=%s transaction_id=%s amount=%s",
            payment.id,
            user.id,
            transaction_id,
            payment.amount,
        )
        await self.payment_notifier.notify_user(
            payment,
            extra={"service_not_allowed": True, "compensated_amount": payment.amount},
        )
        if payment.purpose != PaymentPurpose.SLOT:
            await self._teleport_back(payment)

    async def _teleport_back(self, payment: Payment) -> None:
        return_to = payment.meta.get("return_to")
        return_state = payment.meta.get("return_state")
        return_data = payment.meta.get("return_data", {})

        logger.info(
            f"[ConfirmPayment:teleport_check] return_to={return_to} "
            f"return_state={return_state!r}"
        )

        if not return_to or not return_state:
            logger.warning(
                f"[ConfirmPayment:teleport_skip] return_to_empty={not return_to} "
                f"return_state_empty={not return_state}"
            )
            return

        try:
            await self.teleporter.start(
                user_id=return_to["user_id"],
                chat_id=return_to["chat_id"],
                state_key=return_state,
                data=return_data,
            )
            logger.info(f"[ConfirmPayment:teleport_success] state_key={return_state}")
        except Exception as e:
            # AUD-22: это происходит ПОСЛЕ того, как пользователю уже
            # отправили "оплата прошла" — если он не вернётся в прежний
            # диалог, он должен хотя бы узнать, что сама оплата точно
            # прошла и что делать дальше. WARNING без Sentry был бы не виден
            # никому, кто не читает логи в реальном времени.
            logger.error(f"[ConfirmPayment:teleport_failed] {e}")
            sentry_sdk.capture_exception(e)
            try:
                await self.notification_service.notify_user(
                    tg_id=return_to["user_id"],
                    text=(
                        "✅ Оплата прошла успешно.\n"
                        "Чтобы продолжить, откройте главное меню: /start"
                    ),
                )
            except Exception:
                logger.exception(
                    f"[ConfirmPayment:teleport_fallback_notify_failed] "
                    f"payment_id={payment.id}"
                )

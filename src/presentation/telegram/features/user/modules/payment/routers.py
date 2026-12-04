import logging
from aiogram import Router, F
from aiogram.types import PreCheckoutQuery, Message
from dishka import FromDishka
from dishka.integrations.aiogram import inject

from src.application.exceptions.payment import PaymentReceiptMismatch
from src.application.ports.payment.payment_repo import PaymentRepository
from src.application.ports.user.user_repo import UserRepository
from src.domain.enums.payment import PaymentStatus
from src.application.mediator import Mediator
from src.application.use_cases.payment.confirm import ConfirmPaymentRequest


logger = logging.getLogger(__name__)


router = Router()


@router.pre_checkout_query()
@inject
async def pre_checkout_handler(
    query: PreCheckoutQuery,
    payment_repo: FromDishka[PaymentRepository],
    user_repo: FromDishka[UserRepository],
) -> None:
    payment = await payment_repo.get_by_external_id(query.invoice_payload)
    if (
        query.currency == "XTR"
        and payment is not None
        and payment.status == PaymentStatus.PENDING
        and payment.matches_stars_invoice(query.total_amount)
    ):
        user = await user_repo.get_by_id(payment.user_id)
        if (
            user is not None
            and user.tg_id == query.from_user.id
            and not user.is_blocked
            and not user.is_payment_blocked
        ):
            await query.answer(ok=True)
            return
    await query.answer(
        ok=False, error_message="Этот счёт недоступен. Создайте новый счёт."
    )


@router.message(F.successful_payment)
@inject
async def process_successful_payment(
    message: Message,
    mediator: FromDishka[Mediator],
) -> None:
    """
    Обрабатывает успешную оплату через Telegram Stars.
    payload инвойса == external_id платежа.
    """
    successful_payment = message.successful_payment
    if successful_payment is None or message.from_user is None:
        return
    external_id = successful_payment.invoice_payload
    amount_xtr = successful_payment.total_amount
    currency = successful_payment.currency

    logger.info(
        f"[Stars:successful_payment] external_id={external_id} "
        f"amount={amount_xtr} currency={currency}"
    )

    try:
        if currency != "XTR":
            raise PaymentReceiptMismatch()
        await mediator.handle(
            ConfirmPaymentRequest(
                external_id=external_id,
                stars_amount=amount_xtr,
                payer_tg_id=message.from_user.id,
            )
        )
        logger.info(f"[Stars:confirmed] external_id={external_id}")
    except PaymentReceiptMismatch:
        logger.warning("stars_receipt_mismatch external_id=%s", external_id)
        await message.answer("❌ Платёж требует проверки. Свяжитесь с поддержкой.")
    except Exception as e:
        logger.exception(f"[Stars:error] external_id={external_id} error={e}")
        await message.answer(
            "❌ Ошибка при подтверждении платежа. Свяжитесь с поддержкой."
        )

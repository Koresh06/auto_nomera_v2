from decimal import Decimal
from html import escape
from uuid import UUID, uuid4

from aiogram.types import CallbackQuery, Message
from aiogram_dialog import DialogManager
from aiogram_dialog.widgets.kbd import Button
from aiogram_dialog.widgets.input import ManagedTextInput
from dishka.integrations.aiogram_dialog import inject, FromDishka

from .states import UserBalanceAdminSG

from src.domain.entities.balance_transaction import BalanceTransaction
from src.domain.exceptions.user import InsufficientBalance
from src.application.dtos.user import UserDTO
from src.application.exceptions.user import UserNotFoundException
from src.application.mediator import Mediator
from src.application.use_cases.user.get_by_tg_id import GetTgIdRequest
from src.application.use_cases.user.admin_adjust_balance import (
    AdminAdjustBalanceCommand,
    BalanceChangedError,
)


@inject
async def on_user_id_entered(
    message: Message,
    widget: ManagedTextInput,
    dialog_manager: DialogManager,
    value: str,
    mediator: FromDishka[Mediator],
) -> None:
    try:
        tg_id = int(value.strip())
    except ValueError:
        await message.answer("⚠️ ID должен быть числом")
        return

    try:
        user: UserDTO = await mediator.handle(GetTgIdRequest(tg_id=tg_id))
    except UserNotFoundException:
        await message.answer("⚠️ Пользователь с таким ID не найден")
        return

    dialog_manager.dialog_data["user_id"] = user.id
    dialog_manager.dialog_data["tg_id"] = user.tg_id
    dialog_manager.dialog_data["username"] = user.username
    dialog_manager.dialog_data["current_balance"] = str(user.balance)

    await dialog_manager.next()


async def on_amount_entered(
    message: Message,
    widget: ManagedTextInput,
    dialog_manager: DialogManager,
    value: Decimal,
) -> None:
    data = dialog_manager.dialog_data
    data["amount_raw"] = str(value)
    await dialog_manager.next()


@inject
async def on_reason_entered(
    message: Message,
    widget: ManagedTextInput,
    dialog_manager: DialogManager,
    value: str,
    mediator: FromDishka[Mediator],
) -> None:
    reason = value.strip()
    if not 1 <= len(reason) <= 256 or "\x00" in reason:
        await message.answer("⚠️ Укажите причину длиной от 1 до 256 символов")
        return
    data = dialog_manager.dialog_data
    user: UserDTO = await mediator.handle(GetTgIdRequest(tg_id=data["tg_id"]))
    data.update(
        reason=reason, request_id=str(uuid4()), current_balance=str(user.balance)
    )
    await dialog_manager.next()


@inject
async def on_balance_confirm(
    callback: CallbackQuery,
    widget,
    dialog_manager: DialogManager,
    item_id: str,
    mediator: FromDishka[Mediator],
) -> None:
    data = dialog_manager.dialog_data
    if data.get("request_id") != item_id:
        await callback.answer("⚠️ Подтверждение устарело", show_alert=True)
        return

    try:
        tx: BalanceTransaction = await mediator.handle(
            AdminAdjustBalanceCommand(
                user_id=data["user_id"],
                amount=Decimal(data["amount_raw"]),
                admin_tg_id=callback.from_user.id,
                reason=data["reason"],
                request_id=UUID(item_id),
                expected_balance=Decimal(data["current_balance"]),
            )
        )
    except BalanceChangedError:
        await callback.answer(
            "⚠️ Баланс изменился. Проверьте новый остаток и повторите операцию.",
            show_alert=True,
        )
        await dialog_manager.switch_to(UserBalanceAdminSG.show_balance)
        return
    except InsufficientBalance:
        await callback.answer(
            "⚠️ Недостаточно средств для списания такой суммы", show_alert=True
        )
        return
    except (PermissionError, ValueError, UserNotFoundException):
        await callback.answer(
            "⚠️ Не удалось подтвердить операцию. Проверьте данные и права.",
            show_alert=True,
        )
        return

    operation = "Начисление" if tx.amount > 0 else "Списание"
    if callback.message is not None:
        await callback.message.answer(
            f"✅ {operation} · операция №{tx.id}\n"
            f"Пользователь: {tx.user_id} (Telegram {data['tg_id']})\n"
            f"Сумма: {tx.amount:+.2f} руб.\n"
            f"Баланс: {tx.balance_before:.2f} → {tx.balance_after:.2f} руб.\n"
            f"Причина: {escape(tx.description or '')}",
            parse_mode="HTML",
        )
    await callback.answer("✅ Баланс изменён")
    await dialog_manager.switch_to(UserBalanceAdminSG.show_balance)


async def open_history(
    callback: CallbackQuery, button: Button, manager: DialogManager
) -> None:
    manager.dialog_data["history_page"] = 0
    await manager.switch_to(UserBalanceAdminSG.history)


async def next_history(
    callback: CallbackQuery, button: Button, manager: DialogManager
) -> None:
    manager.dialog_data["history_page"] += 1


async def previous_history(
    callback: CallbackQuery, button: Button, manager: DialogManager
) -> None:
    manager.dialog_data["history_page"] = max(
        0, manager.dialog_data["history_page"] - 1
    )

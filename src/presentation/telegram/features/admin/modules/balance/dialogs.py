from aiogram.enums import ButtonStyle
from aiogram_dialog import Dialog, Window
from aiogram_dialog.widgets.kbd import (
    Button,
    Back,
    Cancel,
    Column,
    Row,
    Select,
    SwitchTo,
)
from aiogram_dialog.widgets.text import Const, Format
from aiogram_dialog.widgets.input import TextInput
from aiogram_dialog.widgets.style import Style

from src.presentation.telegram.features.error_handlers import on_input_error

from .states import (
    UserBalanceAdminSG,
)
from .getters import (
    getter_user_balance,
    getter_confirm,
    getter_history,
)
from .handlers import (
    on_user_id_entered,
    on_amount_entered,
    on_balance_confirm,
    on_reason_entered,
    open_history,
    next_history,
    previous_history,
)
from .validators import (
    validate_signed_amount,
)

admin_balance_dialog = Dialog(
    Window(
        Const(
            "🔎 <b>Введите Telegram ID пользователя</b>\n\n"
            "📌 Пример: <code>123456789</code>"
        ),
        TextInput(
            id="tg_id_input",
            on_success=on_user_id_entered,
        ),
        Cancel(
            Const("⬅️ Назад"),
            style=Style(style=ButtonStyle.PRIMARY),
        ),
        state=UserBalanceAdminSG.start,
    ),
    Window(
        Format(
            "👤 <b>{user.username}</b>\n"
            "🆔 <b>ID:</b> <code>{user.tg_id}</code>\n"
            "💰 <b>Баланс:</b> {balance}\n"
            "📞 <b>Телефон:</b> {user.phone}"
        ),
        SwitchTo(
            Const("💸 Изменить баланс"),
            id="to_change",
            state=UserBalanceAdminSG.change_balance,
        ),
        Button(Const("📜 История операций"), id="history", on_click=open_history),
        Back(
            Const("⬅️ Назад"),
            style=Style(style=ButtonStyle.PRIMARY),
        ),
        state=UserBalanceAdminSG.show_balance,
        getter=getter_user_balance,
    ),
    Window(
        Const(
            "<b>Введите сумму со знаком:</b>\n\n"
            "📈 <code>+500</code> — начислить\n"
            "📉 <code>-200</code> — списать"
        ),
        TextInput(
            id="balance_input",
            type_factory=validate_signed_amount,
            on_success=on_amount_entered,
            on_error=on_input_error,
        ),
        Back(
            Const("⬅️ Назад"),
            style=Style(style=ButtonStyle.PRIMARY),
        ),
        state=UserBalanceAdminSG.change_balance,
    ),
    Window(
        Const("📝 Укажите причину изменения баланса (до 256 символов)."),
        TextInput(id="reason_input", on_success=on_reason_entered),
        Back(Const("⬅️ Назад")),
        state=UserBalanceAdminSG.reason,
    ),
    Window(
        Format(
            "⚠️ <b>Подтвердите операцию:</b>\n\n"
            "👤 <b>ID:</b> <code>{tg_id}</code>\n"
            "💰 <b>Текущий баланс:</b> {current_balance} руб.\n"
            "{operation}: <b>{abs_amount} руб.</b>\n"
            "💰 <b>После операции:</b> {new_balance} руб.\n"
            "📝 <b>Причина:</b> {reason}"
        ),
        Column(
            Select(
                Const("✅ Подтвердить"),
                item_id_getter=str,
                items="requests",
                id="confirm_balance",
                on_click=on_balance_confirm,
                style=Style(style=ButtonStyle.SUCCESS),
            ),
            SwitchTo(
                Const("❌ Отменить"),
                id="cancel_adjust",
                state=UserBalanceAdminSG.show_balance,
            ),
        ),
        state=UserBalanceAdminSG.confirm,
        getter=getter_confirm,
    ),
    Window(
        Format("📜 <b>История операций</b> · {tg_id}\nСтраница {page}\n\n{entries}"),
        Row(
            Button(
                Const("⬅️ Предыдущая"),
                id="history_prev",
                on_click=previous_history,
                when="has_prev",
            ),
            Button(
                Const("Следующая ➡️"),
                id="history_next",
                on_click=next_history,
                when="has_next",
            ),
        ),
        SwitchTo(
            Const("⬅️ Назад"), id="history_back", state=UserBalanceAdminSG.show_balance
        ),
        state=UserBalanceAdminSG.history,
        getter=getter_history,
    ),
)

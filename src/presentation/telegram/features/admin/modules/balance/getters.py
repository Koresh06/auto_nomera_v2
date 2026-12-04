from decimal import Decimal
from html import escape

from aiogram_dialog import DialogManager
from dishka import FromDishka
from dishka.integrations.aiogram_dialog import inject

from src.application.ports.balance.balance_ledger import BalanceLedger
from src.domain.enums.balance import BalanceTransactionKind
from src.domain.enums.payment import PaymentPurpose
from src.application.mediator import Mediator
from src.application.use_cases.user.get_by_tg_id import GetTgIdRequest
from src.application.dtos.user import UserDTO


@inject
async def getter_user_balance(
    dialog_manager: DialogManager,
    mediator: FromDishka[Mediator],
    **kwargs,
) -> dict:
    tg_id: int = dialog_manager.dialog_data["tg_id"]
    user: UserDTO = await mediator.handle(GetTgIdRequest(tg_id=tg_id))

    return {
        "user": user,
        "balance": f"{user.balance:.2f} руб.",
    }


async def getter_confirm(
    dialog_manager: DialogManager,
    **kwargs,
) -> dict:
    data = dialog_manager.dialog_data
    amount = Decimal(data["amount_raw"])
    before = Decimal(data["current_balance"])
    return {
        "tg_id": data["tg_id"],
        "current_balance": f"{before:.2f}",
        "new_balance": f"{before + amount:.2f}",
        "operation": "➖ Списать" if amount < 0 else "➕ Начислить",
        "abs_amount": f"{abs(amount):.2f}",
        "reason": escape(data["reason"]),
        "requests": [data["request_id"]],
    }


_HISTORY_LABELS = {
    BalanceTransactionKind.TOPUP: "Пополнение",
    BalanceTransactionKind.COMPENSATION: "Компенсация на баланс",
    BalanceTransactionKind.ADMIN_CREDIT: "Ручное начисление",
    BalanceTransactionKind.ADMIN_DEBIT: "Ручное списание",
    BalanceTransactionKind.SLOT_PURCHASE: "Покупка слота с баланса",
    BalanceTransactionKind.SERVICE_PURCHASE: "Покупка услуги с баланса",
    BalanceTransactionKind.PRE_PUBLICATION_PURCHASE: "Покупка подписки с баланса",
    PaymentPurpose.BALANCE_TOPUP: "Платёж за пополнение",
    PaymentPurpose.SLOT: "Прямая оплата слота",
    PaymentPurpose.PUBLICATION_SERVICE: "Прямая оплата услуги",
    PaymentPurpose.PRE_PUBLICATION: "Прямая оплата подписки",
}

_HISTORY_SIZE = 5


@inject
async def getter_history(
    dialog_manager: DialogManager,
    ledger: FromDishka[BalanceLedger],
    **kwargs,
) -> dict:
    data = dialog_manager.dialog_data
    page = data["history_page"]
    entries = await ledger.history(
        data["user_id"], offset=page * _HISTORY_SIZE, limit=_HISTORY_SIZE + 1
    )
    lines = []
    for entry in entries[:_HISTORY_SIZE]:
        label = _HISTORY_LABELS[entry.kind]
        line = f"{entry.created_at:%d.%m.%Y %H:%M} UTC · {label}"
        if entry.balance_after is not None:
            line += (
                f" №{entry.id}\n{entry.amount:+.2f} руб. · "
                f"{entry.balance_before:.2f} → {entry.balance_after:.2f}"
            )
            if entry.kind in (
                BalanceTransactionKind.ADMIN_CREDIT,
                BalanceTransactionKind.ADMIN_DEBIT,
            ):
                line += f"\nАдминистратор: {entry.admin_tg_id or 'нет данных'}"
        else:
            line += f"\nПлатёж №{entry.payment_id} · {entry.amount:.2f} руб."
        if entry.description:
            line += f"\n{escape(entry.description[:160])}"
        lines.append(line)
    return {
        "page": page + 1,
        "tg_id": data["tg_id"],
        "entries": "\n\n".join(lines) or "Операций на этой странице нет.",
        "has_prev": page > 0,
        "has_next": len(entries) > _HISTORY_SIZE,
    }

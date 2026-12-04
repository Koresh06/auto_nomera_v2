from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from src.domain.enums.balance import BalanceTransactionKind
from src.domain.enums.payment import PaymentPurpose


@dataclass(frozen=True)
class FinancialHistoryEntry:
    id: int
    created_at: datetime
    kind: BalanceTransactionKind | PaymentPurpose
    amount: Decimal
    balance_before: Decimal | None
    balance_after: Decimal | None
    description: str | None
    admin_tg_id: int | None
    payment_id: int | None

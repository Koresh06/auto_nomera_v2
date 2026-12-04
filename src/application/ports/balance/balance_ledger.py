from typing import Protocol
from uuid import UUID

from src.application.dtos.financial_history import FinancialHistoryEntry
from src.domain.entities.balance_transaction import BalanceTransaction


class BalanceLedger(Protocol):
    async def record(self, transaction: BalanceTransaction) -> int:
        """Добавить запись в текущую транзакцию. Коммитит вызывающий — вместе
        с изменением баланса, иначе журнал разойдётся с балансом."""
        ...

    async def get_by_request_id(
        self, request_id: UUID
    ) -> BalanceTransaction | None: ...

    async def history(
        self, user_id: int, *, offset: int, limit: int
    ) -> list[FinancialHistoryEntry]: ...

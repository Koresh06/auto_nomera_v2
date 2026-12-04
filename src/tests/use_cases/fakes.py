"""Общие фейки для тестов use case'ов."""

from uuid import UUID

from src.domain.entities.balance_transaction import BalanceTransaction


class RecordingLedger:
    def __init__(self) -> None:
        self.records: list[BalanceTransaction] = []

    async def record(self, transaction: BalanceTransaction) -> int:
        self.records.append(transaction)
        return len(self.records)

    async def get_by_request_id(self, request_id: UUID) -> BalanceTransaction | None:
        return next((tx for tx in self.records if tx.request_id == request_id), None)

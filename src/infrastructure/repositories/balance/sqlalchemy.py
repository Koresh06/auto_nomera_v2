from uuid import UUID

from sqlalchemy import String, cast, exists, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.dtos.financial_history import FinancialHistoryEntry
from src.domain.enums.balance import BalanceTransactionKind
from src.domain.enums.payment import PaymentPurpose, PaymentStatus
from src.infrastructure.database.models.payment import PaymentModel
from src.domain.entities.balance_transaction import BalanceTransaction
from src.infrastructure.database.models.balance_transaction import (
    BalanceTransactionModel,
)


class SQLAlchemyBalanceLedger:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, transaction: BalanceTransaction) -> int:
        model = BalanceTransactionModel.from_entity(transaction)
        self._session.add(model)
        await self._session.flush()
        return model.id

    async def get_by_request_id(self, request_id: UUID) -> BalanceTransaction | None:
        model = await self._session.scalar(
            select(BalanceTransactionModel).where(
                BalanceTransactionModel.request_id == request_id
            )
        )
        return model.to_entity() if model else None

    async def history(
        self, user_id: int, *, offset: int, limit: int
    ) -> list[FinancialHistoryEntry]:
        tx = BalanceTransactionModel
        payment = PaymentModel
        entries = union_all(
            select(
                tx.id,
                tx.created_at,
                cast(tx.kind, String).label("kind"),
                tx.amount,
                tx.balance_before,
                tx.balance_after,
                tx.description,
                tx.admin_tg_id,
                tx.payment_id,
                literal(True).label("ledger"),
            ).where(tx.user_id == user_id),
            select(
                payment.id,
                func.coalesce(payment.paid_at, payment.created_at),
                cast(payment.purpose, String),
                payment.amount,
                literal(None),
                literal(None),
                literal(None),
                literal(None),
                payment.id,
                literal(False),
            ).where(
                payment.user_id == user_id,
                payment.status == PaymentStatus.PAID,
                ~exists(select(tx.id).where(tx.payment_id == payment.id)),
            ),
        ).subquery()

        query = (
            select(entries)
            .order_by(
                entries.c.created_at.desc().nulls_last(),
                entries.c.ledger.desc(),
                entries.c.id.desc(),
            )
            .offset(offset)
            .limit(limit)
        )
        return [
            FinancialHistoryEntry(
                id=row.id,
                created_at=row.created_at,
                kind=BalanceTransactionKind[row.kind]
                if row.ledger
                else PaymentPurpose[row.kind],
                amount=row.amount,
                balance_before=row.balance_before,
                balance_after=row.balance_after,
                description=row.description,
                admin_tg_id=row.admin_tg_id,
                payment_id=row.payment_id,
            )
            for row in (await self._session.execute(query)).all()
        ]

from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Enum as SaEnum,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.domain.entities.balance_transaction import BalanceTransaction
from src.domain.enums.balance import BalanceTransactionKind

from .base import BaseModel, CreatedAtMixin


class BalanceTransactionModel(BaseModel, CreatedAtMixin):
    __tablename__ = "balance_transactions"
    __table_args__ = (
        Index("ix__balance_transactions__created_at", "created_at"),
        Index("ix__balance_transactions__user_id", "user_id"),
        Index("ix__balance_transactions__payment_id", "payment_id"),
        Index("ix__balance_transactions__user_id_id", "user_id", "id"),
        Index("ix__balance_transactions__admin_id", "admin_id"),
        CheckConstraint(
            "(admin_id IS NULL AND admin_tg_id IS NULL AND "
            "(kind NOT IN ('ADMIN_CREDIT', 'ADMIN_DEBIT') OR request_id IS NULL)) "
            "OR (admin_id IS NOT NULL AND admin_tg_id IS NOT NULL AND "
            "request_id IS NOT NULL AND description IS NOT NULL AND "
            "length(btrim(description)) > 0 AND balance_after >= 0 AND "
            "balance_after <> 'NaN'::numeric AND amount <> 'NaN'::numeric AND "
            "((kind = 'ADMIN_CREDIT' AND amount > 0) OR "
            "(kind = 'ADMIN_DEBIT' AND amount < 0)))",
            name="admin_audit",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
    )
    # журнал переживает удаление региона/публикации: деньги уже прошли
    region_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("regions.id", ondelete="SET NULL"),
        nullable=True,
    )
    payment_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("payments.id", ondelete="SET NULL"),
        nullable=True,
    )
    publication_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("publications.id", ondelete="SET NULL"),
        nullable=True,
    )
    kind: Mapped[BalanceTransactionKind] = mapped_column(SaEnum(BalanceTransactionKind))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    description: Mapped[str | None] = mapped_column(String(256), nullable=True)

    balance_before: Mapped[Decimal] = mapped_column(
        Numeric(13, 2), Computed("balance_after - amount"), nullable=False
    )
    admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    admin_tg_id: Mapped[int | None] = mapped_column(BigInteger)
    request_id: Mapped[UUID | None] = mapped_column(unique=True)

    def to_entity(self) -> BalanceTransaction:
        return BalanceTransaction(
            id=self.id,
            created_at=self.created_at,
            user_id=self.user_id,
            amount=self.amount,
            balance_after=self.balance_after,
            kind=self.kind,
            region_id=self.region_id,
            payment_id=self.payment_id,
            publication_id=self.publication_id,
            description=self.description,
            admin_id=self.admin_id,
            admin_tg_id=self.admin_tg_id,
            request_id=self.request_id,
        )

    @classmethod
    def from_entity(cls, tx: BalanceTransaction) -> "BalanceTransactionModel":
        return cls(
            created_at=datetime.now(timezone.utc),
            user_id=tx.user_id,
            region_id=tx.region_id,
            payment_id=tx.payment_id,
            publication_id=tx.publication_id,
            kind=tx.kind,
            amount=tx.amount,
            balance_after=tx.balance_after,
            description=tx.description,
            admin_id=tx.admin_id,
            admin_tg_id=tx.admin_tg_id,
            request_id=tx.request_id,
        )

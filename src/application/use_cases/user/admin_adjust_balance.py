import json
import logging
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from src.application.exceptions.user import UserNotFoundException
from src.application.ports.balance.balance_ledger import BalanceLedger
from src.application.ports.user.user_repo import UserRepository
from src.application.use_cases.base import UseCase, UseCaseRequest
from src.domain.entities.balance_transaction import BalanceTransaction
from src.domain.enums.balance import BalanceTransactionKind
from src.infrastructure.database.transaction_manager.base import TransactionManager

logger = logging.getLogger(__name__)


class BalanceChangedError(ValueError):
    pass


@dataclass(frozen=True, eq=False)
class AdminAdjustBalanceCommand(UseCaseRequest):
    user_id: int
    amount: Decimal
    admin_tg_id: int
    reason: str
    request_id: UUID
    expected_balance: Decimal


@dataclass(kw_only=True)
class AdminAdjustBalanceUseCase(UseCase[AdminAdjustBalanceCommand, BalanceTransaction]):
    user_repo: UserRepository
    ledger: BalanceLedger
    transaction_manager: TransactionManager
    admin_tg_ids: list[int]

    async def __call__(self, command: AdminAdjustBalanceCommand) -> BalanceTransaction:
        reason = command.reason.strip()
        amount = command.amount
        kind = BalanceTransactionKind.ADMIN_CREDIT
        if amount.is_finite() and amount < 0:
            kind = BalanceTransactionKind.ADMIN_DEBIT
        audit = {
            "request_id": str(command.request_id),
            "admin_tg_id": command.admin_tg_id,
            "user_id": command.user_id,
            "operation_kind": kind.value,
            "amount": str(amount),
        }
        logger.info("admin_balance_started %s", json.dumps(audit), extra=audit)
        try:
            if command.admin_tg_id not in self.admin_tg_ids:
                raise PermissionError("Administrator access required")
            if (
                not amount.is_finite()
                or not amount
                or amount.copy_abs() > Decimal("1000000")
                or amount != amount.quantize(Decimal("0.01"))
            ):
                raise ValueError("Invalid balance adjustment amount")
            if not 1 <= len(reason) <= 256 or "\x00" in reason:
                raise ValueError("Invalid balance adjustment reason")

            admin = await self.user_repo.get_by_tg_id(command.admin_tg_id)
            if admin is None:
                raise PermissionError("Administrator must have a user account")
            user = await self.user_repo.get_by_id_for_update(command.user_id)
            if user is None:
                raise UserNotFoundException(command.user_id)
            audit.update(
                admin_id=admin.id, tg_id=user.tg_id, balance_before=str(user.balance)
            )

            previous = await self.ledger.get_by_request_id(command.request_id)
            if previous is not None:
                if (
                    previous.admin_id != admin.id
                    or previous.user_id != user.id
                    or previous.amount != amount
                    or previous.description != reason
                    or previous.balance_before != command.expected_balance
                ):
                    raise ValueError("Balance adjustment request already used")
                await self.transaction_manager.rollback()
                return previous

            if user.balance != command.expected_balance:
                raise BalanceChangedError
            if kind == BalanceTransactionKind.ADMIN_CREDIT:
                user.top_up(amount)
            else:
                user.charge(-amount)

            entry = BalanceTransaction.of(
                user,
                amount=amount,
                kind=kind,
                description=reason,
                admin_id=admin.id,
                admin_tg_id=admin.tg_id,
                request_id=command.request_id,
            )
            audit.update(balance_after=str(entry.balance_after))
            await self.user_repo.save(user)
            entry.id = await self.ledger.record(entry)
            audit.update(transaction_id=entry.id)
            await self.transaction_manager.commit()
        except BaseException as exc:
            await self.transaction_manager.rollback()
            failure = {**audit, "error_type": type(exc).__name__}
            logger.warning(
                "admin_balance_failed %s", json.dumps(failure), extra=failure
            )
            raise

        logger.info("admin_balance_committed %s", json.dumps(audit), extra=audit)
        return entry

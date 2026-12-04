"""Журнал баланса на настоящих use case'ах и БД: запись появляется вместе с
изменением баланса и только если оно закоммичено."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.application.use_cases.payment.confirm import ConfirmPaymentRequest
from src.application.use_cases.publication_service.buy_pre_publication_service import (
    BuyPrePublicationServiceRequest,
)
from src.application.use_cases.publication_service.buy_publication_service import (
    BuyPublicationServiceRequest,
)
from src.application.use_cases.slots.confirm_paid_slot_from_balance import (
    ConfirmPaidSlotFromBalanceRequest,
)
from src.application.use_cases.user.admin_adjust_balance import (
    AdminAdjustBalanceCommand,
)
from src.domain.enums.ad import AdType
from src.domain.enums.balance import BalanceTransactionKind as Kind
from src.domain.enums.payment import PaymentPurpose, PaymentStatus
from src.domain.enums.publication import PublicationStatus
from src.domain.enums.publication_service import PublicationServiceType
from src.domain.exceptions.user import InsufficientBalance
from src.infrastructure.database.models import BalanceTransactionModel

from ..factories import (
    make_ad,
    make_payment,
    make_publication,
    make_region,
    make_user,
    slot,
)

from .conftest import ADMIN_TG_ID


async def _rows(session):
    session.expire_all()
    result = await session.execute(
        select(BalanceTransactionModel).order_by(BalanceTransactionModel.id)
    )
    return list(result.scalars())


def _adjust(user, amount, before):
    return AdminAdjustBalanceCommand(
        user_id=user.id,
        amount=Decimal(amount),
        expected_balance=Decimal(before),
        admin_tg_id=ADMIN_TG_ID,
        reason="Заявка на корректировку",
        request_id=uuid4(),
    )


async def _setup(session, balance="1000"):
    home = await make_region(session, title="Дом", channel_id=-1)
    other = await make_region(session, title="Чужой", channel_id=-2)
    user = await make_user(session, home.id, tg_id=555, balance=Decimal(balance))
    await make_user(session, home.id, tg_id=ADMIN_TG_ID)
    await session.commit()
    return home, other, user


async def test_admin_adjustments_are_journaled(world, session):
    home, _, user = await _setup(session)

    await world.mediator_call(_adjust(user, "200", "1000"))
    await world.mediator_call(_adjust(user, "-50", "1200"))

    rows = await _rows(session)
    assert [(r.kind, r.amount, r.balance_after) for r in rows] == [
        (Kind.ADMIN_CREDIT, Decimal("200"), Decimal("1200")),
        (Kind.ADMIN_DEBIT, Decimal("-50"), Decimal("1150")),
    ]
    assert {r.region_id for r in rows} == {home.id}


async def test_slot_purchase_is_journaled_in_the_slot_region(world, session):
    _, other, user = await _setup(session)
    key = slot(other.id, date.today() + timedelta(days=1))

    charged = await world.mediator_call(
        ConfirmPaidSlotFromBalanceRequest(
            user_id=user.id, slot=key, amount=Decimal("300")
        )
    )

    assert charged is True
    [row] = await _rows(session)
    assert (row.kind, row.amount) == (Kind.SLOT_PURCHASE, Decimal("-300"))
    assert row.region_id == other.id
    assert row.balance_after == Decimal("700")
    assert row.description.startswith("Слот ")


async def test_double_tap_on_slot_writes_one_record(world, session):
    _, other, user = await _setup(session)
    request = ConfirmPaidSlotFromBalanceRequest(
        user_id=user.id,
        slot=slot(other.id, date.today() + timedelta(days=1)),
        amount=Decimal("300"),
        request_id=uuid4(),
    )

    assert await world.mediator_call(request) is True
    assert await world.mediator_call(request) is False

    for key in await world.redis.keys("paid_slot_charge:*"):
        await world.redis.delete(key)
    assert await world.mediator_call(request) is False

    assert len(await _rows(session)) == 1


async def test_failed_charge_leaves_no_record(world, session):
    _, other, user = await _setup(session, balance="10")

    with pytest.raises(InsufficientBalance):
        await world.mediator_call(
            ConfirmPaidSlotFromBalanceRequest(
                user_id=user.id,
                slot=slot(other.id, date.today() + timedelta(days=1)),
                amount=Decimal("300"),
            )
        )

    assert await _rows(session) == []


async def test_service_purchase_is_journaled_in_the_publication_region(world, session):
    _, other, user = await _setup(session)
    ad = await make_ad(session, user, region_id=other.id)
    pub = await make_publication(session, ad, status=PublicationStatus.SCHEDULED)
    await session.commit()

    await world.mediator_call(
        BuyPublicationServiceRequest(
            publication_id=pub.id,
            service_type=PublicationServiceType.PIN,
            user_id=user.id,
        )
    )

    [row] = await _rows(session)
    assert row.kind == Kind.SERVICE_PURCHASE
    assert row.amount < 0
    assert (row.region_id, row.publication_id) == (other.id, pub.id)
    assert row.description


async def test_pre_publication_purchase_is_journaled(world, session):
    home, _, user = await _setup(session, balance="100000")

    await world.mediator_call(BuyPrePublicationServiceRequest(user_id=user.id, days=30))

    [row] = await _rows(session)
    assert row.kind == Kind.PRE_PUBLICATION_PURCHASE
    assert row.region_id == home.id
    assert row.balance_after == Decimal("100000") + row.amount


async def test_external_topup_is_journaled_once(world, session):
    _, _, user = await _setup(session)
    payment = await make_payment(
        session,
        user,
        external_id="topup",
        amount=Decimal("250"),
        status=PaymentStatus.PENDING,
    )
    await session.commit()

    request = ConfirmPaymentRequest(external_id="topup")
    await world.mediator_call(request)
    await world.mediator_call(request)  # повторный webhook

    [row] = await _rows(session)
    assert (row.kind, row.amount) == (Kind.TOPUP, Decimal("250"))
    assert row.payment_id == payment.id
    assert row.balance_after == Decimal("1250")


@pytest.mark.allow_bot_errors  # компенсация намеренно логируется как ERROR
async def test_compensation_is_journaled_with_the_payment(world, session):
    _, other, user = await _setup(session)
    ad = await make_ad(session, user, ad_type=AdType.STORE, region_id=other.id)
    pub = await make_publication(session, ad, status=PublicationStatus.PUBLISHED)
    payment = await make_payment(
        session,
        user,
        external_id="comp",
        amount=Decimal("150"),
        status=PaymentStatus.PENDING,
        purpose=PaymentPurpose.PUBLICATION_SERVICE,
        purpose_id=pub.id,
        meta={"service_type": PublicationServiceType.HIGHLIGHT.value},
    )
    await session.commit()

    await world.mediator_call(ConfirmPaymentRequest(external_id="comp"))

    [row] = await _rows(session)
    assert (row.kind, row.payment_id) == (Kind.COMPENSATION, payment.id)
    assert row.region_id == other.id


async def test_journal_replays_to_the_real_balance(world, session):
    """Главный инвариант: сумма журнала равна изменению баланса."""
    _, other, user = await _setup(session)
    start = Decimal("1000")
    await world.mediator_call(_adjust(user, "500", "1000"))
    await world.mediator_call(
        ConfirmPaidSlotFromBalanceRequest(
            user_id=user.id,
            slot=slot(other.id, date.today() + timedelta(days=1)),
            amount=Decimal("120"),
        )
    )
    await world.mediator_call(_adjust(user, "-30", "1380"))

    rows = await _rows(session)
    assert rows[-1].balance_after == start + sum(r.amount for r in rows)


async def test_admin_retries_return_the_same_receipt(world, session):
    _, _, user = await _setup(session)
    request = _adjust(user, "50.25", "1000")
    first = await world.mediator_call(request)
    second = await world.mediator_call(request)
    [row] = await _rows(session)
    assert first.id == second.id == row.id
    assert row.admin_tg_id == ADMIN_TG_ID
    assert row.admin_id is not None and row.admin_id != user.id
    assert row.request_id == request.request_id
    assert row.description == request.reason
    assert row.balance_before == Decimal("1000")
    assert row.balance_after == Decimal("1050.25")


@pytest.mark.parametrize("amount", ["200", "-550"])
async def test_concurrent_admin_previews_cannot_overwrite_each_other(
    world, session, amount
):
    import asyncio

    from src.application.use_cases.user.admin_adjust_balance import BalanceChangedError

    _, _, user = await _setup(session)
    commands = [_adjust(user, amount, "1000"), _adjust(user, amount, "1000")]
    results = await asyncio.gather(
        *(world.mediator_call(command) for command in commands), return_exceptions=True
    )
    assert sum(isinstance(result, BalanceChangedError) for result in results) == 1
    [first] = await _rows(session)
    assert first.balance_after == Decimal("1000") + Decimal(amount)
    if Decimal(amount) > 0:
        second = await world.mediator_call(
            _adjust(user, amount, str(first.balance_after))
        )
        assert second.balance_before == first.balance_after
        assert second.balance_after == Decimal("1400")


async def test_purchase_and_admin_adjustment_keep_a_contiguous_ledger(world, session):
    import asyncio

    from src.application.use_cases.user.admin_adjust_balance import BalanceChangedError

    _, _, user = await _setup(session, balance="3000")
    admin, purchase = await asyncio.gather(
        world.mediator_call(_adjust(user, "200", "3000")),
        world.mediator_call(BuyPrePublicationServiceRequest(user_id=user.id)),
        return_exceptions=True,
    )
    assert purchase is None
    if isinstance(admin, BalanceChangedError):
        await world.mediator_call(_adjust(user, "200", "1001"))
    first, second = await _rows(session)
    assert first.balance_before == Decimal("3000")
    assert first.balance_after == second.balance_before
    assert second.balance_after == Decimal("1201")


@pytest.mark.parametrize("failure_at", ["user", "ledger", "commit"])
async def test_admin_adjustment_rolls_back_every_write(
    world, session, monkeypatch, failure_at
):
    from src.infrastructure.database.transaction_manager.sqlalchemy import (
        SQLAlchemyTransactionManager,
    )
    from src.infrastructure.repositories.balance.sqlalchemy import (
        SQLAlchemyBalanceLedger,
    )
    from src.infrastructure.repositories.user.sqlalchemy import SQLAlchemyUserRepo

    _, _, user = await _setup(session)

    async def fail(*args):
        raise RuntimeError("test write failure")

    repo, method = {
        "user": (SQLAlchemyUserRepo, "save"),
        "ledger": (SQLAlchemyBalanceLedger, "record"),
        "commit": (SQLAlchemyTransactionManager, "commit"),
    }[failure_at]
    monkeypatch.setattr(repo, method, fail)
    with pytest.raises(RuntimeError, match="test write failure"):
        await world.mediator_call(_adjust(user, "200", "1000"))

    assert await _rows(session) == []
    assert (await SQLAlchemyUserRepo(session).get_by_id(user.id)).balance == Decimal(
        "1000"
    )


async def test_external_payment_for_missing_publication_is_compensated_once(
    world, session
):
    _, _, user = await _setup(session, balance="10")
    payment = await make_payment(
        session,
        user,
        external_id="deleted-publication",
        amount=Decimal("150.50"),
        status=PaymentStatus.PENDING,
        purpose=PaymentPurpose.PUBLICATION_SERVICE,
        purpose_id=999999,
        meta={"service_type": PublicationServiceType.HIGHLIGHT.value},
    )
    await session.commit()

    command = ConfirmPaymentRequest(external_id=payment.external_id)
    await world.mediator_call(command)
    await world.mediator_call(command)

    [row] = await _rows(session)
    assert row.payment_id == payment.id
    assert row.kind == Kind.COMPENSATION
    assert row.balance_before == Decimal("10")
    assert row.balance_after == Decimal("160.50")


async def test_second_direct_payment_for_already_scheduled_slot_is_compensated(
    world, session
):
    from datetime import datetime, timezone

    home, _, user = await _setup(session, balance="0")
    ad = await make_ad(session, user)
    publication = await make_publication(
        session,
        ad,
        status=PublicationStatus.AWAITING_PAYMENT,
        slot_key=slot(home.id, date.today() + timedelta(days=2)),
        publish_at_utc=datetime.now(timezone.utc) + timedelta(days=2),
    )
    for external_id in ("first-slot-payment", "second-slot-payment"):
        await make_payment(
            session,
            user,
            external_id=external_id,
            amount=Decimal("199"),
            status=PaymentStatus.PENDING,
            purpose=PaymentPurpose.SLOT,
            purpose_id=publication.id,
        )
    await session.commit()

    for external_id in ("first-slot-payment", "second-slot-payment"):
        await world.mediator_call(ConfirmPaymentRequest(external_id=external_id))

    [compensation] = await _rows(session)
    assert compensation.kind == Kind.COMPENSATION
    assert compensation.publication_id == publication.id
    assert compensation.balance_after == Decimal("199")
    assert (
        len(
            [task for task in world.tasks.scheduled if task[0] == "publish_publication"]
        )
        == 1
    )

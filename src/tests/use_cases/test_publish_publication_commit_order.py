"""Publication claims, send failures and broker redelivery."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.application.ports.telegram.telegram_publisher import PublicationDeliveryError
from src.application.use_cases.publication.publish_publication import (
    PublishPublicationRequest,
    PublishPublicationUseCase,
)
from src.domain.entities.ad import Ad
from src.domain.entities.publication import Publication
from src.domain.entities.publication_service import PublicationService
from src.domain.entities.region import Region
from src.domain.entities.user import User
from src.domain.enums.ad import AdStatus, AdType
from src.domain.enums.publication import PublicationStatus
from src.domain.enums.publication_service import PublicationServiceType
from src.domain.enums.role import UserRole
from src.domain.services.ad.ad_text_renderer import AdTextRenderer
from src.domain.services.publication.publish_time_resolver import PublishTimeResolver
from src.domain.value_objects.contacts import Contacts
from src.domain.value_objects.region_metadata import RegionMetadata
from src.domain.value_objects.region_settings import RegionSettings
from src.domain.value_objects.store_content import StoreContent
from src.domain.value_objects.timezone_name import TimezoneName


class FakePublicationRepo:
    def __init__(self, pub: Publication) -> None:
        self._store: dict[int, Publication] = {pub.id: pub}

    async def get_by_id(self, publication_id: int) -> Publication | None:
        return self._store.get(publication_id)

    async def get_by_id_for_update(self, publication_id: int) -> Publication | None:
        return await self.get_by_id(publication_id)

    async def save(self, publication: Publication) -> None:
        self._store[publication.id] = publication


class FakeAdRepo:
    def __init__(self, ad: Ad) -> None:
        self._ad = ad

    async def get_by_id(self, ad_id: int) -> Ad | None:
        return self._ad if self._ad.id == ad_id else None


class FakeRegionRepo:
    def __init__(self, region: Region) -> None:
        self._region = region

    async def get_by_id(self, region_id: int) -> Region | None:
        return self._region if self._region.id == region_id else None


class FakeUserRepo:
    def __init__(self, user: User) -> None:
        self._user = user

    async def get_by_id_for_update(self, user_id):

        return await self.get_by_id(user_id)

    async def get_by_id(self, user_id: int) -> User | None:
        return self._user if self._user.id == user_id else None


class FakeTelegramPublisher:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def publish_text(self, *, channel_id: int, text: str):
        from src.application.ports.telegram.telegram_publisher import PublishResult

        self._events.append("telegram_publish")
        return PublishResult(channel_id=channel_id, message_id=999)

    async def publish_photo(self, *, channel_id: int, image_file_id: str, caption: str):
        from src.application.ports.telegram.telegram_publisher import PublishResult

        self._events.append("telegram_publish")
        return PublishResult(channel_id=channel_id, message_id=999)


class FakeTransactionManager:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def commit(self) -> None:
        self._events.append("commit")

    async def rollback(self) -> None:
        pass

    async def close(self) -> None:
        pass


def build_use_case(
    events: list[str], pub_repo: FakePublicationRepo, ad: Ad, region: Region, user: User
):
    return PublishPublicationUseCase(
        publication_repo=pub_repo,
        ad_repo=FakeAdRepo(ad),
        region_repo=FakeRegionRepo(region),
        user_repo=FakeUserRepo(user),
        telegram=FakeTelegramPublisher(events),
        image_processor=None,  # not used for STORE / no HIGHLIGHT service
        renderer=AdTextRenderer(
            bot_url="https://t.me/bot", buyout_url="https://t.me/buyout"
        ),
        scheduler=None,  # not used: no PIN/AUTOPUBLISH/PRIORITY_PUBLISH services attached
        task_queue=None,
        settings=MagicMock(app=MagicMock(pre_publication_window_hours=2)),
        time_resolver=PublishTimeResolver(),
        transaction_manager=FakeTransactionManager(events),
    )


def make_store_ad() -> Ad:
    ad = Ad(id=1, user_id=1, region_id=1, ad_type=AdType.STORE, status=AdStatus.READY)
    ad.fill_store_content(
        StoreContent(
            shop_name="Shop",
            city="City",
            contacts=Contacts(username="shop"),
            items=(),
        )
    )
    return ad


def make_region() -> Region:
    return Region(
        id=1,
        title="Test",
        timezone=TimezoneName("Europe/Moscow"),
        channel_id=-100123,
        channel_username="testchannel",
        metadata=RegionMetadata(),
        settings=RegionSettings(),
    )


def make_user() -> User:
    return User(id=1, tg_id=1, role=UserRole.USER, phone=None, region_id=1, balance=0)


async def test_publishing_status_is_committed_before_telegram_call():
    """The commit marking PUBLISHING must happen BEFORE the Telegram API
    call, not after."""
    events: list[str] = []
    pub = Publication(id=1, ad_id=1, region_id=1, status=PublicationStatus.SCHEDULED)
    pub_repo = FakePublicationRepo(pub)
    use_case = build_use_case(
        events, pub_repo, make_store_ad(), make_region(), make_user()
    )

    await use_case(
        PublishPublicationRequest(publication_id=1, now_utc=datetime.now(timezone.utc))
    )

    assert "commit" in events
    assert "telegram_publish" in events
    first_commit_index = events.index("commit")
    telegram_index = events.index("telegram_publish")
    assert first_commit_index < telegram_index, (
        f"commit must happen before the Telegram call, got order: {events}"
    )


async def test_redelivery_while_already_publishing_skips_the_send():
    pub = Publication(id=1, ad_id=1, region_id=1, status=PublicationStatus.PUBLISHING)
    events: list[str] = []
    use_case = build_use_case(
        events, FakePublicationRepo(pub), make_store_ad(), make_region(), make_user()
    )

    await use_case(PublishPublicationRequest(publication_id=1))

    assert not events
    assert pub.status == PublicationStatus.PUBLISHING


async def test_unconfirmed_send_is_recorded_and_redelivery_does_not_resend():
    pub = Publication(id=1, ad_id=1, region_id=1, status=PublicationStatus.SCHEDULED)
    use_case = build_use_case(
        [], FakePublicationRepo(pub), make_store_ad(), make_region(), make_user()
    )
    send = AsyncMock(side_effect=PublicationDeliveryError("Request timeout error"))
    use_case.telegram.publish_text = send

    await use_case(PublishPublicationRequest(publication_id=1))
    await use_case(PublishPublicationRequest(publication_id=1))

    assert pub.status == PublicationStatus.FAILED
    assert pub.channel_message_id is None
    send.assert_awaited_once()


async def test_pin_failure_does_not_repeat_channel_send():
    pub = Publication(
        id=1,
        ad_id=1,
        region_id=1,
        status=PublicationStatus.SCHEDULED,
        services=[
            PublicationService(type=PublicationServiceType.PIN, params={"days": 1})
        ],
    )
    events: list[str] = []
    use_case = build_use_case(
        events, FakePublicationRepo(pub), make_store_ad(), make_region(), make_user()
    )
    use_case.telegram.pin_message = AsyncMock(side_effect=[RuntimeError("pin"), None])
    use_case.scheduler = MagicMock(schedule_unpin=AsyncMock())
    request = PublishPublicationRequest(publication_id=1)

    with pytest.raises(RuntimeError, match="pin"):
        await use_case(request)

    assert pub.status == PublicationStatus.PUBLISHED
    assert pub.channel_message_id == 999
    await use_case(request)

    assert events.count("telegram_publish") == 1
    assert not pub.has_active_service(PublicationServiceType.PIN)
    use_case.scheduler.schedule_unpin.assert_awaited_once()

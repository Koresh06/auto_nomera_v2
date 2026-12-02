import logging

import sentry_sdk
from sentry_sdk.types import Event, Hint

from src.core.config import settings


def _before_send(event: Event, hint: Hint) -> Event | None:
    record = hint.get("log_record")
    if (
        isinstance(record, logging.LogRecord)
        and record.name == "aiogram.dispatcher"
        and record.msg == "Failed to fetch updates - %s: %s"
        and isinstance(record.args, tuple)
        and record.args
        and record.args[0] in ("TelegramNetworkError", "TelegramServerError")
    ):
        # Aiogram already retries polling and logs the recovery locally.
        return None
    return event


def setup_sentry(*, integrations: list | None = None) -> None:
    if not settings.app.sentry_dsn:
        return
    sentry_sdk.init(
        before_send=_before_send,
        dsn=settings.app.sentry_dsn,
        traces_sample_rate=0.1,
        environment=getattr(settings.app, "env", None),
        integrations=integrations or [],
    )

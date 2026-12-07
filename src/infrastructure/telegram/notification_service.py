import asyncio
import logging
from aiogram import Bot
from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramAPIError,
)
from aiogram.types import InlineKeyboardMarkup

from src.infrastructure.telegram.retry import retry_telegram

from src.application.services.notification.notification_service import (
    NotificationService,
)

logger = logging.getLogger(__name__)


class AiogramNotificationService(NotificationService):
    def __init__(self, bot: Bot, admin_ids: list[int]) -> None:
        self.bot = bot
        self.admin_ids = admin_ids

    async def _send(
        self,
        *,
        chat_id: int,
        text: str,
        photo_id: str | None = None,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        if photo_id:
            await self.bot.send_photo(
                chat_id=chat_id,
                photo=photo_id,
                caption=text,
                reply_markup=reply_markup,
            )
        else:
            await self.bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )

    async def _notify(
        self,
        *,
        chat_id: int,
        text: str,
        photo_id: str | None = None,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        try:
            await retry_telegram(
                lambda: self._send(
                    chat_id=chat_id,
                    text=text,
                    photo_id=photo_id,
                    reply_markup=reply_markup,
                )
            )
        except TelegramForbiddenError:
            logger.info("[NotificationService] chat_id=%s blocked the bot", chat_id)
        except TelegramAPIError as exc:
            logger.warning(
                "[NotificationService] delivery failed chat_id=%s: %s", chat_id, exc
            )
        except Exception:
            logger.exception(
                "[NotificationService] unexpected error notifying chat_id=%s", chat_id
            )

    async def notify_admins(
        self,
        *,
        text: str,
        photo_id: str | None = None,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        for admin_id in self.admin_ids:
            await self._notify(
                chat_id=admin_id,
                text=text,
                photo_id=photo_id,
                reply_markup=reply_markup,
            )

    async def notify_users(
        self,
        *,
        user_ids: list[int],
        text: str,
        photo_id: str | None = None,
        reply_markup: InlineKeyboardMarkup | None = None,
        throttle_seconds: float = 0.05,
    ) -> None:
        for user_id in user_ids:
            await self._notify(
                chat_id=user_id, text=text, photo_id=photo_id, reply_markup=reply_markup
            )
            await asyncio.sleep(throttle_seconds)

    async def notify_user(
        self,
        *,
        tg_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        await self._notify(chat_id=tg_id, text=text, reply_markup=reply_markup)

    async def broadcast_copy(
        self,
        *,
        chat_ids: list[int],
        from_chat_id: int,
        message_id: int,
        throttle_seconds: float = 0.05,
    ) -> dict:
        success, blocked, failed = 0, 0, 0

        for chat_id in chat_ids:
            try:
                await retry_telegram(
                    lambda: self.bot.copy_message(
                        chat_id=chat_id,
                        from_chat_id=from_chat_id,
                        message_id=message_id,
                    )
                )
            except TelegramForbiddenError as exc:
                blocked += 1
                logger.info(
                    "[Broadcast] copy forbidden source=%s message_id=%s destination=%s: %s",
                    from_chat_id,
                    message_id,
                    chat_id,
                    exc,
                )
            except TelegramAPIError as exc:
                logger.warning(
                    "[Broadcast] copy failed source=%s message_id=%s destination=%s: %s",
                    from_chat_id,
                    message_id,
                    chat_id,
                    exc,
                )
                failed += 1
            except Exception:
                logger.exception("[Broadcast] unexpected error chat_id=%s", chat_id)
                failed += 1
            else:
                success += 1
            await asyncio.sleep(throttle_seconds)

        return {
            "success": success,
            "blocked": blocked,
            "failed": failed,
            "fail": blocked + failed,
        }

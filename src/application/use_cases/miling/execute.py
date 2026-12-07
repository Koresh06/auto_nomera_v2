import logging
from dataclasses import dataclass
import uuid

from src.application.ports.region.region_repo import RegionRepository
from src.application.ports.tasks.task_queue import TaskQueue
from src.application.ports.user.user_repo import UserRepository
from src.application.services.notification.notification_service import (
    NotificationService,
)
from src.application.use_cases.base import UseCase, UseCaseRequest
from src.domain.enums.miling import MailingType

logger = logging.getLogger(__name__)


BATCH_SIZE = 500


@dataclass(frozen=True, eq=False)
class ExecuteMailingRequest(UseCaseRequest):
    mail_type: MailingType
    from_chat_id: int
    message_id: int
    region_id: int | None = None


@dataclass(kw_only=True)
class ExecuteMailingUseCase(UseCase[ExecuteMailingRequest, None]):
    user_repo: UserRepository
    region_repo: RegionRepository
    notification_service: NotificationService
    task_queue: TaskQueue

    async def __call__(self, command: ExecuteMailingRequest) -> None:
        try:
            region_count: int | None = None
            regions_by_channel: dict[int, list[int]] = {}
            if command.mail_type == MailingType.TO_ALL:
                # как и для рассылки в регион — без заблокированных
                users = await self.user_repo.get_all_active()
                chat_ids = [u.tg_id for u in users]
            elif command.mail_type == MailingType.TO_REGION:
                if command.region_id is None:
                    raise ValueError("region_id required")
                users = await self.user_repo.get_by_region(command.region_id)
                chat_ids = [u.tg_id for u in users if not u.is_blocked]
            elif command.mail_type == MailingType.TO_ALL_REGIONS:
                regions = await self.region_repo.get_all()
                for region in regions:
                    if region.channel_id:
                        regions_by_channel.setdefault(region.channel_id, []).append(
                            region.id
                        )
                chat_ids = list(regions_by_channel)
                region_count = sum(len(ids) for ids in regions_by_channel.values())
            else:
                logger.warning(f"Unhandled: {command.mail_type}")
                return

            chat_ids = list(dict.fromkeys(chat_ids))

            if not chat_ids:
                logger.info("[ExecuteMailing] no recipients")
                return

            batches = [
                chat_ids[i : i + BATCH_SIZE]
                for i in range(0, len(chat_ids), BATCH_SIZE)
            ]
            total_batches = len(batches)
            mailing_id = uuid.uuid4().hex
            if command.mail_type == MailingType.TO_ALL_REGIONS:
                logger.info(
                    "[MailingChannels] mailing_id=%s regions=%s channels=%s regions_by_channel=%s",
                    mailing_id,
                    region_count,
                    len(chat_ids),
                    regions_by_channel,
                )

            for idx, batch in enumerate(batches, start=1):
                await self.task_queue.enqueue(
                    task_name="execute_mailing_batch",
                    args=(
                        batch,
                        command.from_chat_id,
                        command.message_id,
                        idx,
                        total_batches,
                        command.mail_type.label(),
                        mailing_id,
                        region_count,
                    ),
                )

            logger.info(
                f"[EnqueueMailingBatches] mailing_id={mailing_id} total_recipients={len(chat_ids)} "
                f"batches={total_batches}"
            )

        except Exception as e:
            logger.exception(f"Mailing failed: {e}")
            await self._notify_admin_error(command, e)

    async def _notify_admin_error(
        self,
        command: ExecuteMailingRequest,
        error: Exception,
    ) -> None:
        await self.notification_service.notify_admins(
            text=f"❌ Ошибка рассылки ({command.mail_type.label()}):\n<code>{error}</code>",
        )

import asyncio

from aiocqhttp import CQHttp

from astrbot.api import logger
from astrbot.api.message_components import Image
from astrbot.core.message.components import BaseMessageComponent
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)

from .config import PluginConfig


class BoxSender:
    """Send QQ profile cards and manage their scheduled recalls."""

    def __init__(self, config: PluginConfig):
        self.cfg = config
        self._recall_tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    async def send_image(self, event: AiocqhttpMessageEvent, image: bytes) -> None:
        """Send a card to the event's chat and schedule a recall when configured.

        Args:
            event: OneBot event identifying the destination chat.
            image: PNG card bytes to send.
        """
        if self._closed:
            return

        chain: list[BaseMessageComponent] = [Image.fromBytes(image)]
        recall_time = self.cfg.recall_time
        if not recall_time:
            await event.send(event.chain_result(chain))
            return

        client = event.bot
        # Send through OneBot to get the message ID required for recall.
        message = await event._parse_onebot_json(MessageChain(chain=chain))
        if group_id := event.get_group_id():
            result = await client.send_group_msg(
                group_id=int(group_id), message=message
            )
        elif user_id := event.get_sender_id():
            result = await client.send_private_msg(
                user_id=int(user_id), message=message
            )
        else:
            return

        if not self._closed and result and (message_id := result.get("message_id")):
            task = asyncio.create_task(
                self._recall_msg(client, int(message_id), recall_time)
            )
            self._recall_tasks.add(task)
            task.add_done_callback(self._recall_tasks.discard)

    async def close(self) -> None:
        """Cancel pending recalls when the plugin unloads."""
        self._closed = True
        tasks = tuple(self._recall_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _recall_msg(self, client: CQHttp, message_id: int, delay: int) -> None:
        """Recall a sent card after the configured delay.

        Args:
            client: OneBot client that sent the card.
            message_id: OneBot message ID to delete.
            delay: Number of seconds to wait before recalling the message.
        """
        await asyncio.sleep(delay)
        try:
            await client.delete_msg(message_id=message_id)
        except Exception as exc:
            logger.error(f"Failed to recall profile card: {exc}")

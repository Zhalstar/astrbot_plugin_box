from astrbot.api import logger
from astrbot.api.event import filter
from astrbot.api.star import Context, Star
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.message.components import At
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)
from astrbot.core.star.filter.platform_adapter_type import PlatformAdapterType

from .core.config import PluginConfig
from .core.sender import BoxSender
from .core.service import BoxService


class BoxPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.cfg = PluginConfig(config, context)
        self.box = BoxService(self.cfg)
        self.sender = BoxSender(self.cfg)

    async def terminate(self) -> None:
        await self.sender.close()

    @filter.command("盒", alias={"开盒", "box"})
    async def on_command(
        self,
        event: AiocqhttpMessageEvent,
        input_id: int | str | None = None,
    ):
        """盒 @群友/@qq, 查询 QQ 用户资料信息"""
        handled = False
        async for result in self.box.query_profiles(
            event.bot,
            target_ids=self._get_target_ids(event),
            requester_id=event.get_sender_id(),
            bot_id=event.get_self_id(),
            group_id=event.get_group_id() or "",
            is_admin=event.is_admin(),
            explicit_target=bool(input_id),
        ):
            handled = True
            if result.image is not None:
                await self.sender.send_image(event, result.image)

        if handled:
            event.stop_event()

    @filter.llm_tool()
    async def llm_box_user(
        self,
        event: AiocqhttpMessageEvent,
        user_id: str = "",
        send_image: bool = True,
        real_info: bool = True,
    ):
        """Query QQ user profile information.

        Args:
            user_id(string): Target QQ user ID. It must be numeric.
                Defaults to the current user when empty.
            send_image(bool): Whether to send the rendered image. Defaults to True.
            real_info(bool): Whether to use real information. Defaults to True.
        """
        try:
            result = await self.box.query_profile(
                event.bot,
                target_id=user_id,
                requester_id=event.get_sender_id(),
                bot_id=event.get_self_id(),
                group_id=event.get_group_id() or "",
                is_admin=event.is_admin(),
                include_library=real_info,
                render_image=send_image,
            )

            if result.is_fail():
                return f"Box query failed: {result.error}"

            if result.image is not None:
                await self.sender.send_image(event, result.image)
                return "Image sent."

            return result.to_plain()

        except Exception as e:
            logger.error(f"llm_box_user failed: {e}")
            return f"Box query failed: {e}"

    @filter.platform_adapter_type(PlatformAdapterType.AIOCQHTTP)
    async def handle_group_add(self, event: AiocqhttpMessageEvent):
        """自动开盒新群友/主动退群之人"""
        raw = getattr(event.message_obj, "raw_message", None)

        if not (
            isinstance(raw, dict)
            and raw.get("post_type") == "notice"
            and raw.get("user_id") != raw.get("self_id")
        ):
            return

        joined = raw.get("notice_type") == "group_increase"
        if not joined and not (
            raw.get("notice_type") == "group_decrease"
            and raw.get("sub_type") == "leave"
        ):
            return

        result = await self.box.query_group_change(
            event.bot,
            target_id=str(raw.get("user_id")),
            bot_id=event.get_self_id(),
            group_id=str(raw.get("group_id")),
            joined=joined,
        )
        if result is None:
            return
        if result.image is not None:
            await self.sender.send_image(event, result.image)

        event.stop_event()

    def _get_target_ids(self, event: AiocqhttpMessageEvent) -> set[str]:
        """Read target QQ IDs from mentions and numeric command arguments"""
        target_ids = {
            str(seg.qq) for seg in event.get_messages()[1:] if isinstance(seg, At)
        }
        for arg in event.message_str.split():
            if arg.startswith("@") and arg[1:].isdigit():
                target_ids.add(arg[1:])
            elif arg.isdigit():
                target_ids.add(arg)
        return target_ids

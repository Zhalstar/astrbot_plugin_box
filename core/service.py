import hashlib
import json
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from io import BytesIO

import aiohttp
from aiocqhttp import CQHttp
from PIL import Image

from astrbot.api import logger

from .config import PluginConfig
from .profile import BoxUserProfile
from .renderer import CardMaker


@dataclass(slots=True)
class BoxResult:
    """Container for a box query result."""

    target_id: str = ""
    group_id: str = ""

    ok: bool = True
    error: str = ""

    display: list[str] = field(default_factory=list)
    image: bytes | None = None

    @classmethod
    def fail(cls, msg: str, target_id: str = "", group_id: str = ""):
        return cls(ok=False, error=msg, target_id=target_id, group_id=group_id)

    def is_fail(self) -> bool:
        return not self.ok

    def to_plain(self) -> str:
        return "\n".join(self.display) if self.display else self.error


class BoxService:
    """Service for querying, transforming, and rendering box data."""

    def __init__(self, config: PluginConfig):
        self.cfg = config
        self.renderer = CardMaker(config)

    async def query_profiles(
        self,
        bot: CQHttp,
        *,
        target_ids: Iterable[str],
        requester_id: str,
        bot_id: str,
        group_id: str,
        is_admin: bool,
        explicit_target: bool,
    ) -> AsyncIterator[BoxResult]:
        """Query cards for allowed targets, defaulting to the requester.

        Args:
            bot: OneBot client used to query QQ profile APIs.
            target_ids: Candidate QQ user IDs from the request.
            requester_id: QQ ID of the requester.
            bot_id: QQ ID of the bot.
            group_id: Source QQ group ID, or an empty string for private chat.
            is_admin: Whether the requester is an AstrBot administrator.
            explicit_target: Whether the request supplied a target argument.

        Yields:
            A card result per selected target. A denied request yields no results.
        """
        if self.cfg.only_admin and not is_admin and explicit_target:
            return

        protected_ids = self.cfg.protect_ids or ()
        allowed_ids = [
            target_id
            for target_id in target_ids
            if target_id != bot_id and target_id not in protected_ids
        ]
        for target_id in allowed_ids or [requester_id]:
            yield await self._get_box_info(
                bot, target_id, group_id, include_library=is_admin, render_image=True
            )

    async def query_profile(
        self,
        bot: CQHttp,
        *,
        requester_id: str,
        bot_id: str,
        is_admin: bool,
        target_id: str = "",
        group_id: str = "",
        include_library: bool = False,
        render_image: bool = False,
    ) -> BoxResult:
        """Validate a single QQ profile request and prepare its result.

        Args:
            bot: OneBot client used to query QQ profile APIs.
            requester_id: QQ ID of the requester and default target.
            bot_id: QQ ID of the bot.
            is_admin: Whether the requester is an AstrBot administrator.
            target_id: Target QQ user ID, or an empty string for a self-query.
            group_id: Source QQ group ID, or an empty string without group context.
            include_library: Whether to append configured library data.
            render_image: Whether to include the rendered card image.

        Returns:
            The query result or an error describing why the request was rejected.
        """
        target_id = str(target_id).strip() or requester_id
        if not target_id.isdigit():
            return BoxResult.fail(
                "user_id must be a numeric QQ ID.", target_id, group_id
            )
        if target_id == bot_id:
            return BoxResult.fail("cannot query the bot itself.", target_id, group_id)
        if target_id != requester_id:
            if self.cfg.only_admin and not is_admin:
                return BoxResult.fail(
                    "only admins can query other users.", target_id, group_id
                )
            if target_id in self.cfg.protect_ids:
                return BoxResult.fail("this user is protected.", target_id, group_id)

        return await self._get_box_info(
            bot,
            target_id,
            group_id,
            include_library=include_library,
            render_image=render_image,
        )

    async def query_group_change(
        self,
        bot: CQHttp,
        *,
        target_id: str,
        bot_id: str,
        group_id: str,
        joined: bool,
    ) -> BoxResult | None:
        """Prepare an automatic card for a group join or voluntary departure.

        Args:
            bot: OneBot client used to query QQ profile APIs.
            target_id: QQ ID of the member who joined or left.
            bot_id: QQ ID of the bot.
            group_id: QQ group where the change occurred.
            joined: Whether the member joined the group.

        Returns:
            A card result when enabled for this member and group, otherwise None.
        """
        config = self.cfg.autobox
        enabled = config.enter if joined else config.exit
        if not enabled or (config.white_groups and group_id not in config.white_groups):
            return None
        if target_id == bot_id or target_id in self.cfg.protect_ids:
            return None

        return await self._get_box_info(
            bot, target_id, group_id, include_library=not joined, render_image=True
        )

    async def _get_box_info(
        self,
        bot: CQHttp,
        target_id: str,
        group_id: str,
        *,
        include_library: bool,
        render_image: bool,
    ) -> BoxResult:
        """Query profile data and build a box result.

        Args:
            bot: OneBot client used to query QQ profile APIs.
            target_id: Target QQ user ID.
            group_id: Source QQ group ID.
            include_library: Whether to append library data.
            render_image: Whether to include the rendered card image.

        Returns:
            Box query result.
        """
        display_fields = list(self.cfg.display_fields)
        try:
            stranger_info = await bot.get_stranger_info(
                user_id=int(target_id), no_cache=True
            )
        except Exception:
            stranger_info = {}

        member_info = {}
        if group_id not in ("", "0"):
            try:
                api_group_id = int(group_id)
                user_id = int(target_id)
                members = await bot.get_group_member_list(
                    group_id=api_group_id,
                    no_cache=True,  # type: ignore
                )
                # Some OneBot implementations return member details for non-members.
                if isinstance(members, list) and any(
                    isinstance(member, dict)
                    and str(member.get("user_id")) == str(user_id)
                    for member in members
                ):
                    details = await bot.get_group_member_info(
                        user_id=user_id, group_id=api_group_id, no_cache=True
                    )
                    if isinstance(details, dict):
                        member_info = details
            except Exception:
                pass

        library_info = {}
        if include_library and self.cfg.library_switch:
            try:
                from .library import fetch_library_info, library_display_fields

                library_info = await fetch_library_info(
                    url=self.cfg.mystery_url,
                    target_id=target_id,
                    cookies=self.cfg.mystery_cookies,
                )
                display_fields.extend(library_display_fields)
            except Exception:
                pass
        profile = BoxUserProfile.from_sources(
            dict(stranger_info),
            dict(member_info),
            library_info,
        )
        display = profile.to_display_lines(
            display_fields,
            desensitize=self.cfg.desensitize,
        )

        result = BoxResult(
            target_id=target_id,
            group_id=group_id,
            display=display,
        )
        if render_image:
            result.image = await self._render_box_image(result)
        return result

    async def _render_box_image(self, result: BoxResult) -> bytes:
        """Render or load a cached card image.

        Args:
            result: Profile result containing the target ID and display lines.

        Returns:
            PNG image bytes.
        """
        avatar = await self._get_avatar(result.target_id)
        if not avatar:
            with BytesIO() as buffer:
                Image.new("RGB", (640, 640), (255, 255, 255)).save(buffer, format="PNG")
                avatar = buffer.getvalue()

        digest = self._render_digest(result.display, avatar)
        cache_name = f"{result.target_id}_{digest}.png"
        cache_path = self.cfg.temp_dir / cache_name

        if cache_path.exists():
            image = cache_path.read_bytes()
        else:
            image = self.renderer.create(avatar, result.display)
            cache_path.write_bytes(image)

        return image

    async def _get_avatar(self, user_id: str) -> bytes | None:
        avatar_url = f"https://q4.qlogo.cn/headimg_dl?dst_uin={user_id}&spec=640"
        try:
            async with aiohttp.ClientSession() as session:
                response = await session.get(avatar_url)
                response.raise_for_status()
                return await response.read()
        except Exception as e:
            logger.error(f"Download avatar failed: {e}")
            return None

    def _render_digest(self, display: list[str], avatar: bytes) -> str:
        payload = {
            "display": display,
            "avatar": hashlib.md5(avatar).hexdigest(),
        }
        return hashlib.md5(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

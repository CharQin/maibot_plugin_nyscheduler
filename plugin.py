"""每日定时推送：MaiBot 插件入口。"""

from __future__ import annotations

import asyncio
import base64
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from maibot_sdk import Command, MaiBotPlugin

from .content import ContentClient, ContentError, ContentSource
from .schedule import duration_text, next_push_at
from .settings import Settings
from .targets import Deliverer

ITEM_ORDER = ("news", "moyu", "gold", "ai", "history")
ITEM_NAMES = {
    "news": "新闻",
    "moyu": "摸鱼日历",
    "gold": "今日金价",
    "ai": "AI 资讯",
    "history": "历史今日",
}
MANAGER_TO_ITEM = {
    "新闻管理": "news",
    "摸鱼管理": "moyu",
    "金价管理": "gold",
    "AI资讯管理": "ai",
    "历史今日管理": "history",
}
PUBLIC_TO_ITEM = {
    "新闻": "news",
    "60s": "news",
    "60秒": "news",
    "早报": "news",
    "摸鱼": "moyu",
    "摸鱼日历": "moyu",
    "金价": "gold",
    "黄金": "gold",
    "AI资讯": "ai",
    "AI新闻": "ai",
    "历史今日": "history",
}
PUBLIC_LOOKUP = {name.casefold(): item for name, item in PUBLIC_TO_ITEM.items()}
MANAGER_LOOKUP = {name.casefold(): item for name, item in MANAGER_TO_ITEM.items()}
COMMAND_DEDUPE_SECONDS = 5.0
COMMAND_DEDUPE_MAX_ENTRIES = 512

_NAMES = sorted(
    {"定时推送帮助", *MANAGER_TO_ITEM, *PUBLIC_TO_ITEM},
    key=lambda name: (-len(name), name),
)
COMMAND_PATTERN = (
    r"^/?(?P<verb>"
    + "|".join(re.escape(name) for name in _NAMES)
    + r")(?:\s+(?P<args>[\s\S]*))?$"
)
COMMAND_RE = re.compile(COMMAND_PATTERN, re.IGNORECASE)
OPERATIONS = {
    "status": "status",
    "状态": "status",
    "push": "push",
    "推送": "push",
    "update": "update",
    "更新": "update",
    "update_news": "update",
    "今日": "today",
}
HELP = (
    "每日定时推送｜可用 / 前缀\n"
    "查询：/新闻、/60s、/60秒、/早报、/摸鱼、/摸鱼日历、/金价、/黄金、/AI资讯、/AI新闻、/历史今日\n"
    "管理：/新闻管理 status|push|update_news\n"
    "　　　/摸鱼管理 status|push|update\n"
    "　　　/金价管理 status|push|update\n"
    "　　　/AI资讯管理 status|push|update\n"
    "　　　/历史今日管理 status|push|update\n"
    "也可以把 status、push、update 换成 状态、推送、更新；今日 表示在当前会话查看。\n"
    "管理命令仅限插件配置中的管理员账号。"
)


@dataclass
class DeliveryReport:
    sent: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.sent > 0 and self.failed == 0


def _mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if hasattr(value, "model_dump"):
        result = value.model_dump()
        return result if isinstance(result, Mapping) else {}
    return {}


def command_parts(message: Any, matched: Mapping[str, Any]) -> tuple[str, str]:
    """优先读取当前消息自己的文本段，避免依赖可能包含昵称的匹配文本。"""
    data = _mapping(message)
    raw_segments = data.get("raw_message") or []
    pieces: list[str] = []
    if isinstance(raw_segments, list):
        for segment in raw_segments:
            segment_data = _mapping(segment)
            if str(segment_data.get("type") or "") != "text":
                continue
            content = segment_data.get("data")
            if isinstance(content, Mapping):
                content = content.get("text") or content.get("content")
            text = str(content or "")
            if text:
                pieces.append(text)
    raw_text = "".join(pieces).strip()
    raw_match = COMMAND_RE.fullmatch(raw_text)
    verb = str(matched.get("verb") or "").strip()
    if raw_match and (
        not verb or raw_match.group("verb").casefold() == verb.casefold()
    ):
        return raw_match.group("verb"), (raw_match.group("args") or "").strip()
    return verb, str(matched.get("args") or "").strip()


def sender_name(message: Any, user_id: str) -> str:
    data = _mapping(message)
    info = _mapping(data.get("message_info") or data.get("message_base_info"))
    user = _mapping(info.get("user_info"))
    return str(
        user.get("user_name")
        or user.get("nickname")
        or user.get("card")
        or user_id
        or "管理员"
    )


class NYSchedulerPlugin(MaiBotPlugin):
    config_model = Settings

    def __init__(self) -> None:
        super().__init__()
        self.client: ContentClient | None = None
        self.deliverer: Deliverer | None = None
        self.tasks: dict[str, asyncio.Task] = {}
        self._delivery_lock = asyncio.Lock()
        self._recent_commands: dict[tuple[str, ...], float] = {}

    async def on_load(self) -> None:
        self.client = ContentClient(self.ctx.logger)
        self.deliverer = Deliverer(self.ctx)
        await self._start_scheduler()

    async def on_unload(self) -> None:
        await self._stop_scheduler()
        self.client = None
        self.deliverer = None

    async def on_config_update(self, scope, config_data, version) -> None:
        if scope != "self":
            return
        self.set_plugin_config(config_data)
        await self._stop_scheduler()
        self.client = ContentClient(self.ctx.logger)
        self.deliverer = Deliverer(self.ctx)
        await self._start_scheduler()

    async def _start_scheduler(self) -> None:
        if not self.config.plugin.enabled:
            self.ctx.logger.info("每日定时推送已关闭")
            return
        if not self.config.delivery.groups:
            self.ctx.logger.warning("尚未配置推送群组，定时任务到时不会发送到任何群")
        if not self.config.delivery.api_key and "api.nycnm.cn" in str(
            self.config.news.api
        ):
            self.ctx.logger.warning(
                "默认新闻接口需要 apikey，请在插件配置中填写全局接口密钥"
            )
        for key in ITEM_ORDER:
            if self._section(key).enabled:
                task = asyncio.create_task(
                    self._item_loop(key), name=f"nyscheduler-{key}"
                )
                self.tasks[key] = task
        if self.tasks:
            self.ctx.logger.info("已启动 %d 个定时推送任务", len(self.tasks))

    async def _stop_scheduler(self) -> None:
        tasks = list(self.tasks.values())
        self.tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _section(self, key: str):
        return getattr(self.config, key)

    def _time_spec(self, key: str) -> str:
        section = self._section(key)
        return str(section.push_time or self.config.schedule.push_time)

    def _source(self, key: str) -> ContentSource:
        section = self._section(key)
        return ContentSource(
            key=key,
            label=ITEM_NAMES[key],
            api=str(section.api),
            output_format=str(section.format),
            timeout=int(self.config.delivery.timeout),
            api_key=str(self.config.delivery.api_key),
            timezone=str(self.config.schedule.timezone),
        )

    def _next_actual_push(self, key: str, *, after: datetime | None = None) -> datetime:
        zone = ZoneInfo(self.config.schedule.timezone)
        cursor = after or datetime.now(zone)
        if cursor.tzinfo is None:
            cursor = cursor.replace(tzinfo=zone)
        for _ in range(10):
            target = next_push_at(
                self._time_spec(key), self.config.schedule.timezone, after=cursor
            )
            if key == "ai" and target.weekday() in (6, 0):
                self.ctx.logger.info(
                    "AI 资讯计划落在星期日或星期一，已跳过 %s",
                    target.strftime("%Y-%m-%d %H:%M"),
                )
                cursor = target + timedelta(seconds=1)
                continue
            return target
        return target

    async def _item_loop(self, key: str) -> None:
        while True:
            try:
                zone = ZoneInfo(self.config.schedule.timezone)
                now = datetime.now(zone)
                target = self._next_actual_push(key, after=now)
                delay = max(0.0, target.timestamp() - now.timestamp())
                self.ctx.logger.info(
                    "[%s] 下次推送：%s（%s后）",
                    ITEM_NAMES[key],
                    target.strftime("%Y-%m-%d %H:%M"),
                    duration_text(delay),
                )
                await asyncio.sleep(delay)
                if not self._section(key).enabled:
                    continue
                report = await self._push_item_to_targets(key)
                if report.sent or report.failed:
                    self.ctx.logger.info(
                        "[%s] 定时推送完成：成功 %d，失败 %d",
                        ITEM_NAMES[key],
                        report.sent,
                        report.failed,
                    )
                for error in report.errors[:3]:
                    self.ctx.logger.warning("[%s] %s", ITEM_NAMES[key], error)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.ctx.logger.exception(
                    "[%s] 定时任务异常：%s", ITEM_NAMES[key], type(exc).__name__
                )
                await asyncio.sleep(300)

    async def _push_item_to_targets(self, key: str) -> DeliveryReport:
        async with self._delivery_lock:
            return await self._push_item_to_targets_locked(key)

    async def _push_item_to_targets_locked(self, key: str) -> DeliveryReport:
        if not self.deliverer:
            return DeliveryReport(failed=1, errors=["插件尚未初始化完成"])
        groups = list(self.config.delivery.groups)
        if not groups:
            return DeliveryReport(failed=1, errors=["未配置推送群组，已跳过本次推送"])
        report = DeliveryReport()
        try:
            payload = await self._fetch_payload(key)
        except Exception as exc:  # noqa: BLE001
            return DeliveryReport(failed=1, errors=[f"获取内容失败：{exc}"])
        for index, group in enumerate(groups):
            try:
                if "image" in payload:
                    await self.deliverer.send(group, image=payload["image"])
                else:
                    await self.deliverer.send(group, text=payload["text"])
                report.sent += 1
            except Exception as exc:  # noqa: BLE001
                report.failed += 1
                report.errors.append(
                    f"推送到 {group} 失败：{type(exc).__name__}: {exc}"
                )
            if index < len(groups) - 1:
                await asyncio.sleep(2)
        return report

    async def _fetch_payload(self, key: str) -> dict[str, Any]:
        if not self.client:
            raise ContentError("插件尚未初始化完成")
        source = self._source(key)
        if source.output_format == "image":
            return {"image": await self.client.fetch_image(source)}
        return {"text": await self.client.fetch_text(source)}

    async def _send_to_stream(self, key: str, stream_id: str) -> None:
        if not stream_id:
            raise ValueError("当前会话没有可用的聊天流")
        if not self.client:
            raise ContentError("插件尚未初始化完成")
        payload = await self._fetch_payload(key)
        if "image" in payload:
            encoded = base64.b64encode(payload["image"]).decode("ascii")
            ok = await self.ctx.send.image(encoded, stream_id)
            if not ok:
                raise RuntimeError("图片发送失败")
        else:
            ok = await self.ctx.send.text(str(payload["text"])[:3500], stream_id)
            if not ok:
                raise RuntimeError("文本发送失败")

    async def _fetch_preview(self, key: str) -> str:
        if not self.client:
            raise ContentError("插件尚未初始化完成")
        return await self.client.fetch_text(self._source(key))

    def _is_admin(self, platform: str, user_id: str) -> bool:
        normalized_platform = str(platform or "").strip().casefold()
        uid = str(user_id or "").strip()
        if not normalized_platform or not uid:
            return False
        for item in self.config.plugin.admins:
            candidate = str(item or "").strip()
            if not candidate:
                continue
            if ":" in candidate:
                admin_platform, admin_uid = candidate.split(":", 1)
                admin_platform = admin_platform.strip().casefold()
                admin_uid = admin_uid.strip()
            else:
                admin_platform = "qq"
                admin_uid = candidate
            if not admin_platform or not admin_uid:
                continue
            if admin_platform == normalized_platform and admin_uid == uid:
                return True
        return False

    def _item_status(self, key: str) -> str:
        section = self._section(key)
        enabled = "已启用" if section.enabled else "已停用"
        spec = self._time_spec(key)
        target = self._next_actual_push(key)
        remaining = (
            target - datetime.now(ZoneInfo(self.config.schedule.timezone))
        ).total_seconds()
        lines = [
            f"{ITEM_NAMES[key]}：{enabled}",
            f"推送时间：{spec}",
            f"返回格式：{'图片' if section.format == 'image' else '文本'}",
            f"下次推送：{target.strftime('%Y-%m-%d %H:%M')}（还有 {duration_text(remaining)}）",
        ]
        if key == "ai":
            lines.append("自动推送规则：跳过星期日和星期一")
        return "\n".join(lines)

    def _status_text(self, key: str | None = None) -> str:
        if key:
            items = [key]
        else:
            items = list(ITEM_ORDER)
        lines = [
            "每日定时推送 · 运行状态",
            f"插件：{'运行中' if self.config.plugin.enabled else '已关闭'}",
            f"任务时区：{self.config.schedule.timezone}",
            f"推送群组：{len(self.config.delivery.groups)} 个",
        ]
        if not self.config.delivery.groups:
            lines.append("提示：尚未配置推送群组，定时任务不会发送到任何群。")
        for index, item in enumerate(items):
            if index or len(lines) > 1:
                lines.append("")
            lines.extend(self._item_status(item).splitlines())
        return "\n".join(lines)

    @staticmethod
    def _command_dedupe_key(
        *,
        stream_id: str,
        user_id: str,
        platform: str,
        verb: str,
        args: str,
        message: Any,
    ) -> tuple[str, ...]:
        """构造同一条命令消息的短窗口幂等键。"""
        data = _mapping(message)
        message_id = str(data.get("message_id") or "").strip()
        account_id = str(data.get("account_id") or "").strip()
        session_id = str(data.get("session_id") or stream_id or "").strip()
        common = (
            str(platform or "").strip(),
            session_id,
            str(user_id or "").strip(),
            account_id,
        )
        if message_id:
            return ("message", message_id, *common)
        return ("fallback", verb.casefold(), args.casefold(), *common)

    def _claim_command(self, key: tuple[str, ...]) -> bool:
        """首次处理命令时登记；宿主短时间重复投递同一消息时返回 False。"""
        now = time.monotonic()
        previous = self._recent_commands.get(key)
        if previous is not None and now - previous < COMMAND_DEDUPE_SECONDS:
            return False

        if len(self._recent_commands) >= COMMAND_DEDUPE_MAX_ENTRIES:
            cutoff = now - COMMAND_DEDUPE_SECONDS
            self._recent_commands = {
                item_key: claimed_at
                for item_key, claimed_at in self._recent_commands.items()
                if claimed_at >= cutoff
            }
        self._recent_commands[key] = now
        return True

    async def _handle_management(
        self, key: str, verb: str, operation: str, stream_id: str
    ) -> str:
        if operation == "status":
            return self._status_text(None if verb == "新闻管理" else key)
        if operation == "push":
            report = await self._push_item_to_targets(key)
            text = (
                f"已手动推送{ITEM_NAMES[key]}：成功 {report.sent}，失败 {report.failed}"
            )
            if report.errors:
                text += "\n" + "\n".join(report.errors[:5])
            return text
        if operation == "today":
            await self._send_to_stream(key, stream_id)
            return f"已发送{ITEM_NAMES[key]}"
        if operation == "update":
            content = await self._fetch_preview(key)
            return f"已拉取最新{ITEM_NAMES[key]}\n{content[:50]}..."
        return HELP

    @Command(
        "nyscheduler",
        description="查询或管理每日 60 秒新闻、摸鱼日历、金价、AI 资讯和历史今日。",
        pattern=COMMAND_PATTERN,
        intercept_message_level=1,
        timeout_ms=180000,
    )
    async def command(
        self,
        stream_id: str = "",
        user_id: str = "",
        platform: str = "",
        matched_groups: Mapping[str, Any] | None = None,
        message: Any = None,
        **kwargs,
    ):
        if not self.config.plugin.enabled:
            return False, "", False
        verb, args = command_parts(message, matched_groups or {})
        if not verb:
            return False, "", False
        dedupe_key = self._command_dedupe_key(
            stream_id=stream_id,
            user_id=user_id,
            platform=platform,
            verb=verb,
            args=args,
            message=message,
        )
        if not self._claim_command(dedupe_key):
            self.ctx.logger.debug("忽略短时间内的重复命令：%s", dedupe_key)
            return True, None, True
        answer = ""
        try:
            if verb == "定时推送帮助":
                answer = HELP
            elif verb.casefold() in PUBLIC_LOOKUP:
                await self._send_to_stream(PUBLIC_LOOKUP[verb.casefold()], stream_id)
                return True, None, True
            elif verb.casefold() in MANAGER_LOOKUP:
                key = MANAGER_LOOKUP[verb.casefold()]
                if not self._is_admin(platform, user_id):
                    answer = "仅限插件配置中的管理员使用，请在「基本设置 → 管理员账号」中填写你的账号。"
                else:
                    operation = OPERATIONS.get(args.strip().lower(), "")
                    if not operation:
                        answer = HELP
                    else:
                        answer = await self._handle_management(
                            key,
                            verb,
                            operation,
                            stream_id,
                        )
                        if operation == "today":
                            return True, None, True
                        name = sender_name(message, user_id)
                        if operation in {"push", "update"}:
                            answer = f"{name}：{answer}"
            else:
                return False, "", False
        except (ContentError, ValueError, RuntimeError) as exc:
            answer = f"操作失败：{exc}"
        except Exception as exc:
            self.ctx.logger.exception(
                "每日定时推送命令执行失败：%s", type(exc).__name__
            )
            answer = "操作失败，请查看麦麦日志。"
        if answer:
            await self.ctx.send.text(answer[:3500], stream_id)
        return True, None, True


def create_plugin() -> NYSchedulerPlugin:
    return NYSchedulerPlugin()

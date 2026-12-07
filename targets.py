"""MaiBot 聊天流解析与群消息发送。"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DeliveryTarget:
    raw: str
    platform: str = ""
    group_id: str = ""
    account_id: str = ""
    stream_id: str = ""


def parse_target(value: str) -> DeliveryTarget:
    """解析推送目标。

    支持:
    - 123456789            等价于 qq:123456789
    - qq:123456789
    - qq:123456789:机器人QQ号
    - stream:MaiBot聊天流ID
    """
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("推送目标为空")
    if raw.lower().startswith("stream:"):
        stream_id = raw.split(":", 1)[1].strip()
        if not stream_id:
            raise ValueError("聊天流 ID 不能为空")
        return DeliveryTarget(raw=raw, stream_id=stream_id)
    if raw.isdigit():
        return DeliveryTarget(raw=raw, platform="qq", group_id=raw)
    parts = raw.split(":")
    if len(parts) not in (2, 3):
        raise ValueError("推送目标格式不正确，请填写 qq:群号")
    platform, group_id = parts[0].strip(), parts[1].strip()
    account_id = parts[2].strip() if len(parts) == 3 else ""
    if not platform or not group_id:
        raise ValueError("平台或群号不能为空")
    return DeliveryTarget(
        raw=raw,
        platform=platform,
        group_id=group_id,
        account_id=account_id,
    )


def target_label(target: DeliveryTarget) -> str:
    if target.stream_id:
        return f"聊天流 {target.stream_id}"
    account = f"（账号 {target.account_id}）" if target.account_id else ""
    return f"{target.platform} 群 {target.group_id}{account}"


def _stream_from_result(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("stream_id", "streamId", "id", "session_id"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        for key in ("stream", "session", "result", "data"):
            candidate = _stream_from_result(value.get(key))
            if candidate:
                return candidate
    return ""


class Deliverer:
    """把文本或图片发送到配置的群组。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.logger = ctx.logger
        self._streams: dict[DeliveryTarget, str] = {}

    async def send(
        self, target_text: str, *, text: str = "", image: bytes = b""
    ) -> None:
        target = parse_target(target_text)
        stream_id = await self._resolve_stream(target)
        if stream_id:
            ok = False
            if image:
                encoded = base64.b64encode(image).decode("ascii")
                ok = bool(await self.ctx.send.image(encoded, stream_id))
            else:
                ok = bool(await self.ctx.send.text(text[:3500], stream_id))
            if ok:
                return
            self.logger.warning("聊天流 %s 发送失败，尝试适配器直发", stream_id)
            self._streams.pop(target, None)
        await self._send_via_adapter(target, text=text, image=image)

    async def _resolve_stream(self, target: DeliveryTarget) -> str:
        if target.stream_id:
            return target.stream_id
        if not target.platform or not target.group_id:
            return ""
        if cached := self._streams.get(target):
            return cached
        errors: list[str] = []
        try:
            result = await self.ctx.chat.open_session(
                platform=target.platform,
                chat_type="group",
                group_id=target.group_id,
                account_id=target.account_id,
            )
            stream_id = _stream_from_result(result)
            if stream_id:
                self._streams[target] = stream_id
                return stream_id
            errors.append("open_session 未返回聊天流")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"open_session: {type(exc).__name__}: {exc}")
        try:
            result = await self.ctx.chat.get_stream_by_group_id(
                target.group_id,
                platform=target.platform,
            )
            stream_id = _stream_from_result(result)
            if stream_id:
                self._streams[target] = stream_id
                return stream_id
            errors.append("get_stream_by_group_id 未返回聊天流")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"get_stream_by_group_id: {type(exc).__name__}: {exc}")
        self.logger.warning(
            "无法解析 %s 的聊天流：%s", target_label(target), "；".join(errors)
        )
        return ""

    async def _send_via_adapter(
        self, target: DeliveryTarget, *, text: str, image: bytes
    ) -> None:
        if not target.group_id or not target.group_id.isdigit():
            raise RuntimeError(
                f"无法向 {target_label(target)} 发送消息：未找到可用聊天流"
            )
        segment: dict[str, Any]
        if image:
            segment = {
                "type": "image",
                "data": {"file": "base64://" + base64.b64encode(image).decode("ascii")},
            }
        else:
            segment = {"type": "text", "data": {"text": text[:3500]}}
        await self.ctx.api.call(
            "group.send_group_msg",
            group_id=int(target.group_id),
            message=[segment],
        )

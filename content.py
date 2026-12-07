"""五类内容的接口请求、JSON 解析与图片下载。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import aiohttp

MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_TEXT_BYTES = 4 * 1024 * 1024
_RETRIES = 3
_IMAGE_KEYS = {
    "image",
    "cover",
    "img",
    "pic",
    "picture",
    "image_url",
    "cover_url",
    "src",
    "thumbnail",
}
_META_KEYS = {
    "code",
    "status",
    "success",
    "msg",
    "message",
    "date",
    "time",
    "timestamp",
    "image",
    "cover",
    "img",
    "url",
}
_PREFERRED_TEXT_KEYS = (
    "content",
    "text",
    "news",
    "data",
    "result",
    "items",
    "list",
    "detail",
    "description",
    "message",
    "msg",
)


@dataclass(frozen=True)
class ContentSource:
    """一次接口请求所需的全部参数。"""

    key: str
    label: str
    api: str
    output_format: str
    timeout: int
    api_key: str = ""
    timezone: str = "Asia/Shanghai"

    @property
    def date_required(self) -> bool:
        return self.key == "news"


class ContentError(RuntimeError):
    """接口请求或解析失败。"""


def append_query(url: str, **params: Any) -> str:
    """保留原有查询参数，并覆盖同名参数。"""
    parts = urlsplit(url)
    merged = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in params.items():
        if value is not None and str(value) != "":
            merged[str(key)] = str(value)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(merged), parts.fragment)
    )


def _extract_json(body: bytes, content_type: str) -> Any | None:
    text = body.decode("utf-8-sig", errors="replace").strip()
    looks_json = "json" in content_type.lower() or text.startswith(("{", "["))
    if not looks_json:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _today(source: ContentSource) -> str:
    """按插件任务时区生成新闻日期。"""
    return datetime.now(ZoneInfo(source.timezone)).strftime("%Y-%m-%d")


def _json_error(value: Any) -> str:
    """识别 HTTP 200 但业务状态为错误的 JSON。"""
    if not isinstance(value, dict):
        return ""
    code = value.get("code", value.get("status"))
    status = str(value.get("status") or "").strip().lower()
    failed = value.get("success") is False or status in {
        "error",
        "failed",
        "fail",
        "failure",
    }
    try:
        code_number = int(code)
    except (TypeError, ValueError):
        code_number = 0
    if code_number >= 400:
        failed = True
    if not failed:
        return ""
    error = value.get("error")
    if isinstance(error, dict):
        detail = error.get("message") or error.get("detail")
    else:
        detail = error
    detail = detail or value.get("message") or value.get("msg") or "接口返回业务错误"
    return str(detail).strip()[:300]


def _all_strings(value: Any) -> list[str]:
    result: list[str] = []

    def walk(node: Any, parent_key: str = "") -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                walk(child, str(key).lower())
        elif isinstance(node, list):
            for child in node:
                walk(child, parent_key)
        elif isinstance(node, str):
            text = node.strip()
            if parent_key in _META_KEYS:
                return
            if text and not text.startswith(("http://", "https://")):
                result.append(text)

    walk(value)
    return result


def extract_text(value: Any) -> str:
    """从常见的接口 JSON 结构中选择最合适的文本。"""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return "\n".join(item.strip() for item in value if item.strip())

    if isinstance(value, dict):
        # 先按常见正文键取值，避免把 code/msg 等状态字段当成正文。
        for key in _PREFERRED_TEXT_KEYS:
            if key not in value:
                continue
            candidate = extract_text(value[key])
            if candidate:
                return candidate

    strings = _all_strings(value)
    if not strings:
        return (
            json.dumps(value, ensure_ascii=False)
            if not isinstance(value, str)
            else value
        )
    return max(strings, key=lambda item: (len(item), -strings.index(item)))


def format_news(value: Any, fallback_date: str) -> str:
    """将每日 60 秒新闻 JSON 转换成与原插件一致的文本。"""
    payload = value.get("data", value) if isinstance(value, dict) else {}
    if not isinstance(payload, dict):
        return extract_text(value)
    date_text = str(payload.get("date") or fallback_date)
    tip = str(payload.get("tip") or "").strip()
    news = payload.get("news") or []
    if isinstance(news, str):
        news = [news]
    lines = [f"{date_text} 每日60秒新闻"]
    for item in news if isinstance(news, list) else []:
        text = str(item).strip()
        if text:
            lines.append(f"• {text}")
    if len(lines) == 1:
        fallback = extract_text(value)
        if fallback:
            return fallback
    if tip:
        lines.append(f"提示：{tip}")
    return "\n".join(lines)


def _error_detail(body: bytes) -> str:
    """从错误响应中提取不超过 300 字的可读说明。"""
    text = body.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                text = str(error.get("message") or error.get("detail") or text)
            else:
                text = str(data.get("message") or data.get("msg") or text)
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    text = " ".join(text.split())
    return text[:300]


def _find_image_url(value: Any, parent_key: str = "") -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("//"):
            text = "https:" + text
        if not text.startswith(("http://", "https://")):
            return None
        lowered = text.lower()
        has_image_ext = lowered.split("?", 1)[0].endswith(
            (".jpg", ".jpeg", ".png", ".webp", ".gif")
        )
        if parent_key in _IMAGE_KEYS or has_image_ext:
            return text
        return None
    if isinstance(value, dict):
        for key, child in value.items():
            found = _find_image_url(child, str(key).lower())
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_image_url(child, parent_key)
            if found:
                return found
    return None


class ContentClient:
    """带重试的同步式内容客户端；每次调用结束后关闭连接。"""

    def __init__(self, logger):
        self.logger = logger

    async def fetch_text(self, source: ContentSource) -> str:
        fmt = "json" if source.output_format == "image" else "text"
        params: dict[str, Any] = {"format": fmt}
        if source.date_required:
            params["date"] = _today(source)
        if source.api_key:
            params["apikey"] = source.api_key
        url = append_query(source.api, **params)
        last_error = ""
        for attempt in range(1, _RETRIES + 1):
            try:
                body, content_type, _ = await self._get(
                    url, source.timeout, MAX_TEXT_BYTES
                )
                data = _extract_json(body, content_type)
                if data is not None:
                    business_error = _json_error(data)
                    if business_error:
                        raise ContentError(business_error)
                    if source.key == "news":
                        return format_news(data, _today(source))
                    return extract_text(data)
                text = body.decode("utf-8", errors="replace").strip()
                if not text:
                    raise ContentError("接口返回了空内容")
                return text
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc) or type(exc).__name__
                self.logger.warning(
                    "[%s] 第 %d/%d 次获取文本失败：%s",
                    source.label,
                    attempt,
                    _RETRIES,
                    last_error,
                )
                if attempt < _RETRIES:
                    await asyncio.sleep(1)
        raise ContentError(f"{source.label}接口请求失败：{last_error}")

    async def fetch_image(self, source: ContentSource) -> bytes:
        fmt = "image" if source.output_format == "image" else "json"
        params: dict[str, Any] = {"format": fmt}
        if source.date_required:
            params["date"] = _today(source)
        if source.api_key:
            params["apikey"] = source.api_key
        url = append_query(source.api, **params)
        last_error = ""
        for attempt in range(1, _RETRIES + 1):
            try:
                body, content_type, _ = await self._get(
                    url, source.timeout, MAX_IMAGE_BYTES
                )
                data = _extract_json(body, content_type)
                if data is not None:
                    business_error = _json_error(data)
                    if business_error:
                        raise ContentError(business_error)
                    image_url = _find_image_url(data)
                    if not image_url:
                        raise ContentError("接口 JSON 中未找到图片地址")
                    body, content_type, _ = await self._get(
                        image_url, source.timeout, MAX_IMAGE_BYTES
                    )
                    if not body:
                        raise ContentError("下载到的图片为空")
                    return body
                if not body:
                    raise ContentError("接口返回了空图片")
                return body
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc) or type(exc).__name__
                self.logger.warning(
                    "[%s] 第 %d/%d 次获取图片失败：%s",
                    source.label,
                    attempt,
                    _RETRIES,
                    last_error,
                )
                if attempt < _RETRIES:
                    await asyncio.sleep(1)
        raise ContentError(f"{source.label}接口请求失败：{last_error}")

    async def _get(
        self, url: str, timeout: int, max_bytes: int
    ) -> tuple[bytes, str, int]:
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                "Accept": "*/*",
            }
            async with session.get(url, headers=headers) as response:
                content_type = response.headers.get("Content-Type", "")
                body = await response.read()
                if response.status != 200:
                    detail = _error_detail(body)
                    suffix = f"：{detail}" if detail else ""
                    raise ContentError(f"接口返回状态码 {response.status}{suffix}")
                if len(body) > max_bytes:
                    raise ContentError(
                        f"接口返回内容超过 {max_bytes // (1024 * 1024)} MiB 限制"
                    )
                return body, content_type, response.status

"""MaiBot 插件配置：所有展示名称、说明和提示均为中文。"""

from __future__ import annotations

import re
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from maibot_sdk import Field, PluginConfigBase
from pydantic import field_validator

from .targets import parse_target

OutputFormat = Literal["text", "image"]
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def option(
    label: str,
    description: str,
    *,
    placeholder: str | None = None,
    hint: str | None = None,
    hidden: bool = False,
    disabled: bool = False,
    password: bool = False,
    choices: dict[str, str] | None = None,
    **kwargs: Any,
) -> Any:
    """创建带中文 WebUI 元数据的配置字段。"""
    extra: dict[str, Any] = {"label": label}
    if placeholder is not None:
        extra["placeholder"] = placeholder
    if hint is not None:
        extra["hint"] = hint
    if hidden:
        extra["hidden"] = True
    if disabled:
        extra["disabled"] = True
    if password:
        extra["input_type"] = "password"
    if choices:
        extra["i18n"] = {
            "zh-CN": {f"choice:{value}": text for value, text in choices.items()}
        }
    return Field(description=description, json_schema_extra=extra, **kwargs)


def _validate_time_list(value: str, *, allow_empty: bool) -> str:
    text = str(value or "").strip().replace("，", ",")
    if not text:
        if allow_empty:
            return ""
        raise ValueError("推送时间不能为空，请填写如 08:00 或 08:00,18:00 的时间。")
    result: list[str] = []
    for raw in text.split(","):
        part = raw.strip()
        match = _TIME_RE.fullmatch(part)
        if not match:
            raise ValueError(
                f"时间“{part}”格式不正确。请使用 24 小时制 HH:MM，例如 08:00,18:30。"
            )
        result.append(f"{int(match.group(1)):02d}:{match.group(2)}")
    return ",".join(dict.fromkeys(result))


class PluginSection(PluginConfigBase):
    """插件总开关、管理员与配置版本。"""

    __ui_label__ = "基本设置"
    __ui_order__ = 0

    enabled: bool = option(
        "启用插件",
        "关闭后停止定时推送，并拒绝聊天命令；已有配置会保留。",
        default=True,
    )
    config_version: str = option(
        "配置版本",
        "由插件自动维护，请勿手动修改。",
        default="1.0.3",
        hidden=True,
        disabled=True,
    )
    admins: list[str] = option(
        "管理员账号",
        "允许执行状态查询、手动推送和更新预览的账号。纯账号默认仅匹配 QQ 平台；其他平台请使用 平台:用户ID 格式。",
        hint="每行一个，例如 123456789（仅匹配 QQ）或 qq:123456789、telegram:123456789。留空时仅关闭管理命令，不影响公开查询和定时推送。",
        default_factory=list,
    )

    @field_validator("admins")
    @classmethod
    def validate_admins(cls, value: list[str]) -> list[str]:
        result: list[str] = []
        for item in value:
            text = str(item or "").strip()
            if not text:
                continue
            if any(char.isspace() for char in text):
                raise ValueError("管理员账号中不能包含空白字符。")
            if ":" in text:
                platform_part, uid_part = text.split(":", 1)
                if not platform_part or not uid_part:
                    raise ValueError(
                        "带平台前缀的管理员账号格式应为 平台:用户ID，平台和用户ID均不能为空。"
                    )
            if text not in result:
                result.append(text)
        return result


class DeliverySection(PluginConfigBase):
    """群组推送目标、全局接口密钥和超时。"""

    __ui_label__ = "推送与网络"
    __ui_order__ = 10

    groups: list[str] = option(
        "推送群组",
        "定时推送与手动推送的目标群。每行填写一个群号，推荐使用 qq:群号；需要指定机器人账号时填写 qq:群号:机器人QQ号。",
        placeholder="qq:123456789",
        hint="也兼容只填群号。特殊情况下可用 stream:聊天流ID 直接指定 MaiBot 聊天流。",
        default_factory=list,
    )
    api_key: str = option(
        "全局接口密钥",
        "统一附加到新闻、摸鱼、金价、AI 资讯和历史今日接口的 apikey 参数；默认柠柚接口目前需要填写密钥才能访问。",
        placeholder="没有密钥时留空",
        password=True,
        default="",
    )
    timeout: int = option(
        "请求超时（秒）",
        "单次接口请求与图片下载的最长等待时间。",
        default=30,
        ge=5,
        le=300,
    )

    @field_validator("groups")
    @classmethod
    def validate_groups(cls, value: list[str]) -> list[str]:
        result: list[str] = []
        for item in value:
            text = str(item or "").strip()
            if not text:
                continue
            if any(char.isspace() for char in text):
                raise ValueError("推送目标中不能包含空白字符。")
            try:
                parse_target(text)
            except ValueError as exc:
                raise ValueError(f"推送目标“{text}”格式不正确：{exc}") from exc
            if text not in result:
                result.append(text)
        return result


class ScheduleSection(PluginConfigBase):
    """全局推送时间和时区。"""

    __ui_label__ = "定时计划"
    __ui_order__ = 20

    timezone: str = option(
        "任务时区",
        "定时任务使用的 IANA 时区。默认使用北京时间。",
        placeholder="Asia/Shanghai",
        default="Asia/Shanghai",
    )
    push_time: str = option(
        "全局推送时间",
        "未单独设置时间的内容会使用此时间。支持多个时间点，例如 08:00,12:00,18:00。",
        placeholder="08:00,12:00,18:00",
        default="08:00",
    )

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        text = str(value or "").strip() or "Asia/Shanghai"
        try:
            ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("请填写有效时区，例如 Asia/Shanghai。") from exc
        return text

    @field_validator("push_time")
    @classmethod
    def validate_push_time(cls, value: str) -> str:
        return _validate_time_list(value, allow_empty=False)


class ContentSection(PluginConfigBase):
    """五类内容共用的开关、时间、格式与接口字段。"""

    enabled: bool = option("启用定时推送", "关闭后不再自动推送此类内容。", default=True)
    push_time: str = option(
        "独立推送时间",
        "留空时使用全局推送时间；填写后覆盖全局时间。支持多个时间点。",
        placeholder="留空则跟随全局时间",
        default="",
    )
    format: OutputFormat = option(
        "返回格式",
        "文本会直接发送文字，图片会下载接口返回的图片后发送。",
        choices={"text": "文本", "image": "图片"},
        default="image",
    )
    api: str = option(
        "接口地址",
        "内容接口的完整地址，可保留原有查询参数。",
        default="",
    )

    @field_validator("api")
    @classmethod
    def validate_api(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text.startswith(("http://", "https://")):
            raise ValueError("接口地址必须以 http:// 或 https:// 开头。")
        return text

    @field_validator("push_time")
    @classmethod
    def validate_item_push_time(cls, value: str) -> str:
        return _validate_time_list(value, allow_empty=True)


class NewsSection(ContentSection):
    __ui_label__ = "每日 60 秒新闻"
    __ui_order__ = 30

    enabled: bool = option(
        "启用新闻推送", "开启后按计划推送每日 60 秒新闻。", default=True
    )
    api: str = option(
        "新闻接口地址",
        "默认使用柠柚 API 的每日 60 秒新闻接口。",
        placeholder="https://api.nycnm.cn/api/v2/60s",
        default="https://api.nycnm.cn/api/v2/60s",
    )


class MoyuSection(ContentSection):
    __ui_label__ = "摸鱼日历"
    __ui_order__ = 40

    enabled: bool = option("启用摸鱼日历", "开启后按计划推送摸鱼日历。", default=True)
    api: str = option(
        "摸鱼日历接口地址",
        "默认使用柠柚 API 的摸鱼日历接口。",
        placeholder="https://api.nycnm.cn/api/v2/moyu",
        default="https://api.nycnm.cn/api/v2/moyu",
    )


class GoldSection(ContentSection):
    __ui_label__ = "今日金价"
    __ui_order__ = 50

    enabled: bool = option("启用金价推送", "开启后按计划推送今日金价。", default=True)
    api: str = option(
        "金价接口地址",
        "默认使用柠柚 API 的今日金价接口。",
        placeholder="https://api.nycnm.cn/api/v2/jinjia",
        default="https://api.nycnm.cn/api/v2/jinjia",
    )


class AISection(ContentSection):
    __ui_label__ = "AI 资讯"
    __ui_order__ = 60

    enabled: bool = option("启用 AI 资讯", "开启后按计划推送 AI 资讯。", default=True)
    api: str = option(
        "AI 资讯接口地址",
        "默认使用柠柚 API 的 AI 资讯接口。自动推送会跳过星期日和星期一。",
        placeholder="https://api.nycnm.cn/api/v2/aizixun",
        default="https://api.nycnm.cn/api/v2/aizixun",
    )


class HistorySection(ContentSection):
    __ui_label__ = "历史今日"
    __ui_order__ = 70

    enabled: bool = option("启用历史今日", "开启后按计划推送历史今日。", default=True)
    api: str = option(
        "历史今日接口地址",
        "默认使用柠柚 API 的历史今日接口。",
        placeholder="https://api.nycnm.cn/api/v2/history",
        default="https://api.nycnm.cn/api/v2/history",
    )


class Settings(PluginConfigBase):
    """每日定时推送插件的完整配置。"""

    plugin: PluginSection = Field(default_factory=PluginSection)
    delivery: DeliverySection = Field(default_factory=DeliverySection)
    schedule: ScheduleSection = Field(default_factory=ScheduleSection)
    news: NewsSection = Field(default_factory=NewsSection)
    moyu: MoyuSection = Field(default_factory=MoyuSection)
    gold: GoldSection = Field(default_factory=GoldSection)
    ai: AISection = Field(default_factory=AISection)
    history: HistorySection = Field(default_factory=HistorySection)

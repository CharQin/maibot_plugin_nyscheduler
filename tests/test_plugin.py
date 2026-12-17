"""离线单元测试：不访问外网，不连接真实 QQ。"""

import asyncio
import base64
import json
import tomllib
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from maibot_sdk.config import generate_plugin_config_schema
from maibot_sdk.context import PluginContext, PluginPaths
from pydantic import ValidationError

from ..content import (
    _error_detail,
    _find_image_url,
    _json_error,
    append_query,
    extract_text,
    format_news,
)
from ..plugin import COMMAND_RE, create_plugin
from ..schedule import next_push_at, parse_time_spec
from ..settings import Settings
from ..targets import _stream_from_result, parse_target

ROOT = Path(__file__).resolve().parents[1]


class Host:
    def __init__(self):
        self.sent = []
        self.images = []
        self.actions = []
        self.streams = {"group": "stream-group"}
        self.manifest = json.loads(
            (ROOT / "_manifest.json").read_text(encoding="utf-8")
        )

    async def rpc(self, method, plugin_id, payload, **kwargs):
        assert method == "cap.call"
        assert plugin_id == "local.nyscheduler"
        capability = payload["capability"]
        assert capability in self.manifest["capabilities"], capability
        args = payload["args"]
        if capability == "send.text":
            self.sent.append((args.get("stream_id"), args.get("text")))
            return {"success": True}
        if capability == "send.image":
            self.images.append((args.get("stream_id"), args.get("image_base64")))
            return {"success": True}
        if capability == "chat.open_session":
            return {
                "stream_id": self.streams.get(args.get("group_id", ""), "stream-group")
            }
        if capability == "chat.get_stream_by_group_id":
            return {
                "stream_id": self.streams.get(args.get("group_id", ""), "stream-group")
            }
        if capability == "api.call":
            self.actions.append((args.get("api_name"), args.get("args")))
            return {"success": True, "result": {"status": "ok"}}
        raise AssertionError(capability)


class FakeContentClient:
    def __init__(self, text="测试内容", image=b"image-bytes"):
        self.text = text
        self.image = image

    async def fetch_text(self, source):
        return self.text

    async def fetch_image(self, source):
        return self.image


class ConfigTests(unittest.TestCase):
    def test_example_config_loads(self):
        data = tomllib.loads((ROOT / "config.example.toml").read_text(encoding="utf-8"))
        settings = Settings.model_validate(data)
        self.assertEqual(settings.schedule.timezone, "Asia/Shanghai")
        self.assertEqual(settings.delivery.groups, ["qq:123456789"])

    def test_schema_is_chinese_and_choices_localized(self):
        schema = generate_plugin_config_schema(
            Settings,
            plugin_id="local.nyscheduler",
            plugin_name="每日定时推送",
            plugin_version="1.0.3",
        )
        sections = schema["sections"]
        self.assertEqual(sections["plugin"]["title"], "基本设置")
        self.assertEqual(sections["delivery"]["fields"]["groups"]["label"], "推送群组")
        format_field = sections["news"]["fields"]["format"]
        self.assertEqual(format_field["label"], "返回格式")
        self.assertEqual(format_field["i18n"]["zh-CN"]["choice:text"], "文本")

    def test_every_visible_field_is_localized(self):
        schema = generate_plugin_config_schema(
            Settings,
            plugin_id="local.nyscheduler",
            plugin_name="每日定时推送",
            plugin_version="1.0.3",
        )
        for section_name, section in schema["sections"].items():
            self.assertTrue(
                any("\u4e00" <= ch <= "\u9fff" for ch in section["title"]), section_name
            )
            for field_name, field in section["fields"].items():
                label = field.get("label") or ""
                description = field.get("description") or ""
                self.assertTrue(
                    any("\u4e00" <= ch <= "\u9fff" for ch in label), field_name
                )
                self.assertTrue(
                    any("\u4e00" <= ch <= "\u9fff" for ch in description), field_name
                )

    def test_time_validation(self):
        settings = Settings.model_validate(
            {"schedule": {"push_time": "8:00，18:30"}, "news": {"push_time": ""}}
        )
        self.assertEqual(settings.schedule.push_time, "08:00,18:30")
        with self.assertRaises(ValidationError):
            Settings.model_validate({"schedule": {"push_time": "25:90"}})
        with self.assertRaises(ValidationError):
            Settings.model_validate({"delivery": {"groups": ["bad"]}})
        with self.assertRaises(ValidationError):
            Settings.model_validate({"news": {"api": "ftp://example.test"}})
        with self.assertRaises(ValidationError):
            Settings.model_validate({"plugin": {"admins": [":12345"]}})
        with self.assertRaises(ValidationError):
            Settings.model_validate({"plugin": {"admins": ["qq:"]}})


class ScheduleAndContentTests(unittest.TestCase):
    def test_multiple_times(self):
        values = parse_time_spec("08:00,18:30")
        self.assertEqual([value.hour for value in values], [8, 18])
        after = datetime.fromisoformat("2026-12-07T09:00:00+08:00")
        target = next_push_at("08:00,18:30", "Asia/Shanghai", after=after)
        self.assertEqual(target.hour, 18)

    def test_query_and_json_helpers(self):
        self.assertEqual(
            append_query("https://example.test/api?format=image&x=1", apikey="k"),
            "https://example.test/api?format=image&x=1&apikey=k",
        )
        self.assertEqual(
            extract_text({"code": 200, "data": {"content": "正文内容"}}), "正文内容"
        )
        self.assertEqual(
            _find_image_url({"data": {"cover": "https://example.test/a.png"}}),
            "https://example.test/a.png",
        )
        text = format_news(
            {
                "data": {
                    "date": "2026-12-07",
                    "news": ["第一条", "第二条"],
                    "tip": "提示",
                }
            },
            "2026-12-07",
        )
        self.assertIn("每日60秒新闻", text)
        self.assertIn("• 第一条", text)
        self.assertIn("提示：提示", text)

    def test_error_detail(self):
        body = b'{"error":{"message":"access denied: missing apikey"}}'
        self.assertIn("missing apikey", _error_detail(body))

    def test_business_json_error(self):
        self.assertEqual(
            _json_error({"code": 403, "msg": "missing key"}), "missing key"
        )
        self.assertEqual(
            _json_error({"success": False, "error": {"message": "bad"}}), "bad"
        )
        self.assertEqual(_json_error({"code": 200, "data": "ok"}), "")
        self.assertEqual(_json_error({"code": "403", "msg": "denied"}), "denied")


class PluginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.host = Host()
        self.plugin = create_plugin()
        self.plugin._set_context(
            PluginContext(
                "local.nyscheduler",
                self.host.rpc,
                PluginPaths(Path(self.temp.name), Path(self.temp.name) / "tmp"),
            )
        )
        cfg = self.plugin.build_default_config()
        cfg["plugin"]["admins"] = ["12345"]
        cfg["delivery"]["groups"] = ["qq:987654321"]
        cfg["delivery"]["api_key"] = "test-key"
        self.plugin.set_plugin_config(cfg)
        await self.plugin.on_load()
        self.addAsyncCleanup(self.plugin.on_unload)
        self.plugin.client = FakeContentClient()

    async def cmd(self, text, user="12345", platform="qq", message_id=None):
        group = COMMAND_RE.fullmatch(text).groupdict()
        message = {
            "account_id": "10000",
            "platform": platform,
            "message_info": {"user_info": {"user_id": user, "user_name": "测试用户"}},
            "raw_message": [{"type": "text", "data": text}],
        }
        if message_id:
            message["message_id"] = message_id
        return await self.plugin.command(
            "stream-current", user, platform, group, message
        )

    async def test_public_text_and_image(self):
        self.plugin.config.news.format = "text"
        await self.cmd("/新闻")
        self.assertIn("测试内容", self.host.sent[-1][1])
        self.plugin.config.news.format = "image"
        self.plugin.config.news.api = "https://example.test/news"
        await self.cmd("/60s")
        stream, encoded = self.host.images[-1]
        self.assertEqual(stream, "stream-current")
        self.assertEqual(base64.b64decode(encoded), b"image-bytes")

    async def test_admin_required(self):
        await self.cmd("/新闻管理 status", user="99999")
        self.assertIn("仅限插件配置中的管理员", self.host.sent[-1][1])

    async def test_bare_admin_only_matches_qq_platform(self):
        await self.cmd("/新闻管理 status", user="12345", platform="telegram")
        self.assertIn("仅限插件配置中的管理员", self.host.sent[-1][1])

        await self.cmd("/新闻管理 push", user="12345", platform="discord")
        self.assertIn("仅限插件配置中的管理员", self.host.sent[-1][1])
        self.assertEqual(self.host.images, [])

        await self.cmd("/新闻管理 status", user="12345", platform="")
        self.assertIn("仅限插件配置中的管理员", self.host.sent[-1][1])

        await self.cmd("/新闻管理 status", user="12345", platform="QQ")
        self.assertIn("每日定时推送 · 运行状态", self.host.sent[-1][1])

    async def test_platform_prefixed_admin_requires_exact_platform(self):
        self.plugin.config.plugin.admins = [
            "telegram:54321",
            "matrix:@alice:example.org",
        ]
        await self.cmd("/新闻管理 status", user="54321", platform="qq")
        self.assertIn("仅限插件配置中的管理员", self.host.sent[-1][1])

        await self.cmd("/新闻管理 status", user="54321", platform="Telegram")
        self.assertIn("每日定时推送 · 运行状态", self.host.sent[-1][1])

        await self.cmd(
            "/新闻管理 status",
            user="@alice:example.org",
            platform="matrix",
        )
        self.assertIn("每日定时推送 · 运行状态", self.host.sent[-1][1])

    async def test_manual_push_resolves_group_and_sends(self):
        await self.cmd("/新闻管理 push")
        self.assertEqual(self.host.images[-1][0], "stream-group")
        self.assertIn("成功 1，失败 0", self.host.sent[-1][1])
        self.assertIn("测试用户", self.host.sent[-1][1])

    async def test_lowercase_ai_alias(self):
        self.plugin.config.ai.format = "text"
        await self.cmd("/ai资讯")
        self.assertIn("测试内容", self.host.sent[-1][1])

    async def test_duplicate_message_id_is_sent_once(self):
        self.plugin.config.news.format = "text"
        await self.cmd("/新闻", message_id="platform-message-1")
        await self.cmd("/新闻", message_id="platform-message-1")
        self.assertEqual(len(self.host.sent), 1)

    async def test_different_message_ids_are_not_deduplicated(self):
        self.plugin.config.news.format = "text"
        await self.cmd("/新闻", message_id="platform-message-1")
        await self.cmd("/新闻", message_id="platform-message-2")
        self.assertEqual(len(self.host.sent), 2)
    async def test_concurrent_duplicate_message_is_sent_once(self):
        self.plugin.config.news.format = "text"
        await asyncio.gather(
            self.cmd("/新闻", message_id="platform-message-concurrent"),
            self.cmd("/新闻", message_id="platform-message-concurrent"),
        )
        self.assertEqual(len(self.host.sent), 1)

    async def test_duplicate_without_message_id_uses_short_window(self):
        self.plugin.config.news.format = "text"
        await self.cmd("/新闻")
        await self.cmd("/新闻")
        self.assertEqual(len(self.host.sent), 1)

    async def test_same_query_after_window_is_allowed(self):
        self.plugin.config.news.format = "text"
        with patch(
            "maibot_plugin_nyscheduler.plugin.time.monotonic",
            side_effect=[100.0, 106.0],
        ):
            await self.cmd("/新闻")
            await self.cmd("/新闻")
        self.assertEqual(len(self.host.sent), 2)

    def test_targets(self):
        self.assertEqual(parse_target("123").group_id, "123")
        self.assertEqual(parse_target("qq:456").platform, "qq")
        self.assertEqual(parse_target("qq:456:789").account_id, "789")
        self.assertEqual(parse_target("stream:abc").stream_id, "abc")
        self.assertEqual(
            _stream_from_result({"stream": {"stream_id": "nested"}}), "nested"
        )


if __name__ == "__main__":
    unittest.main()

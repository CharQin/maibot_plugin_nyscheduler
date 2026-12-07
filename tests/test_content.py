"""内容请求端到端离线测试：使用本机 aiohttp 临时服务。"""

import logging
import unittest
from unittest.mock import patch

from aiohttp import web

from .. import content as content_module
from ..content import ContentClient, ContentError, ContentSource


class ContentClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.router.add_get("/text", self.text)
        app.router.add_get("/image", self.image)
        app.router.add_get("/image.png", self.image_bytes)
        app.router.add_get("/forbidden", self.forbidden)
        app.router.add_get("/business-error", self.business_error)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        socket = site._server.sockets[0]
        self.base = f"http://127.0.0.1:{socket.getsockname()[1]}"
        self.client = ContentClient(logging.getLogger("test.nyscheduler"))

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def text(self, request):
        return web.Response(text="本地新闻正文")

    async def image(self, request):
        return web.json_response({"data": {"image": self.base + "/image.png"}})

    async def image_bytes(self, request):
        return web.Response(body=b"fake-png", content_type="image/png")

    async def forbidden(self, request):
        return web.json_response(
            {"error": {"message": "访问被拒绝: 缺少必要的 apikey 参数"}},
            status=403,
        )

    async def business_error(self, request):
        return web.json_response({"success": False, "msg": "业务失败"})

    def source(self, path, output_format="text", key="news"):
        return ContentSource(
            key=key,
            label="测试内容",
            api=self.base + path,
            output_format=output_format,
            timeout=5,
            timezone="Asia/Shanghai",
        )

    async def test_text_and_image(self):
        self.assertEqual(
            await self.client.fetch_text(self.source("/text")), "本地新闻正文"
        )
        self.assertEqual(
            await self.client.fetch_image(self.source("/image", output_format="image")),
            b"fake-png",
        )

    async def test_http_and_business_error_are_readable(self):
        with patch.object(content_module, "_RETRIES", 1):
            with self.assertRaisesRegex(ContentError, "缺少必要的 apikey 参数"):
                await self.client.fetch_text(self.source("/forbidden"))
            with self.assertRaisesRegex(ContentError, "业务失败"):
                await self.client.fetch_text(self.source("/business-error"))


if __name__ == "__main__":
    unittest.main()

"""Voice signalling honors the shared explicit proxy without live API calls."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from salon.config import Config
from salon.voice import create_session


class VoiceTransportTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, config, *, error=None, status=200):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = SimpleNamespace(status_code=status, text="v=0\r\nanswer")
        if error is not None:
            client.post.side_effect = error
        with patch("salon.voice.httpx.AsyncClient", return_value=client) as factory:
            result = await create_session("v=0\r\noffer", config)
        return result, factory.call_args.kwargs, client.post.call_args.kwargs

    async def test_configured_proxy_is_forwarded_without_changing_session_schema(self):
        config = Config(openai_api_key="fake-only-key", proxy_url="http://proxy-user:fake-pass@127.0.0.1:7890")
        result, options, request = await self.invoke(config)
        self.assertEqual(options, {"timeout": 30, "follow_redirects": False, "trust_env": False, "proxy": config.proxy_url})
        self.assertEqual(result, {"sdp": "v=0\r\nanswer"})
        self.assertEqual(request["headers"]["Authorization"], "Bearer fake-only-key")
        self.assertNotIn(config.proxy_url, str(request))
        self.assertNotIn(config.openai_api_key, str(request["files"]))

    async def test_absent_proxy_keeps_previous_transport_options(self):
        result, options, _ = await self.invoke(Config(openai_api_key="fake-only-key"))
        self.assertEqual(options, {"timeout": 30, "follow_redirects": False, "trust_env": False})
        self.assertEqual(set(result), {"sdp"})

    async def test_proxy_failure_never_exposes_credentials_or_api_key(self):
        config = Config(openai_api_key="fake-only-key", proxy_url="http://proxy-user:fake-pass@127.0.0.1:7890")
        with self.assertRaises(ValueError) as caught:
            await self.invoke(config, error=httpx.ProxyError(config.proxy_url + " " + config.openai_api_key))
        message = str(caught.exception)
        self.assertIn("اتصال به سرویس صوتی برقرار نشد", message)
        for private in (config.openai_api_key, config.proxy_url, "fake-pass", "proxy-user"):
            self.assertNotIn(private, message)


if __name__ == "__main__":
    unittest.main()

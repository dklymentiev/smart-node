"""A gateway that is restarting is waited for, and only while nothing was sent."""
import asyncio
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("SN_CORE_API_URL", "http://127.0.0.1:1")
os.environ.setdefault("BRIN_API_KEY", "test")

import httpx  # noqa: E402
from core import executor  # noqa: E402


class Client:
    def __init__(self, *ends):
        self.ends, self.sent = list(ends), 0

    async def post(self, url, json):
        self.sent += 1
        end = self.ends.pop(0)
        if isinstance(end, Exception):
            raise end
        return end


async def _no_sleep(_s):
    return None


def _post(client):
    with patch.object(executor.asyncio, "sleep", _no_sleep):
        return asyncio.run(executor.post_when_up(client, "http://gw", {}))


class GatewayComesBack(unittest.TestCase):
    def test_a_refused_connection_is_tried_until_it_opens(self):
        c = Client(httpx.ConnectError("refused"), httpx.ConnectError("refused"), "ok")
        self.assertEqual((_post(c), c.sent), ("ok", 3))

    def test_a_connection_lost_after_sending_is_not_repeated(self):
        c = Client(httpx.ReadError("reset"), "ok")
        with self.assertRaises(httpx.ReadError):
            _post(c)
        self.assertEqual(c.sent, 1)

    def test_it_does_not_wait_for_ever(self):
        with patch.object(executor, "GATEWAY_BACK_S", 0), self.assertRaises(httpx.ConnectError):
            _post(Client(httpx.ConnectError("refused"), "ok"))


if __name__ == "__main__":
    unittest.main()

"""A guest is not told "could not answer" because the gateway's bucket was empty for a moment.
The limiter refuses before anything is stored, so brin waits and sends again; any other 429
is not repeated, and a turn that still fails leaves an event a watchdog can count."""
import asyncio
import os
import unittest
from unittest.mock import patch

# main reads these at import (the turn_failed payload test imports it)
os.environ.setdefault("SN_CORE_API_URL", "http://127.0.0.1:1")
os.environ.setdefault("BRIN_API_KEY", "test")

from core import executor  # noqa: E402


class FakeResponse:
    def __init__(self, status, body, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        return self._body


LIMITED = FakeResponse(429, {"detail": "Rate limit exceeded"}, {"Retry-After": "1"})
OK = FakeResponse(200, {"response": {"role": "assistant", "content": "Hello"}})


def run_chat(responses):
    sent = []
    queue = list(responses)

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def post(self, url, json):
            sent.append(url)
            return queue.pop(0)

    async def no_sleep(_s):
        return None

    async def run():
        instance = executor.Executor.__new__(executor.Executor)
        with patch.object(executor.httpx, "AsyncClient", FakeClient), \
             patch.object(executor, "gateway_call_timeout", lambda: 20), \
             patch.object(executor.asyncio, "sleep", no_sleep):
            return await instance._chat_response("session", "enriched", raw_content="raw")

    return sent, run


class GatewayRateLimitRetryTest(unittest.TestCase):
    def test_a_limiter_refusal_is_sent_again_until_it_passes(self):
        sent, run = run_chat([LIMITED, LIMITED, OK])
        try:
            asyncio.run(run())
        except Exception as e:   # what follows a 200 is not this test's concern
            self.assertNotIsInstance(e, executor.GatewayRateLimitedError)
        self.assertEqual(len(sent), 3)

    def test_a_refusal_that_never_lifts_ends_as_a_named_failure(self):
        n = executor.GATEWAY_RATE_LIMIT_RETRIES + 1
        sent, run = run_chat([LIMITED] * n)
        with self.assertRaises(executor.GatewayRateLimitedError):
            asyncio.run(run())
        self.assertEqual(len(sent), n)

    def test_another_429_is_not_repeated(self):
        other = FakeResponse(429, {"detail": "upstream model limit"})
        sent, run = run_chat([other, OK])
        with self.assertRaises(RuntimeError) as caught:
            asyncio.run(run())
        self.assertNotIsInstance(caught.exception, executor.GatewayRateLimitedError)
        self.assertEqual(len(sent), 1)

    def test_the_wait_follows_retry_after_and_grows(self):
        self.assertEqual(executor.rate_limit_delay(LIMITED, 0), 1.0)
        self.assertEqual(executor.rate_limit_delay(LIMITED, 2), 2.0)
        self.assertLessEqual(executor.rate_limit_delay(LIMITED, 10), 8.0)
        no_header = FakeResponse(429, {"detail": "Rate limit exceeded"})
        self.assertEqual(executor.rate_limit_delay(no_header, 0), 0.5)


class TurnFailedEventTest(unittest.TestCase):
    def test_the_event_names_the_kind_never_the_text(self):
        import importlib
        main = importlib.import_module("main")
        exc = RuntimeError("gateway returned 502 at http://internal-host/secret/path")
        payload = main.turn_failed_payload("web", "bot:1", exc)
        self.assertEqual(payload, {"via": "web", "conversation": "bot:1", "reason": "RuntimeError"})
        self.assertNotIn("internal-host", repr(payload))


if __name__ == "__main__":
    unittest.main()

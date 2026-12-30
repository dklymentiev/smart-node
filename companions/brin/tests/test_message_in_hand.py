"""Brin says which messages it works on, so a wake nobody has is known as such."""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

for name in ("SN_CORE_API_URL", "AI_GATEWAY_URL", "PLANNER_API_URL"):
    os.environ.setdefault(name, "http://127.0.0.1:1")
os.environ.setdefault("SN_SERVICE_AUTH_SECRET", "test")
os.environ.setdefault("BRIN_API_KEY", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main  # noqa: E402


class InHandTest(unittest.TestCase):
    def ask(self, ref):
        return asyncio.run(main.message_in_hand(ref))["in_hand"]

    def run_one(self, end):
        seen = []

        async def work(_req):
            seen.append((await main.message_in_hand("runner-a-1"))["in_hand"])
            seen.append((await main.message_in_hand("runner-b-1"))["in_hand"])
            return end()
        with mock.patch.object(main, "send_message", work):
            try:
                asyncio.run(main.message_route(main.MessageRequest(message="x", context={"user_id": "runner-a-1"})))
            except ValueError:
                pass
        return seen

    def test_only_while_it_is_worked_on(self):
        self.assertEqual(self.run_one(lambda: "ok"), [True, False])
        self.assertFalse(self.ask("runner-a-1"))

    def test_an_error_ends_it_too(self):
        def fail():
            raise ValueError
        self.assertEqual(self.run_one(fail), [True, False])
        self.assertFalse(self.ask("runner-a-1"))


if __name__ == "__main__":
    unittest.main()

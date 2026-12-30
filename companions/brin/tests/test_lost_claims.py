"""An agent stayed busy for up to half an hour after its turn had ended.

The release is one call to core-api. When core-api was being restarted at that moment the
call was lost, and claims were taken back only once, when the Runner itself started: after a
reboot core-api was not up yet and that one time was lost too (2026-12-24).
"""
import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SN_CORE_API_URL", "http://127.0.0.1:1")
os.environ.setdefault("SN_SERVICE_AUTH_SECRET", "test")
os.environ.setdefault("PLANNER_API_URL", "http://127.0.0.1:1")
os.environ.setdefault("AI_GATEWAY_URL", "http://127.0.0.1:1")

import runner  # noqa: E402


class Answer:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class Node:
    """core-api and the gateway, as much of them as a claim needs."""

    def __init__(self, ref, age=300, running=False, sessions=1, in_hand=None):
        self.in_hand = in_hand
        self.ref, self.age, self.running, self.sessions = ref, age, running, sessions
        self.down, self.released, self.asked = False, [], []

    async def get(self, url, params=None, **kw):
        if "/api/agents/state" in url:
            if self.down:
                raise ConnectionError("core-api is restarting")
            at = datetime.now(timezone.utc) - timedelta(seconds=self.age)
            return Answer({"agents": [{"slug": "otto", "wakes": [
                {"conversation": "desk:d1", "ref": self.ref, "updated_at": at.isoformat()}] if self.ref else []}]})
        if url.endswith("/activity"):
            return Answer({"in_progress": self.running})
        if url.endswith("/messages/in-hand"):
            return Answer({}, 404) if self.in_hand is None else Answer({"in_hand": self.in_hand})
        self.asked.append(params["conversation"])
        return Answer({"sessions": [{"session_id": "s"}] * self.sessions})

    async def post(self, url, json=None, **kw):
        if url.endswith("/runtime") and json["action"] == "release":
            self.released.append(self.ref)
            self.ref = None
        return Answer({})


def polls(node, n=3):
    async def go():
        for _ in range(n):
            await runner._adopt_claims(node)
            await runner._sweep_held_claims(node)
    asyncio.run(go())


class LostClaimsTest(unittest.TestCase):
    def setUp(self):
        self.clean()
        self.addCleanup(self.clean)

    @staticmethod
    def clean():
        runner._held.clear()
        runner._inflight.clear()
        runner._adopted_at = None

    def test_f18_a_claim_whose_release_was_lost_is_released(self):
        node = Node("runner-otto-5-1")
        polls(node)
        self.assertEqual(node.released, ["runner-otto-5-1"])

    def test_f18_core_api_down_at_the_start_is_asked_again(self):
        node = Node("runner-otto-5-1")
        node.down = True
        polls(node)
        self.assertEqual(node.released, [])
        node.down = False
        polls(node)
        self.assertEqual(node.released, ["runner-otto-5-1"])

    def test_f18_a_claim_of_a_chat_is_released_too(self):
        node = Node("desk-d1")
        polls(node)
        self.assertEqual(node.released, ["desk-d1"])
        self.assertEqual(set(node.asked), {"otto:desk:d1"})

    def test_f18_a_live_turn_keeps_its_agent(self):
        for node in (Node("runner-otto-5-1", running=True), Node("desk-d1", running=True),
                     Node("runner-otto-5-1", sessions=0),       # no session, and brin does not say
                     Node("runner-otto-5-1", sessions=0, in_hand=True),     # an HTTP model: only brin knows
                     Node("runner-otto-5-1", age=5, sessions=0, in_hand=False),     # the call is on its way
                     Node("desk-d1", sessions=0, in_hand=False),
                     Node("desk-d1", age=5),                    # claimed, the turn is about to start
                     Node("dispatch:7")):                       # somebody else's
            with self.subTest(ref=node.ref, age=node.age):
                self.clean()
                polls(node)
                self.assertEqual(node.released, [])

    def test_f120_a_wake_that_never_reached_brin_is_released(self):
        """The Runner was stopped between the claim and the call: the agent was deaf for half an hour."""
        node = Node("runner-otto-5-1", sessions=0, in_hand=False)
        polls(node, 1)
        self.assertEqual(node.released, [])     # one look is not enough
        polls(node, 1)
        self.assertEqual(node.released, ["runner-otto-5-1"])

    def test_f18_a_wake_being_launched_is_not_touched(self):
        node = Node("runner-otto-5-1")
        runner._inflight.add(("otto", "desk:d1"))
        polls(node)
        self.assertEqual(node.released, [])


if __name__ == "__main__":
    unittest.main()

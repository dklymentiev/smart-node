"""The Runner starts, holds and ends several wakes of one agent."""
import asyncio
import os
import unittest

os.environ.setdefault("SN_CORE_API_URL", "http://127.0.0.1:1")
os.environ.setdefault("SN_SERVICE_AUTH_SECRET", "test")
os.environ.setdefault("PLANNER_API_URL", "http://127.0.0.1:1")
os.environ.setdefault("AI_GATEWAY_URL", "http://127.0.0.1:1")

import runner  # noqa: E402


def wake(n):
    return {"reason": "general", "ids": [n], "trust": "minimal", "split": True, "conversation": "desk:%d" % n}


def agent(*wakes, **more):
    return {"slug": "mia", "due_ids": [w["ids"][0] for w in wakes], "exhausted_ids": [], "max_id": 9,
            "next_wake": wakes[0] if wakes else None, "more_wakes": list(wakes[1:]), "wake_requested_at": None, **more}


class ParallelTest(unittest.TestCase):
    def setUp(self):
        for d in (runner._inflight, runner._held, runner._retry_after, runner._wake_failures, runner._last_flag):
            d.clear()
        self.names = ("_pending", "_busy_count", "_launch", "_report_exhausted", "_chats_in_progress", "_runtime", "_get",
                      "_turn_running", "_emit")
        self.saved = {n: getattr(runner, n) for n in self.names}
        self.started, self.calls, self.busy, self.talking = [], [], 0, set()

        async def _busy_count(_c):
            return self.busy

        async def _launch(slug, ref, *a, **kw):
            self.started.append((a[-1], ref, a[3], a[4]))

        async def _report_exhausted(_a):
            return None

        async def _chats_in_progress(_c):
            return self.talking

        async def _runtime(_c, slug, action, **kw):
            self.calls.append((action, kw.get("ref")))
            return {}

        async def _emit(*_a):
            return None
        for n, f in list(locals().items()):
            if n in self.names:
                setattr(runner, n, f)

    def tearDown(self):
        for n, f in self.saved.items():
            setattr(runner, n, f)

    def tick(self, *agents):
        async def go():
            async def _pending(_c):
                return list(agents)
            runner._pending = _pending
            await runner.tick()
            await asyncio.sleep(0)
        asyncio.run(go())
        return [s[0] for s in self.started]

    def test_every_conversation_gets_its_own_wake_with_its_own_letters(self):
        self.assertEqual(self.tick(agent(wake(1), wake(2), wake(3))), ["desk:1", "desk:2", "desk:3"])
        self.assertEqual([(s[2], s[3]) for s in self.started], [([1], [1]), ([2], [2]), ([3], [3])])
        self.assertEqual(len({s[1] for s in self.started}), 3)

    def test_the_same_conversation_is_not_started_again_while_it_runs(self):
        self.tick(agent(wake(1)))
        self.assertEqual(self.tick(agent(wake(1), wake(2))), ["desk:1", "desk:2"])

    def test_the_node_s_own_limit_still_stands_above(self):
        self.busy = runner.BACKGROUND_CEILING - 1
        self.assertEqual(len(self.tick(agent(wake(1), wake(2), wake(3)))), 1)

    def test_on_a_full_node_who_waits_longest_goes_first_whatever_the_name(self):
        """270 letters at once: Nora, Theo and Victor got no place in 110 s."""
        self.busy = runner.BACKGROUND_CEILING - 2
        self.assertEqual(self.tick(agent(wake(4), wake(5), slug="alex"), agent(wake(3), wake(6), slug="victor")), ["desk:3", "desk:4"])

    def test_people_in_chats_take_none_of_the_runners_places(self):
        """Six guests at one desk, and the colleague's answer they wait for got no place."""
        wakes = [{"ref": "desk-%d" % n} for n in range(6)] + [{"ref": "dispatch:9"}, {"ref": "runner-mia-1-1"}]

        async def _get(_c, _path):
            return {"agents": [{"slug": "mia", "wakes": wakes}, {"slug": "alex", "wakes": []}], "running": 8}
        runner._get = _get
        self.assertEqual(asyncio.run(self.saved["_busy_count"](None)), 1)

    def test_a_wake_for_its_own_messages_leaves_the_tasks_flag(self):
        letter = {**wake(1), "trust": "full", "conversation": "*"}
        self.tick(agent(letter, wake_requested_at="t1"))
        self.assertNotIn("mia", runner._last_flag)
        runner._inflight.clear()
        self.tick(agent({**letter, "split": False}, wake_requested_at="t1"))
        self.assertEqual(runner._last_flag["mia"], "t1")

    def test_an_urgent_letter_goes_before_those_who_wait_longer(self):
        self.busy = runner.BACKGROUND_CEILING - 1
        self.assertEqual(self.tick(agent(wake(1), slug="alex"), agent({**wake(9), "urgent": True}, slug="victor")), ["desk:9"])

    def test_a_failed_wake_holds_back_its_own_conversation_only(self):
        async def fail():
            await runner._wake_failed(None, "mia", "wake 500", None, "runner-1", "desk:1")
        asyncio.run(fail())
        self.assertIn(("release", "runner-1"), self.calls)
        self.assertEqual(self.tick(agent(wake(1), wake(2))), ["desk:2"])

    def test_a_chat_being_answered_now_is_not_woken_for(self):
        self.talking = {("mia", "desk:1")}
        self.assertEqual(self.tick(agent(wake(1), wake(2))), ["desk:2"])

    def test_a_gateway_that_cannot_say_starts_none(self):
        self.talking = None
        self.assertEqual(self.tick(agent(wake(1))), [])

    def test_an_agent_with_no_room_is_left_alone(self):
        self.assertEqual(self.tick(agent()), [])

    def test_lost_claims_are_taken_back_one_by_one(self):
        old = "2026-01-01T00:00:00+00:00"
        over = {"runner-1"}

        async def _get(_c, _path):
            return {"agents": [{"slug": "mia", "status": "busy", "current_ref": "runner-2", "updated_at": old, "wakes": [
                {"conversation": "desk:%d" % n, "ref": "runner-%d" % n, "updated_at": old} for n in (1, 2)]}]}

        async def _turn_running(_c, _agent, ref):
            return ref not in over
        runner._get, runner._turn_running, runner._adopted_at = _get, _turn_running, None

        async def go():
            self.assertEqual(await runner._adopt_claims(None), 2)
            for _ in range(3):
                await runner._sweep_held_claims(None)
        asyncio.run(go())
        self.assertEqual([c for c in self.calls if c[0] == "release"], [("release", "runner-1")])
        self.assertEqual(list(runner._held), [("mia", "desk:2")])


if __name__ == "__main__":
    unittest.main()

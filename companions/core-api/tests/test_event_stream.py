"""The live stream hands an event about a chat to that chat's owner only."""
import asyncio
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import event_stream  # noqa: E402

OWNERS = {"d1": (1, 7), "d2": (1, 8)}


class FakeConn:
    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, sql, params): conn.desk = params[0]
            def fetchone(self): return OWNERS.get(conn.desk)
        return Cur()


class EventStreamTest(unittest.TestCase):
    def setUp(self):
        event_stream._subscribers.clear()
        event_stream._desk_owner.clear()
        event_stream._lagged.clear()

    def test_only_the_owner_of_the_chat_gets_it(self):
        async def run():
            mine, theirs = event_stream.subscribe(1, 7), event_stream.subscribe(1, 8)
            conn = FakeConn()
            # a desk entity, either spelling, and a reminder naming its desk
            event_stream._deliver(conn, json.dumps({"id": 1, "type": "agent.turn_completed", "entity_type": "desk", "entity_id": "d1"}))
            event_stream._deliver(conn, json.dumps({"id": 2, "type": "message.delivered", "entity_type": "desk", "entity_id": "desk:d1"}))
            event_stream._deliver(conn, json.dumps({"id": 3, "type": "reminder.sent", "entity_type": "reminder", "desk": "d1"}))
            # not about a chat: nobody
            event_stream._deliver(conn, json.dumps({"id": 4, "type": "auth.permission_granted", "entity_type": "permission"}))
            got = [mine.get_nowait() for _ in range(mine.qsize())]
            self.assertEqual([e["id"] for e in got], [1, 2, 3])
            self.assertTrue(all(e["desk"] == "d1" for e in got))
            self.assertTrue(theirs.empty())
        asyncio.run(run())

    def test_the_runner_hears_what_may_be_work(self):
        """A message, a wake request or a reminder: the Runner looks for work at
        once instead of on its next poll. Anything else is not its business."""
        async def run():
            runner = event_stream.subscribe_wakes()
            try:
                conn = FakeConn()
                for i, t in enumerate(["message.inbound", "agent.turn_completed",
                                       "agent.wake_requested", "auth.permission_granted",
                                       "reminder.sent"]):
                    event_stream._deliver(conn, json.dumps({"id": i, "type": t, "entity_type": "message"}))
                got = [runner.get_nowait()["type"] for _ in range(runner.qsize())]
                self.assertEqual(got, ["message.inbound", "agent.wake_requested", "reminder.sent"])
            finally:
                event_stream.unsubscribe_wakes(runner)
        asyncio.run(run())


    def test_a_reader_that_missed_events_is_told_to_read_everything(self):
        """A full queue used to drop the event in silence: the page's socket
        stayed healthy and it never learned that a chat had stopped working
        (planner task 587). The stream is now marked lagged, and its handler
        ends it so the page reconnects and reads everything once."""
        async def run():
            q = event_stream.subscribe(1, 7)
            conn = FakeConn()
            for i in range(q.maxsize + 1):
                event_stream._deliver(conn, json.dumps({"id": i, "type": "agent.turn_started",
                                                       "entity_type": "desk", "entity_id": "d1"}))
            self.assertTrue(event_stream.lagged(q))
            self.assertFalse(event_stream.lagged(q))     # told once
        asyncio.run(run())

    def test_a_reconnected_listener_makes_every_reader_read_everything(self):
        """Events written while the listener was reconnecting are gone for
        good; every open stream is told so, full queue or not."""
        async def run():
            a, b = event_stream.subscribe(1, 7), event_stream.subscribe(1, 8)
            event_stream._reconnected()
            self.assertTrue(event_stream.lagged(a) and event_stream.lagged(b))
            self.assertEqual(a.get_nowait(), event_stream.RESYNC)   # wakes a waiting reader
        asyncio.run(run())

    def test_the_listener_tells_readers_after_a_reconnect_only(self):
        src = Path(event_stream.__file__).read_text(encoding="utf-8")
        loop = src[src.index("async def listen_loop"):]
        self.assertIn("_reconnected()", loop)

    def test_the_stream_ends_for_a_lagged_reader(self):
        """routes/events._sse closes the response when its queue lagged."""
        import routes.events as events

        class Req:
            async def is_disconnected(self): return False

        async def run():
            q = event_stream.subscribe(1, 7)
            event_stream._reconnected()
            resp = events._sse(Req(), q, lambda: event_stream.unsubscribe(1, 7, q))
            out = []
            async def drain():
                async for chunk in resp.body_iterator:
                    out.append(chunk)
            await asyncio.wait_for(drain(), 2)       # it ends instead of waiting forever
            self.assertEqual(out, [": open\n\n"])
            self.assertNotIn(7, [u for (_t, u) in event_stream._subscribers])
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()

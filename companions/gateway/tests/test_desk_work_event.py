"""A chat's "working" state changes are journalled from the one place that
owns it (planner task 587).

The Studio shows a chat as working while the gateway's process table says a
send is in flight on that chat's session, and only an event tells the page
to read that table again. brin journals agent.turn_started/turn_completed
around its own turns, but other sends on the same session (the context
handoff, 2026-11-25) journalled nothing: the page saw the chat busy, never
heard that it ended, and showed "Thinking" for 13 minutes over an idle agent.
Every send on a desk session now journals desk.work_changed on both edges,
and a maintenance send says what kind of work it is.
"""
import asyncio
import json
import sys
import unittest
from unittest.mock import patch

from request_usage_regression import cli, handoff

import turn_kinds

FAKE = r'''
import json, sys
json.loads(sys.stdin.readline())
print(json.dumps({"type": "assistant", "message": {"id": "m1", "usage": {},
      "content": [{"type": "text", "text": "ok"}]}}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "result": "ok",
      "usage": {"input_tokens": 1, "output_tokens": 1}}), flush=True)
'''


class DeskWorkEvent(unittest.IsolatedAsyncioTestCase):
    async def _send(self, sid, conversation, during=None):
        written = []

        def query(sql, params=None, **_kw):
            if "sn_core.events" in sql:
                written.append(params)

        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", FAKE,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        cli._PROCESSES[sid] = proc
        cli._SESSION_CONVERSATION[sid] = conversation
        cli._SESSION_RUNTIME[sid] = "flint-cli"
        seen = {}
        orig = cli._live_changed

        def spy(s):
            if s == sid and sid in cli._TURN_STARTED and "mid" not in seen:
                seen["mid"] = cli.get_turn_activity(sid)
            orig(s)
        try:
            with patch.object(cli.db, "query", query), patch.object(cli, "_live_changed", spy):
                if during:
                    with during(sid):
                        await asyncio.wait_for(cli.FlintCliBackend().send(sid, [], "go"), 5)
                else:
                    await asyncio.wait_for(cli.FlintCliBackend().send(sid, [], "go"), 5)
        finally:
            if proc.returncode is None:
                proc.terminate()
            await proc.wait()
            for table in (cli._PROCESSES, cli._SESSION_CONVERSATION, cli._SESSION_RUNTIME,
                          cli._TURN_TEXT, cli._TURN_STEERS):
                table.pop(sid, None)
        return written, seen.get("mid")

    async def test_every_send_on_a_desk_session_journals_both_edges(self):
        written, _ = await self._send("s-desk", "milo:desk:d-587")
        flips = [json.loads(p[-1]) for p in written if p and "d-587" in str(p)]
        self.assertEqual([f["in_progress"] for f in flips], [True, False])
        self.assertTrue(all(f["agent"] == "milo" for f in flips))

    async def test_a_send_outside_a_chat_journals_nothing(self):
        written, _ = await self._send("s-run", "milo:runner-milo-12-1")
        self.assertEqual(written, [])

    async def test_a_maintenance_send_says_what_it_is(self):
        written, mid = await self._send("s-ho", "milo:desk:d-ho",
                                        during=lambda sid: turn_kinds.kind(sid, "compacting"))
        self.assertEqual(mid["kind"], "compacting")
        self.assertEqual(json.loads(written[0][-1])["kind"], "compacting")
        self.assertIsNone(turn_kinds.kind_of("s-ho"))       # cleared after the send

    async def test_an_ordinary_turn_is_a_turn(self):
        _, mid = await self._send("s-plain", "milo:desk:d-plain")
        self.assertEqual(mid["kind"], "turn")

    def test_a_session_that_learns_its_chat_mid_send_journals_the_start(self):
        """A session respawned inside send() (after a runtime restart, every
        one) learns its conversation at spawn, after the start edge was due:
        found live 2026-11-25, the first turn journalled only its end."""
        written = []
        sid = "s-respawn"
        cli._TURN_STARTED[sid] = 0.0
        try:
            with patch.object(cli.db, "query",
                              lambda sql, params=None, **_k: written.append(params) if "sn_core.events" in sql else None):
                cli._bind_conversation(sid, "milo:desk:d-re")
                cli._bind_conversation(sid, "milo:desk:d-re")     # the same again: nothing new
        finally:
            cli._TURN_STARTED.pop(sid, None)
            cli._SESSION_CONVERSATION.pop(sid, None)
        flips = [json.loads(p[-1]) for p in written]
        self.assertEqual([f["in_progress"] for f in flips], [True])

    def test_a_session_bound_outside_a_send_journals_nothing(self):
        written = []
        with patch.object(cli.db, "query",
                          lambda sql, params=None, **_k: written.append(params) if "sn_core.events" in sql else None):
            cli._bind_conversation("s-idle", "milo:desk:d-idle")
        cli._SESSION_CONVERSATION.pop("s-idle", None)
        self.assertEqual(written, [])

    def test_the_handoff_marks_its_send_as_compacting(self):
        src = open(handoff.__file__, encoding="utf-8").read()
        body = src[src.index("async def maybe_handoff"):]
        body = body[:body.index("handoff_text =")]
        self.assertIn('turn_kinds.kind(session_id, "compacting")', body)


if __name__ == "__main__":
    unittest.main()

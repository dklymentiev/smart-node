"""A turn shows what it is doing, every few seconds (planner task 590, owner
2026-11-25: "it must keep changing, I must always see that something is
happening and what").

The chat's live line changed only when the agent called a tool: for a Claude
session the gateway read whole assistant messages, so a minute of reasoning
and writing was one static "Thinking 52s". The CLI streams partial messages
when asked (--include-partial-messages): the answer is shown as it is written,
and while the model reasons its latest reasoning line names what it is on.
"""
import asyncio
import json
import sys
import unittest
from unittest.mock import patch

from request_usage_regression import cli

FAKE = r'''
import json, sys, time
json.loads(sys.stdin.readline())
def ev(e): print(json.dumps({"type": "stream_event", "event": e}), flush=True); time.sleep(0.15)
ev({"type": "message_start"})
ev({"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}})
ev({"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "The person wants the stock.\nChecking the gin batches"}})
ev({"type": "content_block_start", "index": 1, "content_block": {"type": "text"}})
ev({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "We have "}})
ev({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "5,091 bottles."}})
print(json.dumps({"type": "assistant", "message": {"id": "m1", "usage": {},
      "content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": "We have 5,091 bottles."}]}}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "result": "We have 5,091 bottles.",
      "usage": {"input_tokens": 1, "output_tokens": 1}}), flush=True)
'''


class LiveProgress(unittest.IsolatedAsyncioTestCase):
    async def _turn(self, sid="s-live", runtime="claude-cli"):
        seen = []
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", FAKE,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        cli._PROCESSES[sid] = proc
        cli._SESSION_CONVERSATION[sid] = "milo:desk:d-live"
        cli._SESSION_RUNTIME[sid] = runtime
        orig = cli._live_changed

        def spy(s):
            if s == sid and sid in cli._TURN_STARTED:
                a = cli.get_turn_activity(sid)
                seen.append((a.get("phase"), a.get("thought"), cli._TURN_TEXT.get(sid, "")))
            orig(s)
        try:
            backend = cli.FlintCliBackend() if runtime == "flint-cli" else cli.ClaudeCliBackend()
            with patch.object(cli.db, "query", lambda *a, **k: None), \
                 patch.object(cli, "_live_changed", spy):
                resp = await asyncio.wait_for(backend.send(sid, [], "go"), 10)
        finally:
            if proc.returncode is None:
                proc.terminate()
            await proc.wait()
            for t in (cli._PROCESSES, cli._SESSION_CONVERSATION, cli._SESSION_RUNTIME,
                      cli._TURN_TEXT, cli._TURN_STEERS):
                t.pop(sid, None)
        return resp, seen

    async def test_reasoning_names_what_the_agent_is_on(self):
        _, seen = await self._turn()
        thinking = [s for s in seen if s[0] == "thinking"]
        self.assertTrue(thinking, seen)
        self.assertEqual(thinking[-1][1], "Checking the gin batches", "the latest line, not the whole")

    async def test_the_answer_is_shown_as_it_is_written(self):
        _, seen = await self._turn()
        texts = [s[2] for s in seen if s[0] == "writing"]
        self.assertIn("We have ", texts)
        self.assertEqual(texts[-1], "We have 5,091 bottles.")

    async def test_the_streamed_answer_is_not_doubled_when_the_whole_message_comes(self):
        resp, seen = await self._turn()
        self.assertEqual(resp.content, "We have 5,091 bottles.")
        self.assertEqual(seen[-1][2] if seen else "", "We have 5,091 bottles.")

    async def test_nothing_is_left_over_after_the_turn(self):
        await self._turn(sid="s-left")
        self.assertNotIn("s-left", cli._TURN_THOUGHT)
        self.assertNotIn("s-left", cli._TURN_PHASE)

    def test_a_claude_session_asks_the_cli_for_partial_messages(self):
        src = open(cli.__file__, encoding="utf-8").read()
        at = src.index('"--output-format", "stream-json",')
        self.assertIn('"--include-partial-messages"', src[at:at + 600])
        self.assertIn("if not is_flint", src[at:at + 600])

    def test_reasoning_kept_hidden_is_named_by_the_step_it_follows(self):
        """Opus streams thinking as an empty text and a signature (seen live
        2026-11-25): the line names the last step instead of going blank."""
        sid = "s-hidden"
        cli._TURN_STARTED[sid] = 0.0
        try:
            cli._push_step(sid, "tool", "mcp__warehouse__bottles_instock: gin")
            cli._set_phase(sid, "thinking", "")
            a = cli.get_turn_activity(sid)
            self.assertEqual((a["phase"], a["thought"], a["after"]),
                             ("thinking", "", "mcp__warehouse__bottles_instock: gin"))
        finally:
            for t in (cli._TURN_STARTED, cli._TURN_PHASE, cli._TURN_THOUGHT, cli._TURN_STEPS,
                      cli._TURN_STEP_SEQ):
                t.pop(sid, None)

    def test_a_tool_after_the_reasoning_wins_the_line(self):
        sid = "s-order"
        cli._TURN_STARTED[sid] = 0.0
        try:
            cli._set_phase(sid, "thinking", "Looking at the batches")
            cli._TURN_STATUS[sid] = {"name": "Bash", "detail": "", "ts": cli.time.monotonic() + 1}
            a = cli.get_turn_activity(sid)
            self.assertEqual((a["action"], a.get("phase")), ("Bash", None))
            cli._set_phase(sid, "writing")
            cli._TURN_PHASE[sid]["ts"] = cli.time.monotonic() + 5
            a = cli.get_turn_activity(sid)
            self.assertEqual((a["action"], a.get("phase")), (None, "writing"))
        finally:
            for t in (cli._TURN_STARTED, cli._TURN_STATUS, cli._TURN_PHASE, cli._TURN_THOUGHT):
                t.pop(sid, None)


if __name__ == "__main__":
    unittest.main()


class MaintenanceIsNotTheAnswer(unittest.IsolatedAsyncioTestCase):
    """The context handoff is a send on the same session: its text is a summary
    for the next session, never the chat's answer. Streamed, it was drawn in
    the chat as if Milo were writing it (demo, 2026-11-25)."""

    async def test_a_compacting_send_writes_nothing_into_the_chat(self):
        import turn_kinds
        sid = "s-compact"
        seen = []
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", FAKE,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        cli._PROCESSES[sid] = proc
        cli._SESSION_CONVERSATION[sid] = "milo:desk:d-live"
        cli._SESSION_RUNTIME[sid] = "claude-cli"
        orig = cli._live_changed

        def spy(s):
            if s == sid and sid in cli._TURN_STARTED:
                seen.append(cli._TURN_TEXT.get(sid, ""))
            orig(s)
        try:
            with patch.object(cli.db, "query", lambda *a, **k: None), \
                 patch.object(cli, "_live_changed", spy), turn_kinds.kind(sid, "compacting"):
                resp = await asyncio.wait_for(cli.ClaudeCliBackend().send(sid, [], "summarize"), 10)
        finally:
            if proc.returncode is None:
                proc.terminate()
            await proc.wait()
            for t in (cli._PROCESSES, cli._SESSION_CONVERSATION, cli._SESSION_RUNTIME,
                      cli._TURN_TEXT, cli._TURN_STEERS):
                t.pop(sid, None)
        self.assertEqual(resp.content, "We have 5,091 bottles.", "the handoff still gets its text")
        self.assertTrue(all(t == "" for t in seen), seen)


FLINT = r'''
import json, sys, time
json.loads(sys.stdin.readline())
print(json.dumps({"type": "text_delta", "delta": "Summary for the "}), flush=True); time.sleep(0.15)
print(json.dumps({"type": "text_delta", "delta": "next session."}), flush=True); time.sleep(0.15)
print(json.dumps({"type": "assistant", "message": {"id": "m1", "usage": {},
      "content": [{"type": "text", "text": "Summary for the next session."}]}}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "result": "Summary for the next session.",
      "usage": {"input_tokens": 1, "output_tokens": 1}}), flush=True)
'''


class FlintMaintenanceIsNotTheAnswer(unittest.IsolatedAsyncioTestCase):
    """The live text was built in three places, and flint's streamed deltas did
    not skip a compacting send: its handoff summary was drawn in the chat
    (code review, 2026-11-27). One helper adds to the live text, for all."""

    async def test_a_flint_compacting_send_writes_nothing_into_the_chat(self):
        import turn_kinds
        sid = "s-compact-flint"
        seen = []
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", FLINT,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        cli._PROCESSES[sid] = proc
        cli._SESSION_CONVERSATION[sid] = "milo:desk:d-live"
        cli._SESSION_RUNTIME[sid] = "flint-cli"
        orig = cli._live_changed

        def spy(s):
            if s == sid and sid in cli._TURN_STARTED:
                seen.append(cli._TURN_TEXT.get(sid, ""))
            orig(s)
        try:
            with patch.object(cli.db, "query", lambda *a, **k: None), \
                 patch.object(cli, "_live_changed", spy), turn_kinds.kind(sid, "compacting"):
                await asyncio.wait_for(cli.FlintCliBackend().send(sid, [], "summarize"), 10)
        finally:
            if proc.returncode is None:
                proc.terminate()
            await proc.wait()
            for t in (cli._PROCESSES, cli._SESSION_CONVERSATION, cli._SESSION_RUNTIME,
                      cli._TURN_TEXT, cli._TURN_STEERS):
                t.pop(sid, None)
        self.assertTrue(all(t == "" for t in seen), seen)


class OneTurnViewToForget(unittest.TestCase):
    """A turn's live state was dropped from four hand-written lists, and the one
    for a process that is gone missed the phase and the reasoning line (code
    review, 2026-11-27). One list, used everywhere."""

    def test_a_process_forgotten_leaves_no_live_turn_behind(self):
        sid = "s-forget"
        for table in cli._LIVE_TURN_TABLES:
            table[sid] = 1
        cli._forget_process(sid)
        self.assertEqual([t for t in cli._LIVE_TURN_TABLES if sid in t], [])

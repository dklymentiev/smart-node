"""brin's watch over a turn that outlived the sync window (202).

D1 (docs/chat-contract.md): a message queued behind a context handoff was dropped by
the gateway after brin had its 202, and nobody sent it again. The watcher now
reads the gateway's undelivered list: it sends the message again once, and
says "not delivered" when that fails too. Never silence.
"""
import asyncio
import time
import unittest

from core.turn_watch import watch_turn

DESK = "d-1"


def run(states, resend_ok=True):
    feed = list(states)
    sent = []

    async def read():
        return feed.pop(0) if feed else {"desks": [], "undelivered": []}

    async def resend():
        sent.append(1)
        return resend_ok

    async def nap(_s):
        return None

    out = asyncio.run(watch_turn(DESK, 77, read, resend, until=time.monotonic() + 60, sleep=nap))
    return out, len(sent)


class WatchTurn(unittest.TestCase):
    def test_a_turn_that_ends_is_ended(self):
        self.assertEqual(run([{"desks": [{"desk_id": DESK}]}, {"desks": []}]), ("ended", 0))

    def test_an_undelivered_message_is_sent_again_once(self):
        out = run([{"desks": [], "undelivered": [77]},
                   {"desks": [{"desk_id": DESK}], "undelivered": []},
                   {"desks": [], "undelivered": []}])
        self.assertEqual(out, ("resent", 1))

    def test_a_second_loss_is_not_delivered(self):
        out = run([{"desks": [], "undelivered": [77]}, {"desks": [], "undelivered": [77]}])
        self.assertEqual(out, ("not-delivered", 1))

    def test_a_failed_resend_is_not_delivered(self):
        self.assertEqual(run([{"desks": [], "undelivered": [77]}], resend_ok=False), ("not-delivered", 1))

    def test_another_message_lost_is_not_ours(self):
        self.assertEqual(run([{"desks": [], "undelivered": [12]}]), ("ended", 0))


if __name__ == "__main__":
    unittest.main()

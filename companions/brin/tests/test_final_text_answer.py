"""A wake's final text is its answer to the message it was woken for.

On a chat or email turn the final text has always been the answer; on a wake it
was thrown away. An agent asked to report back that wrote its report in plain
text left the person with nothing, also when it closed the message itself and
wrote "Delivered" (2026-10-31). What the text is and whose is core-api's to say
(core-api tests/test_waits_for.py); here, what the Runner sends it.
"""

import asyncio
import os

os.environ.setdefault("SN_CORE_API_URL", "http://core-api.test")
os.environ.setdefault("AI_GATEWAY_URL", "http://gateway.test")
os.environ.setdefault("BRIN_API_KEY", "test")
os.environ.setdefault("SN_SERVICE_AUTH_SECRET", "test-proof")

import runner  # noqa: E402


class Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


class Client:
    def __init__(self, rows=()):
        self.rows, self.posts = list(rows), []

    async def get(self, url, **kw):
        return Resp(200, {"conversation": self.rows, "new_message_ids": [r["id"] for r in self.rows]})

    async def post(self, url, **kw):
        self.posts.append((url.rsplit("/", 1)[-1], kw["json"]))
        return Resp(200, {"ok": True})


def row(mid, status="new", **meta):
    return {"id": mid, "direction": "inbound", "status": status, "metadata": meta}


def run(before, answer):
    c = Client()
    asyncio.run(runner._answer_with_final_text(c, "bo", before, answer))
    return c.posts


class Seen(Client):
    """core-api takes an agent's name from a service only with the proof; a bare
    Remote-User is refused (403), and every read and write here silently did nothing."""
    def __init__(self, rows=()):
        super().__init__(rows)
        self.headers = []

    async def get(self, url, **kw):
        self.headers.append(kw["headers"])
        return await super().get(url, **kw)

    async def post(self, url, **kw):
        self.headers.append(kw["headers"])
        return await super().post(url, **kw)


def test_every_call_as_the_agent_carries_the_proof():
    c = Seen([row(7, needs_reply=True)])
    asyncio.run(runner._inbox_state(c, "bo"))
    asyncio.run(runner._waking_sender(c, "bo"))
    asyncio.run(runner._dismiss(c, "bo", 7))
    asyncio.run(runner._answer_with_final_text(c, "bo", {7}, "Done."))
    assert len(c.headers) == 4
    assert all(h["X-SN-Service-Auth"] and h["X-SN-On-Behalf-Of"] == "bo" for h in c.headers)


def test_the_text_goes_to_core_api_with_everything_the_wake_was_given():
    assert run({7, 9}, " Done. ") == [("final-text", {"message_ids": [7, 9], "body": "Done."})]


def test_a_wake_given_nothing_sends_nothing():
    assert run(set(), "Noted.") == []


def test_silence_is_told_to_core_api_which_closes_the_requests():
    assert run({7}, "[no_reply].") == [("final-text", {"message_ids": [7], "body": "[no_reply]."})]


def test_an_empty_turn_is_told_too():
    """What waits for a colleague goes on waiting."""
    assert run({7}, "  ") == [("final-text", {"message_ids": [7], "body": ""})]


def test_a_failed_send_does_not_break_the_wake(monkeypatch):
    monkeypatch.setattr(runner, "FINAL_TEXT_PAUSE", 0)

    class Broken(Client):
        async def post(self, url, **kw):
            raise OSError("down")
    assert asyncio.run(runner._answer_with_final_text(Broken(), "bo", {7}, "Done.")) is False


def test_a_budget_warning_is_an_event_too(monkeypatch):
    class Budget(Client):
        async def get(self, url, **kw):
            return Resp(200, {"warnings": [{"period": "monthly", "limit_usd": 10, "current_spend_usd": 9}]})

    async def quiet(text):
        pass
    monkeypatch.setattr(runner, "_brin_notify", quiet)
    c = Budget()
    asyncio.run(runner._check_budget_warnings(c))
    (posted,) = [j for u, j in c.posts if u == "events"]
    assert posted["event_type"] == "budget.warning" and "monthly" in posted["payload"]["text"]
    assert posted["payload"]["period"] == "monthly"


class Flaky(Client):
    """core-api fails to take the last text the first `times` times."""
    def __init__(self, times, rows=()):
        super().__init__(rows)
        self.times = times

    async def post(self, url, **kw):
        got = await super().post(url, **kw)
        if url.endswith("/final-text") and self.times:
            self.times -= 1
            return Resp(500, {})
        if url.endswith("/api/message"):
            return Resp(200, {"content": "You get 10%.", "final_answer": "You get 10%."})
        return got


def _wake(monkeypatch, client):
    async def nothing(*a, **kw):
        return None

    monkeypatch.setattr(runner, "_http", lambda: client)
    monkeypatch.setattr(runner, "refresh_turn_ceiling", nothing)
    monkeypatch.setattr(runner, "_check_budget_warnings", nothing)
    monkeypatch.setattr(runner, "FINAL_TEXT_PAUSE", 0)
    monkeypatch.setattr("core.turn_budget._last_ceiling", 1800.0)

    async def claimed(*a, **kw):
        return True

    monkeypatch.setattr(runner, "_claim", claimed)
    asyncio.run(runner._launch("bo", "runner-bo-1", "wake", None, handed=[7]))
    return [name for name, _ in client.posts], client


def test_an_answer_core_api_did_not_take_is_sent_again(monkeypatch):
    names, _ = _wake(monkeypatch, Flaky(1, [row(7)]))
    assert names.count("final-text") == 2 and "dismiss" in names


def test_a_message_is_not_closed_when_its_answer_was_not_taken(monkeypatch):
    """One 500 lost the answer to a person's letter and closed the letter."""
    names, _ = _wake(monkeypatch, Flaky(99, [row(7)]))
    assert "dismiss" not in names


def test_a_wake_is_waited_for_to_its_end(monkeypatch):
    """The gateway says "still working" after 285 seconds unless it is asked to wait, and nobody came back for the
    text: the answer of a longer wake was lost and its question worked again."""
    _, client = _wake(monkeypatch, Flaky(0, [row(7)]))
    sent = next(body for name, body in client.posts if name == "message")
    assert sent["wait_seconds"] == 1800.0


def test_the_question_of_another_colleague_is_not_closed_unread(monkeypatch):
    """Two colleagues ask, the wake is given one question; the other was closed with it, unseen,
    and its sender told that there is no answer."""
    _, client = _wake(monkeypatch, Flaky(0, [row(7), row(8)]))
    assert [body["message_id"] for name, body in client.posts if name == "dismiss"] == [7]


def test_a_refused_claim_is_not_tried_again_at_once(monkeypatch):
    """It set the loop going again: 558 tries in 3 seconds."""
    async def refused(*a, **kw):
        return False

    async def go():
        monkeypatch.setattr(runner, "_http", lambda: None)
        monkeypatch.setattr(runner, "_claim", refused)
        monkeypatch.setattr(runner, "_work", asyncio.Event())
        runner._inflight.add(("bo", "*"))
        await runner._launch("bo", "runner-bo-1", talk="*")
        return runner._work.is_set(), ("bo", "*") in runner._inflight
    assert asyncio.run(go()) == (False, False)

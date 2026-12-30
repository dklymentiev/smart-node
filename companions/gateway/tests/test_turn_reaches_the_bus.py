"""The end of a chat turn reaches the bus, whenever it comes.

sn_core.messages is the chat of record. brin wrote a desk turn to it only when
the turn ended inside the synchronous window; a turn that ran longer finished
here, in the gateway, and was never written (2026-11-25: 47 of 303 turns in 30
days, the long ones). The person's message is now on the bus before the turn is
sent, and the gateway, which owns the turn to its end, writes the answer to that
message when the turn ends: completed, stopped or errored, however long it ran.

The session lookup, the turn and the core-api call are replaced, so nothing is
written. Needs the gateway environment (the modules read it at import).
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sessions_v2_routes as routes  # noqa: E402

RECORD = {"answering": 55, "desk": "d-590", "agent": "milo"}
_TAKEN = []   # the last run: the steps already done when the message was marked read


def _run(turn, record=RECORD, retire=False, taken_as=None):
    """Run one turn; return (what the caller got, the writes to the bus, the order of steps)."""
    writes, steps = [], []

    async def post(body):
        steps.append("recorded")
        writes.append(body)
        return taken_as or {"ok": True}

    async def handoff(*a, **k):
        steps.append("handoff")

    saved = (routes._post_record_webchat, routes.session_service.get_session,
             routes.session_service.get_history, routes.context_handoff.content_for_first_turn,
             routes._complete_turn_async, routes.context_handoff.maybe_handoff,
             routes.context_handoff.emit_event, routes.session_service.discard_message)
    saved_taken = routes._report_taken
    _TAKEN.clear()

    async def taken(rec):
        _TAKEN.append(list(steps))
    routes._report_taken = taken
    routes._post_record_webchat = post
    routes.session_service.get_session = lambda sid: {
        "status": "completed" if retire else "active", "model": "flint-cli/stub",
        "metadata": {"conversation": "milo:desk:d-590"}}
    routes.session_service.get_history = lambda sid: []
    routes.context_handoff.content_for_first_turn = lambda history, content: content
    routes._complete_turn_async = turn
    routes.context_handoff.maybe_handoff = handoff
    routes.context_handoff.emit_event = lambda *a, **k: 1
    routes.session_service.discard_message = lambda *a, **k: None

    async def go():
        future = asyncio.get_running_loop().create_future()
        try:
            await routes._run_queued_turn_async("sess-590", object(), "hi", 1, future,
                                                None, record)
        except Exception:  # noqa: BLE001 -- the caller's future carries it
            pass
        return future.exception() if future.exception() else future.result()

    try:
        got = asyncio.run(go())
    finally:
        (routes._post_record_webchat, routes.session_service.get_session,
         routes.session_service.get_history, routes.context_handoff.content_for_first_turn,
         routes._complete_turn_async, routes.context_handoff.maybe_handoff,
         routes.context_handoff.emit_event, routes.session_service.discard_message) = saved
        routes._report_taken = saved_taken
    return got, writes, steps


def _answer(content, outcome="ok"):
    async def turn(*a, **k):
        return {"response": {"role": "assistant", "content": content, "usage": {}},
                "stopped": outcome == "stopped", "stopped_by": "owner" if outcome == "stopped" else None,
                "failed": None, "outcome": outcome}
    return turn


def test_a_completed_turn_writes_its_answer_to_the_persons_message():
    _, writes, steps = _run(_answer("here it is"))
    assert len(writes) == 1
    body = writes[0]
    assert body["answering"] == 55 and body["turn_state"] == "completed"
    assert body["session_id"] == "d-590" and body["agent"] == "milo"
    assert body["turns"] == [{"role": "assistant", "text": "here it is"}]
    # the answer is the person's whose message it answers: no identity to invent
    # (code review pass 3: the gateway sent "owner" for everyone)
    assert "identity" not in body


def test_the_answer_is_on_the_bus_before_the_maintenance_after_it():
    """The handoff runs after the answer, and can take minutes: the chat of
    record must not wait for it."""
    _, _, steps = _run(_answer("now"))
    assert steps == ["recorded", "handoff"]


def test_who_asked_over_the_api_does_not_get_the_agent_s_report():
    """core-api says whether the last text is the answer. The chat did not show
    "Waiting for Alex's reply", and a page that reads the turn's response did."""
    got, writes, _ = _run(_answer("Waiting for Alex's reply."), taken_as={"ok": True, "report": True})
    assert writes[0]["turns"][0]["text"] == "Waiting for Alex's reply.", "it stays on record"
    assert (got["response"]["content"], got["response"]["final_answer"]) == ("", "")
    got, _, _ = _run(_answer("Ten percent."), taken_as={"ok": True, "report": False})
    assert got["response"]["content"] == "Ten percent."


def test_a_stopped_turn_says_so_with_what_there_was():
    _, writes, _ = _run(_answer("half of it", outcome="stopped"))
    assert writes[0]["turn_state"] == "stopped"
    assert writes[0]["turns"][0]["text"] == "half of it"


def test_a_turn_that_died_is_a_failure_with_its_reason_and_no_words():
    """What the person reads is core-api's, by the code (lib/turn_failures.py)."""
    async def dying(*a, **k):
        raise RuntimeError("provider silent at /opt/secret/path")
    got, writes, _ = _run(dying)
    assert isinstance(got, RuntimeError)
    assert writes[0]["turn_state"] == "errored"
    assert writes[0]["turns"][0]["text"] == ""
    assert writes[0]["failure"]["code"] == "failed" and "provider silent" in writes[0]["failure"]["reason"]


def test_a_turn_with_no_message_on_the_bus_writes_nothing():
    _, writes, _ = _run(_answer("x"), record=None)
    assert writes == []


def test_a_turn_handed_to_a_clean_session_writes_nothing_here():
    """brin sends the same text to a clean session, with the same message id;
    that turn writes the answer."""
    _, writes, _ = _run(_answer("x"), retire=True)
    assert writes == []


def test_the_record_is_read_from_the_request_for_a_chat_session_only():
    req = routes.SendMessageRequest(role="user", content="hi", bus_message_id=55)
    chat = {"metadata": {"conversation": "milo:desk:d-590"}}
    assert routes._turn_record(req, chat) == RECORD
    assert routes._turn_record(req, {"metadata": {"conversation": "milo:runner-milo-1-1"}}) is None
    assert routes._turn_record(routes.SendMessageRequest(role="user", content="hi"), chat) is None


def test_the_end_is_written_as_the_gateway_itself():
    """core-api admits the gateway's own calls by the service credential; the
    owner-notice proof is for owner notices only (found live 2026-11-25: 403)."""
    seen = {}

    class Response:
        status_code = 200
        text = ""

        def json(self):
            return {"ok": True}

    class Client:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            pass

        async def post(self, url, headers=None, json=None):
            seen.update(headers or {})
            return Response()

    import httpx
    saved = httpx.AsyncClient, os.environ.get("SN_SERVICE_AUTH_SECRET"), routes._CORE_API_URL
    httpx.AsyncClient = Client
    os.environ["SN_SERVICE_AUTH_SECRET"] = "service-cred"
    routes._CORE_API_URL = "http://core-api.test"
    try:
        assert asyncio.run(routes._post_record_webchat({"x": 1})) == {"ok": True}
    finally:
        httpx.AsyncClient = saved[0]
        routes._CORE_API_URL = saved[2]
        if saved[1] is None:
            os.environ.pop("SN_SERVICE_AUTH_SECRET", None)
        else:
            os.environ["SN_SERVICE_AUTH_SECRET"] = saved[1]
    assert seen == {"X-SN-Service": "gateway", "X-SN-Service-Auth": "service-cred"}


def test_the_end_brings_the_names_of_the_tools_the_turn_used():
    async def turn(*a, **k):
        return {"response": {"role": "assistant", "content": "checked", "usage": {},
                             "tool_calls": [{"name": "inventory_read", "id": "t1"},
                                            {"name": "mesh_search", "id": "t2"}]},
                "stopped": False, "stopped_by": None, "failed": None, "outcome": "ok"}
    _, writes, _ = _run(turn)
    assert writes[0]["tools"] == ["inventory_read", "mesh_search"]


def test_a_queued_turn_is_listed_with_its_message_on_the_bus():
    """The chat's rows carry bus ids now; "Cancel queued" finds its row by it."""
    import uuid as _uuid
    key = ("d-590", str(_uuid.uuid4()))
    routes._PENDING_TURNS[key] = {"desk_id": "d-590", "client_turn_id": key[1],
                                  "session_id": "sess-q", "message_id": 9, "bus_message_id": 77,
                                  "agent": "milo", "state": "queued", "counted": True}
    try:
        items = [{"desk_id": "d-590", "session_id": "sess-q"}]
        routes._describe_queued(items)
        assert items[0]["queued_turns"] == [
            {"client_turn_id": key[1], "message_id": 9, "bus_message_id": 77}]
    finally:
        routes._PENDING_TURNS.pop(key, None)


def test_a_queued_turn_taken_back_says_so_on_the_bus_by_the_gateway():
    """brin wrote "cancelled" only while its own request still waited; a message
    taken back after that (brin had its 202) was left with no end on the bus
    (code review, 2026-11-27). The gateway, which owns the turn, writes it."""
    import uuid as _uuid
    writes = []

    async def post(body):
        writes.append(body)
        return {"ok": True}

    desk = str(_uuid.uuid4())
    key = (desk, str(_uuid.uuid4()))

    async def go():
        loop = asyncio.get_running_loop()
        task = loop.create_task(asyncio.sleep(3600))
        routes._PENDING_TURNS[key] = {
            "desk_id": desk, "client_turn_id": key[1], "session_id": "sess-c",
            "message_id": 9, "bus_message_id": 55, "agent": "milo", "state": "queued",
            "counted": False, "future": loop.create_future(), "task": task, "record": RECORD}
        out = await routes.cancel_queued_desk_turn(
            routes.CancelQueuedRequest(desk_id=desk, client_turn_id=key[1]))
        await asyncio.sleep(0)   # the end is written beside the answer, not before it
        await asyncio.sleep(0)
        return out

    saved = (routes._post_record_webchat, routes.session_service.discard_message)
    routes._post_record_webchat = post
    routes.session_service.discard_message = lambda *a, **k: None
    try:
        assert asyncio.run(go()) == {"status": "cancelled"}
    finally:
        routes._post_record_webchat, routes.session_service.discard_message = saved
        routes._PENDING_TURNS.pop(key, None)
    assert [(w["answering"], w["turn_state"]) for w in writes] == [(55, "cancelled")]
    assert writes[0]["turns"] == [{"role": "assistant", "text": routes._CANCELLED_TURN_LINE}]


def test_with_no_core_api_address_the_end_is_not_tried_and_says_so():
    """An empty CORE_API_URL turned every write into a relative URL and three
    failed attempts with sleeps between, under the session's turn lock; the
    other writer here checks it first (code review, 2026-11-27)."""
    saved = routes._CORE_API_URL
    routes._CORE_API_URL = ""
    try:
        assert asyncio.run(routes._post_record_webchat({"turns": []})) is None
    finally:
        routes._CORE_API_URL = saved


def test_no_pause_after_the_last_attempt():
    src = __import__("inspect").getsource(routes._post_record_webchat)
    assert "if attempt < _RECORD_ATTEMPTS - 1:" in src


def test_one_reading_of_a_chat_conversation():
    """"<agent>:desk:<id>" was read by two rules here (rsplit on "desk:" and
    split on ":desk:"), which disagree on a bare "desk:<id>" (code review,
    2026-11-27). _chat_of is the one reading."""
    assert routes._chat_of("milo:desk:d-1") == ("milo", "d-1")
    assert routes._chat_of("desk:d-1") == (None, "d-1")
    assert routes._chat_of("runner-milo-1-2") == (None, None)
    assert routes._chat_of("milo:desk:") == (None, None)
    src = __import__("inspect").getsource(routes)
    assert 'split(":desk:"' not in src and 'rsplit("desk:"' not in src


def test_a_turn_that_died_is_on_the_bus_before_the_caller_hears_of_it():
    """brin writes its own line for a failure it is told of, and core-api keeps
    the first end written: the gateway published the failure first and wrote
    after, so the line on the bus was whichever won (code review, 2026-11-27).
    The gateway, which ran the turn, writes first."""
    seen = []

    async def post(body):
        seen.append(fut.done())
        return {"ok": True}

    async def turn(*a, **k):
        raise RuntimeError("the model process died")

    saved = (routes._post_record_webchat, routes.session_service.get_session,
             routes.session_service.get_history, routes.context_handoff.content_for_first_turn,
             routes._complete_turn_async, routes._record_turn_failure)
    routes._post_record_webchat = post
    routes.session_service.get_session = lambda sid: {
        "status": "active", "model": "flint-cli/stub",
        "metadata": {"conversation": "milo:desk:d-590"}}
    routes.session_service.get_history = lambda sid: []
    routes.context_handoff.content_for_first_turn = lambda history, content: content
    routes._complete_turn_async = turn
    routes._record_turn_failure = lambda *a, **k: None
    fut = None

    async def go():
        nonlocal fut
        fut = asyncio.get_running_loop().create_future()
        try:
            await routes._run_queued_turn_async("sess-died", object(), "hi", 1, fut, None, RECORD)
        except Exception:  # noqa: BLE001
            pass
        fut.exception()

    try:
        asyncio.run(go())
    finally:
        (routes._post_record_webchat, routes.session_service.get_session,
         routes.session_service.get_history, routes.context_handoff.content_for_first_turn,
         routes._complete_turn_async, routes._record_turn_failure) = saved
    assert seen == [False], "written before the failure was published"


def test_a_completed_turn_with_no_words_is_not_written_as_an_error():
    """D2 (docs/chat-contract.md): any empty text became "This turn ended with an
    error...", a turn that answered through its tools and a stop before any
    word included. The error line is for an errored turn only."""
    _, writes, _ = _run(_answer(""))
    assert writes[0]["turn_state"] == "completed"
    assert writes[0]["turns"][0]["text"] == ""


def test_a_stop_before_any_word_is_written_as_a_stop_not_an_error():
    _, writes, _ = _run(_answer("", outcome="stopped"))
    assert writes[0]["turn_state"] == "stopped"
    assert writes[0]["turns"][0]["text"] == ""


def test_the_message_is_read_before_the_turn_runs_and_its_answer_is_written():
    marked_when_the_turn_ran = []

    async def turn(*a, **k):
        marked_when_the_turn_ran.append(len(_TAKEN))
        return await _answer("here it is")()
    _run(turn)
    assert marked_when_the_turn_ran == [1]
    assert _TAKEN == [[]]


def test_a_message_dropped_with_its_retired_session_was_not_read():
    _run(_answer("never"), retire=True)
    assert _TAKEN == []


def test_a_message_waiting_behind_a_running_turn_is_not_read_until_its_turn():
    order = []
    saved = (routes._post_record_webchat, routes.session_service.get_session,
             routes.session_service.get_history, routes.context_handoff.content_for_first_turn,
             routes._complete_turn_async, routes.context_handoff.maybe_handoff, routes._report_taken)

    async def post(body):
        order.append(("answered", body["answering"]))
        return {"ok": True}

    async def handoff(*a, **k):
        return None

    async def go():
        first_may_end = asyncio.Event()

        async def turn(session_id, sess, backend, history, content, user_msg_id):
            if content == "one":
                await first_may_end.wait()
            return await _answer(content)()
        routes._complete_turn_async = turn
        loop = asyncio.get_running_loop()
        tasks = [asyncio.create_task(routes._run_queued_turn_async(
            "sess-q", object(), text, n, loop.create_future(), None, dict(RECORD, answering=n)))
            for n, text in ((1, "one"), (2, "two"))]
        await asyncio.sleep(0.05)
        while_waiting = list(order)
        first_may_end.set()
        await asyncio.gather(*tasks)
        return while_waiting

    routes._post_record_webchat = post
    routes.session_service.get_session = lambda sid: {
        "status": "active", "model": "flint-cli/stub", "metadata": {"conversation": "milo:desk:d-590"}}
    routes.session_service.get_history = lambda sid: []
    routes.context_handoff.content_for_first_turn = lambda history, content: content
    routes.context_handoff.maybe_handoff = handoff
    async def taken(rec):
        order.append(("read", rec["answering"]))
    routes._report_taken = taken
    try:
        while_waiting = asyncio.run(go())
    finally:
        (routes._post_record_webchat, routes.session_service.get_session,
         routes.session_service.get_history, routes.context_handoff.content_for_first_turn,
         routes._complete_turn_async, routes.context_handoff.maybe_handoff, routes._report_taken) = saved
    assert while_waiting == [("read", 1)]
    assert order == [("read", 1), ("answered", 1), ("read", 2), ("answered", 2)]


def test_the_gateway_reports_the_read_to_core_api_and_writes_nothing_itself():
    sent = []

    class Client:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            sent.append((url, json))
            return type("R", (), {"status_code": 200, "text": ""})()

    import httpx
    import core_api_proof
    saved = (httpx.AsyncClient, routes._CORE_API_URL, core_api_proof.service_headers)
    httpx.AsyncClient, routes._CORE_API_URL = Client, "http://core"
    core_api_proof.service_headers = lambda: {}
    try:
        asyncio.run(routes._report_taken(RECORD))
    finally:
        httpx.AsyncClient, routes._CORE_API_URL, core_api_proof.service_headers = saved
    assert sent == [("http://core/api/messages/record-read", {"answering": 55, "agent": "milo"})]


def test_a_lost_read_report_does_not_stop_the_turn():
    class Down:
        def __init__(self, timeout):
            raise OSError("core-api down")

    import httpx
    saved = (httpx.AsyncClient, routes._CORE_API_URL)
    httpx.AsyncClient, routes._CORE_API_URL = Down, "http://core"
    try:
        asyncio.run(routes._report_taken(RECORD))   # does not raise
    finally:
        httpx.AsyncClient, routes._CORE_API_URL = saved

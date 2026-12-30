"""A room of guests is not one caller. Every guest web chat reaches the gateway from brin on
one loopback address; with a bucket per IP the whole room shared one bucket and most replies at 30+
guests were refused. An internal caller is now keyed per session, so one busy conversation cannot
starve the others, while a runaway conversation is still limited in its own bucket."""
import rate_limiter as rl


def test_internal_session_paths_get_their_own_bucket():
    a = rl.bucket_key("127.0.0.1", "/api/v1/sessions/aaa/messages")
    b = rl.bucket_key("127.0.0.1", "/api/v1/sessions/bbb/messages")
    assert a != b
    assert a.startswith("127.0.0.1")   # the tier is still read from the key


def test_session_create_and_external_callers_stay_per_ip():
    assert rl.bucket_key("127.0.0.1", "/api/v1/sessions/v2") == "127.0.0.1"
    assert rl.bucket_key("127.0.0.1", "/api/v1/chat") == "127.0.0.1"
    # an outside address is never split by a path it chooses
    assert rl.bucket_key("203.0.113.5", "/api/v1/sessions/aaa/messages") == "203.0.113.5"


def test_a_full_room_is_not_refused_by_one_shared_bucket():
    lim = rl.RateLimiter()
    # 80 guests send their first message at the same moment, each in its own conversation
    refused = sum(not lim.allow(rl.bucket_key("127.0.0.1", f"/api/v1/sessions/s{i}/messages"))
                  for i in range(80) for _ in range(3))
    assert refused == 0


def test_one_runaway_conversation_is_still_limited():
    lim = rl.RateLimiter()
    key = rl.bucket_key("127.0.0.1", "/api/v1/sessions/loop/messages")
    allowed = sum(lim.allow(key) for _ in range(rl.INTERNAL_BURST + 50))
    assert allowed <= rl.INTERNAL_BURST + 1
    # and its neighbour is untouched
    assert lim.allow(rl.bucket_key("127.0.0.1", "/api/v1/sessions/other/messages"))


def test_room_defaults_fit_fifty_guests():
    # the unkeyed internal calls of a full room (create, info, list) arrive in one burst
    assert rl.INTERNAL_BURST >= 150

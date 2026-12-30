"""Postgres connection pool. Peer auth via pg_ident map: OS user
'smart-node-core-api' -> pg user 'smartnode'. No password in config.
"""

import contextvars
import logging
import time
from contextlib import contextmanager
from types import SimpleNamespace

import psycopg2
import psycopg2.extras
from psycopg2.pool import ThreadedConnectionPool, PoolError

log = logging.getLogger("core-api.db")

DB_NAME = "smartnode"

# maxconn must comfortably exceed request concurrency: FastAPI runs sync `def`
# handlers in a ~40-thread pool, so a small pool yields "connection pool
# exhausted" 500s under bursts (the 2026-06-17 wake-storm hit this). PG
# max_connections=100 with few other consumers, so 32 is safe. getconn also
# retries briefly instead of failing instantly -> a transient spike waits.
_POOL_MAXCONN = 32
_GETCONN_RETRIES = 20
_GETCONN_DELAY = 0.1

_pool: ThreadedConnectionPool | None = None


def init_pool():
    global _pool
    if _pool is not None:
        return
    _pool = ThreadedConnectionPool(
        minconn=1,
        maxconn=_POOL_MAXCONN,
        dbname=DB_NAME,
        user="smartnode",  # pg user via pg_ident map; OS user smart-node-core-api -> smartnode
    )
    log.info("postgres pool initialised (db=%s, maxconn=%d)", DB_NAME, _POOL_MAXCONN)


def close_pool():
    global _pool
    if _pool is not None:
        _pool.closeall()
        _pool = None


def _getconn():
    """Get a pooled connection, briefly retrying on transient exhaustion instead
    of raising immediately (turns a momentary concurrency spike into a short wait)."""
    for attempt in range(_GETCONN_RETRIES):
        try:
            return _pool.getconn()
        except PoolError:
            if attempt == _GETCONN_RETRIES - 1:
                raise
            time.sleep(_GETCONN_DELAY)


# The turn this request is made in, if it is made in one: what its headers say, and the
# agent once auth.py knows who calls. One object per request, so that a value set in one of
# FastAPI's worker threads is seen by the next.
_turn: contextvars.ContextVar = contextvars.ContextVar("turn", default=None)


@contextmanager
def turn(agent=None, wake=None, conversation=None, trust=None):
    """What is read and written inside is done for this turn of an agent. A turn that names
    nothing is no turn."""
    it = SimpleNamespace(agent=agent, wake=wake or None, conversation=(conversation or "").strip() or None,
                         trust=trust or None, talks=None)
    token = _turn.set(it if it.wake or it.conversation or it.trust else None)
    try:
        yield it
    finally:
        _turn.reset(token)


class TurnOfRequest:
    """ASGI middleware: a request made by an agent's turn carries its headers. Plain ASGI,
    see DenyUndeclaredRoutes in main.py."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        said = {k: v.decode("latin-1") for k, v in scope.get("headers") or [] if k.startswith(b"x-sn-turn-")}
        with turn(wake=said.get(b"x-sn-turn-wake"), conversation=said.get(b"x-sn-turn-conversation"),
                  trust=said.get(b"x-sn-turn-trust")):
            await self.app(scope, receive, send)


def turn_is_of(agent: str) -> None:
    """auth.py: who calls is established. From here on the turn is held to its pass."""
    if _turn.get() is not None:
        _turn.get().agent = agent


def _open_turn(cur) -> None:
    """The pass of the turn (sn_core.open_turn), for this transaction. The only place where a
    turn is held to its conversation: every query of a request comes through cursor()."""
    it = _turn.get()
    if it is None or it.agent is None:
        return
    cur.execute("SELECT sn_core.open_turn(%s, %s, %s, %s) AS talks", (it.agent, it.wake, it.conversation, it.trust))
    it.talks = cur.fetchone()["talks"]
    if it.talks is not None:
        cur.execute("SET LOCAL ROLE sn_turn")


def turn_talks() -> list | None:
    """The conversations this turn is held to, known once a cursor was opened for it. None:
    it is held to none."""
    return getattr(_turn.get(), "talks", None)


def turn_named() -> tuple:
    """What the request says of its turn: part of the key of any cache, because what is read
    depends on it."""
    it = _turn.get()
    return () if it is None else (it.agent, it.wake, it.conversation, it.trust)


def begin_talk(cur, conversation: str) -> None:
    """A turn that serves no conversation yet begins one with the message it writes now."""
    if turn_talks() == []:
        _turn.get().talks = [conversation]
        cur.execute("SELECT set_config('sn.talks', %s::text[]::text, true)", ([conversation],))


@contextmanager
def as_node(cur, when: bool = True):
    """What a turn may do outside its chat, by a rule of its own: a letter to a supplier is
    not a line in the guest's chat, and who may be written to is the contact gate's to say."""
    if not when or turn_talks() is None:
        yield
        return
    cur.execute("RESET ROLE")
    yield
    cur.execute("SET LOCAL ROLE sn_turn")


def outside_the_turn(request, exc):
    """The database refused a row of another conversation: say it to the agent in words."""
    from fastapi.responses import JSONResponse
    if turn_talks() is None:
        raise exc
    return JSONResponse(status_code=403, content={"detail": "in this turn you can write only in the chat it serves"})


@contextmanager
def cursor(commit: bool = False):
    if _pool is None:
        init_pool()
    conn = _getconn()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            _open_turn(cur)
            yield cur
            if commit:
                conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _pool.putconn(conn)

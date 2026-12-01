"""D8 (docs/chat-contract.md): the chat's hot reads on sn_core.messages filter on
metadata with no index, and desk_rows built the whole chat before applying
`after`. The answer lookup and the chat-call lookups have partial indexes;
desk_rows narrows each source by `after` first and gives the same rows.
"""
import json
import uuid
from datetime import timedelta

import pytest

from disposable_pg import disposable_database


@pytest.fixture(scope="module")
def db():
    with disposable_database() as sql:
        yield sql


def _plan(sql_text, args):
    import db as dbmod
    with dbmod.cursor() as cur:
        cur.execute("SET LOCAL enable_seqscan = off")
        cur.execute("EXPLAIN " + sql_text, args)
        return "\n".join(r["QUERY PLAN"] for r in cur.fetchall())


def test_the_answer_lookup_uses_its_index(db):
    plan = _plan("SELECT id FROM sn_core.messages WHERE channel_type = 'web-chat' "
                 "AND direction = 'outbound' AND metadata->>'answering' = %s", ("77",))
    assert "idx_messages_answering" in plan


def test_a_chats_calls_use_their_index(db):
    plan = _plan("SELECT 1 FROM sn_core.messages m WHERE m.metadata->>'kind' = 'chat' "
                 "AND m.metadata->>'reason' = 'mentioned' "
                 "AND m.metadata->'origin'->>'conversation' = %s", ("desk:x",))
    assert "idx_messages_chat_calls" in plan


def test_desk_rows_after_gives_the_same_rows_as_the_whole_chat_cut(db):
    import db as dbmod
    from routes.desks import desk_rows
    desk = str(uuid.uuid4())
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    with dbmod.cursor(commit=True) as cur:
        for i, (d, text) in enumerate([("inbound", "one"), ("outbound", "two"),
                                       ("inbound", "three"), ("outbound", "four")]):
            cur.execute(
                "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, "
                " direction, sender, recipient, content, content_type, metadata, tenant_id, received_at) "
                "VALUES ('web-chat', 'web:owner', %s, %s, %s, 'web:owner', 'milo', %s, 'text/plain', %s, %s, "
                " now() - make_interval(mins => %s))",
                (f"<{uuid.uuid4()}@t>", f"desk:{desk}", d, text,
                 json.dumps({"source": "web-chat", "at_send": True, "tools": []}), tenant, 40 - i * 10))
    with dbmod.cursor() as cur:
        whole = desk_rows(cur, desk, tenant)
        cut = whole[1]["created_at"]
        after = desk_rows(cur, desk, tenant, after=cut)
    assert [r["content"] for r in after] == [r["content"] for r in whole if r["created_at"] > cut]
    assert [r["content"] for r in after] == ["three", "four"]


def test_desk_rows_narrows_each_source_before_the_whole_chat():
    import inspect
    from routes import desks
    src = inspect.getsource(desks.desk_rows)
    assert src.count("%(after)s::timestamptz IS NULL OR") >= 4, "every source is cut by after first"

"""Who receives a channel message, and whether it may wake them."""
from events_emit import emit


RECEIVERS_SQL = """
    SELECT a.slug
      FROM sn_config.agent_channels ac
      JOIN sn_config.agents a ON a.id = ac.agent_id
      JOIN sn_config.channels c ON c.id = ac.channel_id
     WHERE c.slug = %s AND ac.instance_ref = %s AND ac.enabled
       AND a.enabled AND a.archived_at IS NULL
"""


def channel_receivers(cur, channel, instance_ref):
    cur.execute(RECEIVERS_SQL, (channel, instance_ref))
    return sorted(r["slug"] for r in cur.fetchall())


def block_ambiguous_inbound(cur):
    """Keep duplicate-bound inbound mail out of both consumers and agent inboxes.

    The state change and event share the caller's transaction. A conditional
    UPDATE lets concurrent polls report the conflict only once per message.
    Existing bindings are evidence and are never changed here.
    """
    cur.execute("""
        SELECT m.id, m.channel_type, m.recipient,
               array_agg(DISTINCT a.slug ORDER BY a.slug) AS receivers
          FROM sn_core.messages m
          JOIN sn_core.message_state ms ON ms.message_id = m.id AND ms.status = 'new'
          JOIN sn_config.channels c ON c.slug = m.channel_type
          JOIN sn_config.agent_channels ac
            ON ac.channel_id = c.id AND ac.instance_ref = m.recipient AND ac.enabled
          JOIN sn_config.agents a ON a.id = ac.agent_id AND a.enabled
                                   AND a.archived_at IS NULL
         WHERE m.direction = 'inbound' AND m.channel_type NOT IN ('internal', 'system')
         GROUP BY m.id, m.channel_type, m.recipient
        HAVING count(DISTINCT a.id) > 1
    """)
    for row in cur.fetchall():
        reason = ("Mailbox %r on %s has multiple enabled receivers: %s. "
                  "No recipient selected." % (row["recipient"], row["channel_type"],
                                              ", ".join(row["receivers"])))
        cur.execute("UPDATE sn_core.message_state SET status = 'blocked', error = %s "
                    "WHERE message_id = %s AND status = 'new' RETURNING message_id",
                    (reason, row["id"]))
        if cur.fetchone():
            emit(cur, actor="component:core-api", event_type="message.routing_denied",
                 entity_type="message", entity_id=str(row["id"]),
                 payload={"reason": reason, "channel": row["channel_type"],
                          "recipient": row["recipient"], "receivers": row["receivers"],
                          "conflict": "multiple-receivers"})


def block_strangers(cur, fast_channels):
    """The inbound gate for channels the Runner serves. The dispatcher asks the same
    of the fast ones (communication/common/contacts.py admit) and never sees these, so
    without this a stranger's letter woke any agent whose mail is not a fast channel.

    Let in: a contact granted to the agent on this channel, whose letter proves its
    sender when it is mail; a mailbox of this node; anybody, when the agent accepts
    strangers. The rest is `blocked` and in the journal, like the dispatcher's.
    """
    cur.execute("""
        SELECT m.id, m.channel_type, m.sender, m.recipient, a.slug,
               g.contact_id IS NOT NULL AS granted
          FROM sn_core.messages m
          JOIN sn_core.message_state ms ON ms.message_id = m.id AND ms.status = 'new'
          JOIN sn_config.channels c ON c.slug = m.channel_type
          JOIN sn_config.agent_channels ac
            ON ac.channel_id = c.id AND ac.instance_ref = m.recipient AND ac.enabled
          JOIN sn_config.agents a ON a.id = ac.agent_id AND a.enabled
                                   AND a.archived_at IS NULL AND NOT a.accepts_strangers
          LEFT JOIN sn_core.message_identity i ON i.message_id = m.id
          LEFT JOIN sn_config.agent_contacts g
            ON g.agent_id = a.id AND g.contact_id = i.contact_id
           AND c.id = ANY (g.allowed_channels)
           AND EXISTS (SELECT 1 FROM sn_config.contacts ct WHERE ct.id = g.contact_id
                          AND ct.enabled AND ct.archived_at IS NULL)
         WHERE m.direction = 'inbound' AND m.channel_type NOT IN ('internal', 'system')
           AND m.channel_type <> ALL (%s::text[])
           AND (g.contact_id IS NULL
                OR (m.channel_type = 'email' AND sn_core.message_trust(m.id) = 'minimal'))
           AND NOT EXISTS (SELECT 1 FROM sn_config.agent_channels own
                            WHERE own.channel_id = c.id
                              AND lower(own.instance_ref) = lower(m.sender))
    """, (list(fast_channels),))
    for row in cur.fetchall():
        reason = ("%s is a contact, but nothing proves this letter is from them "
                  "(no valid signature of their domain)" if row["granted"] else
                  "%s is not a contact of agent '" + row["slug"].replace("%", "%%")
                  + "', which accepts no strangers") % row["sender"]
        cur.execute("UPDATE sn_core.message_state SET status = 'blocked', error = %s "
                    "WHERE message_id = %s AND status = 'new' RETURNING message_id",
                    (reason, row["id"]))
        if cur.fetchone():
            emit(cur, actor="component:core-api", event_type="message.blocked",
                 entity_type="message", entity_id=str(row["id"]),
                 payload={"channel": row["channel_type"], "reason": reason,
                          "from": row["sender"], "to": row["recipient"], "enforced": True})

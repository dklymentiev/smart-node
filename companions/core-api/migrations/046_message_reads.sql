-- Reference migration. A node does not execute migrations/; the executable form,
-- with its one-time backfill, is the DO block creating sn_core.message_reads in
-- bootstrap/B02-sn-core-schema.sql.

-- Read receipts of a chat: one row per (person's message, agent),
-- written once by core-api (lib/chat_reads.py) when that agent was given the
-- message. The chat history joins it; nothing derives "read" again.
CREATE TABLE IF NOT EXISTS sn_core.message_reads (
    message_id bigint NOT NULL REFERENCES sn_core.messages(id) ON DELETE CASCADE,
    agent text NOT NULL,
    desk text NOT NULL,
    read_at timestamptz NOT NULL DEFAULT now(),
    ref text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (message_id, agent)
);
CREATE INDEX IF NOT EXISTS idx_message_reads_ref
    ON sn_core.message_reads (ref) WHERE ref IS NOT NULL;

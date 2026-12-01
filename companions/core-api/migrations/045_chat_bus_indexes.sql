-- Reference migration. A node does not execute migrations/; the executable form is
-- the CREATE INDEX IF NOT EXISTS in bootstrap/B02-sn-core-schema.sql.

-- The chat's hot reads (D8, docs/chat-contract.md). The answer to a person's message is
-- found by `answering` (one answer per message, record-webchat), and a chat's
-- @calls by kind, reason and the chat they were made in (the once-per-direction
-- rule, read receipts, the waiting list). Both filtered on metadata with no index.
CREATE INDEX IF NOT EXISTS idx_messages_answering
    ON sn_core.messages USING btree ((metadata ->> 'answering'))
    WHERE channel_type = 'web-chat' AND direction = 'outbound';
CREATE INDEX IF NOT EXISTS idx_messages_chat_calls
    ON sn_core.messages USING btree ((metadata -> 'origin' ->> 'conversation'), recipient)
    WHERE metadata ->> 'kind' = 'chat' AND metadata ->> 'reason' = 'mentioned';

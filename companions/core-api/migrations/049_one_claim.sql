-- Reference migration. A node does not execute migrations/; the executable form, with
-- claim_agent and release_agent, is bootstrap/B02-sn-core-schema.sql.
-- sn_core.agent_wakes is the only claim: the messages of a wake are on its row.
ALTER TABLE sn_core.agent_runtime DROP COLUMN IF EXISTS wake_scope;
DROP FUNCTION IF EXISTS sn_core.claim_agent(text, text, integer);
DROP FUNCTION IF EXISTS sn_core.release_agent(text);
DROP FUNCTION IF EXISTS sn_core.claim_wake(text, text, text, integer, bigint[]);
DROP FUNCTION IF EXISTS sn_core.release_wake(text, text);

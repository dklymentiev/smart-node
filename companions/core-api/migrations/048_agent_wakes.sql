-- Reference migration. A node does not execute migrations/; the executable form, with the
-- functions claim_wake, release_wake and agent_follows_wakes, is bootstrap/B02-sn-core-schema.sql.
-- How many conversations the agent may work on at once, each in a wake of its own.
ALTER TABLE sn_config.agents ADD COLUMN IF NOT EXISTS parallel_wakes integer NOT NULL DEFAULT 1
    CHECK (parallel_wakes BETWEEN 1 AND 20);

-- One wake per conversation. An agent whose sn_config.agents.parallel_wakes is
-- above 1 works on several conversations at once, each in a wake of its own: the lock is
-- then the agent and the conversation. agent_runtime stays the claim of everything else
-- (a general wake, a task, a chat turn) and says whether the agent works at all.
-- lease_until is empty once the wake has ended; updated_at is then when it ended.
CREATE TABLE IF NOT EXISTS sn_core.agent_wakes (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    agent_slug text NOT NULL,
    conversation text NOT NULL,
    ref text NOT NULL,
    messages bigint[] NOT NULL,
    lease_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (agent_slug, conversation)
);
CREATE OR REPLACE FUNCTION sn_core.agent_wakes_touch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, sn_core, sn_config AS $agent_wakes_touch$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $agent_wakes_touch$;
CREATE OR REPLACE TRIGGER agent_wakes_touch BEFORE UPDATE ON sn_core.agent_wakes
    FOR EACH ROW EXECUTE FUNCTION sn_core.agent_wakes_touch();

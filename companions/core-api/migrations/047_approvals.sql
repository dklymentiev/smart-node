-- Reference migration. A node does not execute migrations/; the executable form
-- is the CREATE TABLE IF NOT EXISTS sn_core.approvals in bootstrap/B02-sn-core-schema.sql.

-- Approvals waiting on a person: what the HITL delivery worker
-- reports of each request, for the Studio's Approvals page and chat cards.
CREATE TABLE IF NOT EXISTS sn_core.approvals (
    request_id text PRIMARY KEY,
    kind text NOT NULL DEFAULT 'hitl',
    task_id bigint,
    agent text NOT NULL,
    recipient text NOT NULL,
    recipient_actor_id text NOT NULL,
    title text NOT NULL DEFAULT '',
    text text NOT NULL DEFAULT '',
    decide_link text,
    expires_at timestamptz,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'answered', 'expired')),
    answer jsonb,
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_approvals_recipient
    ON sn_core.approvals (recipient_actor_id, status);
-- the answers the person chooses from, [{value, label}] (a table made before
-- this column has it added here)
ALTER TABLE sn_core.approvals ADD COLUMN IF NOT EXISTS choices jsonb;
-- where the person answers. 'studio': in the Studio, confirmed by
-- their sign-in, and for an important ('fresh') request by a re-confirmation
-- bound to that very answer; 'device': on the HITL server's signing page.
ALTER TABLE sn_core.approvals ADD COLUMN IF NOT EXISTS mode text NOT NULL DEFAULT 'device'
    CHECK (mode IN ('studio', 'device'));
ALTER TABLE sn_core.approvals ADD COLUMN IF NOT EXISTS assurance text;
ALTER TABLE sn_core.approvals ADD COLUMN IF NOT EXISTS confirmed_by text;
ALTER TABLE sn_core.approvals ADD COLUMN IF NOT EXISTS confirmed_actor text;
-- the request's form as the agent sent it, {title, asked_by,
-- blocks, answers}: the Studio draws it with the HITL engine's own renderer and
-- checks an answer against its answers. NULL for a request made before.
ALTER TABLE sn_core.approvals ADD COLUMN IF NOT EXISTS manifest jsonb;
-- when the node put the request in front of the person (the card in their
-- chat with the agent, the notice on their channels): once per request. The
-- rows already there when the column comes count as announced (their agents
-- told the person themselves); a new row starts NULL.
ALTER TABLE sn_core.approvals ADD COLUMN IF NOT EXISTS announced_at timestamptz DEFAULT now();
-- the chat a question was asked from (an agent's question without a task)
ALTER TABLE sn_core.approvals ADD COLUMN IF NOT EXISTS desk_id text;
ALTER TABLE sn_core.approvals ALTER COLUMN announced_at DROP DEFAULT;

"""Policies registry: where a rule written through the API lands.

Without a tenant_id a rule is node-wide (scope "node") and reaches every agent
on the node; with one it is that tenant's rule (scope "enterprise"). Rows
created here use the test- slug prefix and are hard-deleted afterwards.
"""

import pytest


@pytest.fixture(autouse=True)
def cleanup_test_policies(seeded_policies):
    yield
    from db import cursor
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM sn_config.policies WHERE slug LIKE 'test-%'")


def _policy(slug):
    return {"slug": slug, "category": "workflow", "title": "T",
            "body_md": "rule body", "severity": "warn", "enabled": True,
            "rationale": "a test needs it"}


def _listed(client, slug):
    return [p for p in client.get("/api/policies").json()["policies"] if p["slug"] == slug]


def test_a_rule_is_node_wide_by_default(client, as_principal, tenant_admin, as_owner):
    r = client.post("/api/policies", json=_policy("test-pol"))
    assert r.status_code == 201, r.text
    assert r.json()["scope"] == "node"

    # One rule for the whole node: an admin of another tenant sees it too.
    as_principal(tenant_admin(9999))
    (rule,) = _listed(client, "test-pol")
    assert rule["scope"] == "node"


def test_policies_superadmin_sees_a_rule_of_a_tenant(client, as_owner):
    body = {**_policy("test-pol-x"), "tenant_id": 4242}
    assert client.post("/api/policies", json=body).status_code == 201
    (rule,) = _listed(client, "test-pol-x")
    assert rule["scope"] == "enterprise"


def test_a_rule_with_a_tenant_is_not_the_nodes(client, as_owner):
    body = {**_policy("test-pol-t"), "tenant_id": 4242}
    r = client.post("/api/policies", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["scope"] == "enterprise"

    # It is reached by its own tenant only, never as a node rule or another tenant's.
    url = "/api/policies/test-pol-t"
    assert client.delete(url).status_code == 404
    assert client.delete(url + "?scope=enterprise&tenant_id=9999").status_code == 404
    assert client.delete(url + "?scope=enterprise&tenant_id=4242").status_code == 204
    assert _listed(client, "test-pol-t") == []


NODE, OTHERS = "/api/policies/test-node", "/api/policies/test-theirs?scope=enterprise&tenant_id=9999"


@pytest.fixture
def two_rules(client, as_owner, as_principal, tenant_admin):
    """A rule of the node and one of tenant 9999; then the caller is an admin of tenant 4242."""
    assert client.post("/api/policies", json=_policy("test-node")).status_code == 201
    assert client.post("/api/policies", json={**_policy("test-theirs"), "tenant_id": 9999}).status_code == 201
    as_principal(tenant_admin(4242))


def _count(slug):
    from db import cursor
    with cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM sn_config.policies "
                    "WHERE slug = %s AND archived_at IS NULL AND title = 'T'", (slug,))
        return cur.fetchone()["n"]


def test_an_admin_changes_no_rule_of_another_tenant_or_of_the_node(client, two_rules):
    """An admin of one tenant could edit and delete the rules of every other one."""
    for url in (NODE, OTHERS):
        assert client.patch(url, json={"title": "Mine now"}).status_code == 403
        assert client.delete(url).status_code == 403
    assert client.post("/api/policies", json=_policy("test-new")).status_code == 403
    assert client.post("/api/policies", json={**_policy("test-new"), "tenant_id": 9999}).status_code == 403
    assert (_count("test-node"), _count("test-theirs"), _count("test-new")) == (1, 1, 0)


def test_an_admin_changes_the_rules_of_their_own_tenant(client, two_rules):
    url = "/api/policies/test-mine?scope=enterprise&tenant_id=4242"
    assert client.post("/api/policies", json={**_policy("test-mine"), "tenant_id": 4242}).status_code == 201
    assert client.patch(url, json={"title": "T2"}).status_code == 200
    assert client.delete(url).status_code == 204


def test_a_rule_of_another_tenant_is_not_listed(client, two_rules):
    assert len(_listed(client, "test-node")) == 1
    assert _listed(client, "test-theirs") == []


def test_a_rule_of_an_agent_belongs_to_the_agents_tenant(client, two_rules, as_principal, tenant_admin):
    from db import cursor
    with cursor(commit=True) as cur:
        cur.execute("INSERT INTO sn_config.agents (tenant_id, slug, title) VALUES (9999, 'test-their-agent', 'A')")
    try:
        body, url = {**_policy("test-agents"), "agent_slug": "test-their-agent"}, \
            "/api/policies/test-agents?scope=agent&agent_slug=test-their-agent"
        assert client.post("/api/policies", json=body).status_code == 403
        as_principal(tenant_admin(9999))
        assert client.post("/api/policies", json=body).status_code == 201
        as_principal(tenant_admin(4242))
        assert client.delete(url).status_code == 403
        assert _listed(client, "test-agents") == []
        as_principal(tenant_admin(9999))
        assert client.delete(url).status_code == 204
    finally:
        with cursor(commit=True) as cur:
            cur.execute("DELETE FROM sn_config.policies WHERE slug = 'test-agents'")
            cur.execute("DELETE FROM sn_config.agents WHERE slug = 'test-their-agent'")


def test_on_a_node_with_one_tenant_its_admin_changes_the_nodes_rules(client, two_rules):
    from db import cursor
    with cursor(commit=True) as cur:
        cur.execute("UPDATE sn_config.tenants SET archived_at = now() WHERE id <> 4242 "
                    "AND archived_at IS NULL RETURNING id")
        ids = [r["id"] for r in cur.fetchall()]
    try:
        assert client.patch(NODE, json={"title": "T2"}).status_code == 200
        assert client.post("/api/policies", json=_policy("test-new")).status_code == 201
        assert client.delete(NODE).status_code == 204
    finally:
        with cursor(commit=True) as cur:
            cur.execute("UPDATE sn_config.tenants SET archived_at = NULL WHERE id = ANY(%s)", (ids,))

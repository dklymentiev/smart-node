"""The configurator's tools for agents: what each sends to core-api.

They exist because the only way to the agents API was curl through run_command,
and Flint's command guard refuses that with no operator attached: a configurator
on Flint could plan a team and create nobody (2026-10-31).
"""
import asyncio
import json

import mcp_agents


def _calls(monkeypatch, own_model="flint-cli/some-model"):
    sent = []

    async def fake(method, path, body=None):
        sent.append((method, path, body))
        if method == "GET":
            return 200, {"model": own_model, "tenant_id": 3}
        return 200, {}
    monkeypatch.setattr(mcp_agents, "_request", fake)
    monkeypatch.setenv("SN_AGENT_SLUG", "john")
    return sent


def test_a_new_agent_runs_on_the_model_and_tenant_of_the_one_creating_it(monkeypatch):
    """The API's default model is a Claude one: on a node with another provider
    the new agent could not have answered."""
    sent = _calls(monkeypatch)
    asyncio.run(mcp_agents.create_agent("smm", "SMM manager", "You run the Instagram.", role="SMM"))
    assert sent[0][:2] == ("GET", "/api/agents/john")
    method, path, body = sent[1]
    assert (method, path) == ("POST", "/api/agents")
    assert body == {"slug": "smm", "title": "SMM manager", "role": "SMM",
                    "specialist_body": "You run the Instagram.", "model": "flint-cli/some-model", "tenant_id": 3}


def test_a_refusal_comes_back_to_the_agent(monkeypatch):
    async def fake(method, path, body=None):
        return (200, {"model": "m"}) if method == "GET" else (403, {"detail": "no"})
    monkeypatch.setattr(mcp_agents, "_request", fake)
    monkeypatch.setenv("SN_AGENT_SLUG", "john")
    out = json.loads(asyncio.run(mcp_agents.create_agent("smm", "SMM", "x")))
    assert out["error"] == "HTTP 403" and out["detail"] == "no"


def test_update_sends_only_what_changes(monkeypatch):
    sent = _calls(monkeypatch)
    asyncio.run(mcp_agents.update_agent("smm", instructions="New text."))
    assert sent == [("PUT", "/api/agents/smm", {"specialist_body": "New text."})]


def test_delete_is_the_route_for_it(monkeypatch):
    sent = _calls(monkeypatch)
    asyncio.run(mcp_agents.delete_agent("smm"))
    assert sent == [("DELETE", "/api/agents/smm", None)]


class _Cur:
    def __init__(self, used):
        self.used = used

    def execute(self, sql, params=None):
        pass

    def fetchall(self):
        return [{"avatar": a} for a in self.used]


def _store(tmp_path, monkeypatch, **packs):
    from routes import agents
    for pack, files in packs.items():
        (tmp_path / pack).mkdir()
        for f in files:
            (tmp_path / pack / f).write_bytes(b"x")
    monkeypatch.setattr(agents, "AVATARS_DIR", str(tmp_path))
    return agents


def test_a_new_agent_gets_the_next_free_picture_of_the_teams_pack(tmp_path, monkeypatch):
    agents = _store(tmp_path, monkeypatch, clay=["00.webp", "01.webp", "02.webp"], crew=["a.webp"])
    assert agents._next_avatar(_Cur(["clay/00.webp", "clay/01.webp"])) == "clay/02.webp"


def test_when_the_pack_is_used_up_pictures_repeat(tmp_path, monkeypatch):
    agents = _store(tmp_path, monkeypatch, clay=["00.webp"])
    assert agents._next_avatar(_Cur(["clay/00.webp"])) == "clay/00.webp"


def test_an_uploaded_picture_does_not_choose_the_pack(tmp_path, monkeypatch):
    agents = _store(tmp_path, monkeypatch, storybook=["a.webp"])
    assert agents._next_avatar(_Cur(["custom/me.webp"])) == "storybook/a.webp"


def test_a_node_with_no_pictures_starts_on_the_brand_pack(tmp_path, monkeypatch):
    agents = _store(tmp_path, monkeypatch, crew=["a.webp"], storybook=["00.webp", "15.webp"])
    assert agents._next_avatar(_Cur(["storybook/15.webp"])) == "storybook/00.webp"
    assert agents._next_avatar(_Cur([])) == "storybook/00.webp"


def test_no_store_leaves_no_picture(tmp_path, monkeypatch):
    agents = _store(tmp_path, monkeypatch)
    monkeypatch.setattr(agents, "AVATARS_DIR", str(tmp_path / "missing"))
    assert agents._next_avatar(_Cur([])) is None


def _api(monkeypatch, replies):
    """Fake core-api: replies maps (method, path) to (status, body)."""
    sent = []

    async def fake(method, path, body=None):
        sent.append((method, path, body))
        return replies.get((method, path), (200, {}))
    monkeypatch.setattr(mcp_agents, "_request", fake)
    return sent


def test_the_node_instruction_is_a_global_rule_and_every_agent_is_rebuilt(monkeypatch):
    """The configurator had no way to write the one text every agent
    reads, so it copied the business facts into each agent. A written rule is not
    in any prompt until the agent is recomposed, so the tool rebuilds them all."""
    sent = _api(monkeypatch, {("GET", "/api/agents"): (200, {"agents": [{"slug": "mia"}, {"slug": "alex"}]})})
    out = json.loads(asyncio.run(mcp_agents.set_node_instruction(
        "about-the-business", "About the business", "You work at X.", "agents did not know")))
    method, path, body = sent[0]
    assert (method, path) == ("POST", "/api/policies?created_by=configurator")
    assert body["category"] == "global" and body["body_md"] == "You work at X."
    assert ("POST", "/api/agents/mia/regenerate", None) in sent
    assert ("POST", "/api/agents/alex/regenerate", None) in sent
    assert out["rebuilt"] == ["mia", "alex"] and out["failed"] == []


def test_the_same_node_instruction_again_replaces_its_text(monkeypatch):
    sent = _api(monkeypatch, {("POST", "/api/policies?created_by=configurator"): (409, {"detail": "exists"}),
                              ("GET", "/api/agents"): (200, {"agents": []})})
    asyncio.run(mcp_agents.set_node_instruction("about", "About", "New text.", "changed"))
    method, path, body = sent[1]
    assert (method, path) == ("PATCH", "/api/policies/about?updated_by=configurator")
    assert body["body_md"] == "New text." and body["category"] == "global"


def test_a_failed_rebuild_is_reported_not_hidden(monkeypatch):
    _api(monkeypatch, {("GET", "/api/agents"): (200, {"agents": [{"slug": "mia"}]}),
                       ("POST", "/api/agents/mia/regenerate"): (500, {"detail": "boom"})})
    out = json.loads(asyncio.run(mcp_agents.set_node_instruction("a", "A", "t", "w")))
    assert out["rebuilt"] == [] and out["failed"] == [{"slug": "mia", "error": "boom"}]


def test_granting_a_tool_keeps_the_ones_the_agent_has(monkeypatch):
    """Without the documents tool an agent told where the facts are cannot read
    them (Mia on the demo stand). A plain PUT replaces every grant."""
    sent = _api(monkeypatch, {})
    asyncio.run(mcp_agents.grant_tools("mia", {"doci": "r--"}))
    writes = [s for s in sent if s[0] != "GET"]
    assert writes[0] == ("PUT", "/api/agents/mia/grants?merge=true", {"grants": {"doci": "r--"}})
    assert writes[1] == ("POST", "/api/agents/mia/regenerate", None)


def _fake_api(monkeypatch, routes):
    sent = []

    async def fake(method, path, body=None):
        sent.append((method, path, body))
        return routes.get((method, path.split("?")[0]), (404, {"detail": "nope"}))
    monkeypatch.setattr(mcp_agents, "_request", fake)
    return sent


def test_granting_an_integration_hands_over_its_key_ref(monkeypatch):
    """gdrive reads its key as the agent: a grant without the ref gave a tool that
    never started (2026-10-18)."""
    sent = _fake_api(monkeypatch, {
        ("GET", "/api/integrations/gdrive"): (200, {"metadata": {"secret_ref": "google-cloud-service-account"}}),
        ("PUT", "/api/agents/mia/grants"): (200, {}),
        ("POST", "/api/agents/mia/regenerate"): (200, {}),
    })
    asyncio.run(mcp_agents.grant_tools("mia", {"gdrive": "r--", "fetch": "r--"}))
    put = [s for s in sent if s[0] == "PUT"][0]
    assert put[2] == {"grants": {"gdrive": "r--", "fetch": "r--", "secrets": "r--"},
                      "secret_refs": ["google-cloud-service-account"]}


def test_a_grant_with_no_key_sends_no_refs(monkeypatch):
    sent = _fake_api(monkeypatch, {
        ("GET", "/api/integrations/doci"): (200, {"metadata": {}}),
        ("PUT", "/api/agents/mia/grants"): (200, {}),
        ("POST", "/api/agents/mia/regenerate"): (200, {}),
    })
    asyncio.run(mcp_agents.grant_tools("mia", {"doci": "r--"}))
    assert [s for s in sent if s[0] == "PUT"][0][2] == {"grants": {"doci": "r--"}}


def test_inventory_shows_everything_and_flags_a_server_missing_from_the_registry(monkeypatch):
    """On a demo node the Drive server was installed with no registry row, and
    the configurator never found it (2026-12-21)."""
    _fake_api(monkeypatch, {
        ("GET", "/api/integrations"): (200, {"integrations": [
            {"slug": "doci", "label": "Documents", "status": "available", "metadata": {}},
            {"slug": "gdrive", "label": "Google Drive", "status": "available",
             "metadata": {"secret_ref": "google-cloud-service-account"}}]}),
        ("GET", "/api/mcp/servers"): (200, {"servers": [{"slug": "gdrive"}, {"slug": "screenbox"}]}),
        ("GET", "/api/agents"): (200, {"agents": [{"slug": "mia", "model": "m", "role": "Seller"}]}),
        ("GET", "/api/departments"): (200, {"departments": []}),
        ("GET", "/api/crons"): (200, {"crons": [{"id": 1, "schedule": "0 9 * * *", "enabled": True}]}),
    })
    out = json.loads(asyncio.run(mcp_agents.node_inventory()))
    assert [i["slug"] for i in out["integrations"]] == ["doci", "gdrive"]
    assert out["integrations"][1]["needs_secret_ref"] == "google-cloud-service-account"
    assert out["mcp_servers"] == [{"slug": "gdrive"}, {"slug": "screenbox", "note": "not in the registry"}]
    assert out["agents"] == [{"slug": "mia", "role": "Seller", "model": "m"}]
    assert out["crons"][0]["schedule"] == "0 9 * * *"

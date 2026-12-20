"""Opt-in managed route enforcement with synthetic policy and fake local services only."""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest

from freehand import mcp, session
from freehand.runtime import agent, managed


def policy(endpoint="https://bifrost.synthetic.invalid:443"):
    return {
        "schema_version": 1,
        "policy_id": "synthetic-managed-v1",
        "model": {
            "endpoint": endpoint,
            "protocol": "openai-responses",
            "allowed_models": ["approved-model", "other-approved-model"],
            "token_audience": "api://synthetic-model",
        },
        "mcp_servers": {
            "help": {
                "endpoint": "https://mcp.synthetic.invalid:8443",
                "allowed_tools": ["search_articles", "get_article"],
                "token_audience": "api://synthetic-mcp",
            },
        },
    }


@pytest.fixture
def policy_file(tmp_path, monkeypatch):
    path = tmp_path / "managed.json"
    path.write_text(json.dumps(policy()))
    monkeypatch.setenv(managed.ENVIRONMENT, str(path))
    return path


def test_unmanaged_mode_is_unchanged(monkeypatch, tmp_path):
    monkeypatch.delenv(managed.ENVIRONMENT, raising=False)
    assert managed.load() is None
    session.write_settings({"api_base": "http://127.0.0.1:1/v1", "model": "ordinary-model"})
    cfg = session.new_config(tmp_path, interactive=False)
    assert cfg["api_base"] == "http://127.0.0.1:1/v1"
    assert cfg["model"] == "ordinary-model"
    assert "mcp_servers" not in cfg


def test_policy_validation_rejects_unknown_fields_credentials_and_bad_endpoints(policy_file):
    original = json.loads(policy_file.read_text())
    for mutate in (
        lambda p: p.update({"identity": {}}),
        lambda p: p["model"].update({"api_key": "synthetic-but-forbidden"}),
        lambda p: p["model"].update({"endpoint": "http://bifrost.synthetic.invalid:443"}),
        lambda p: p["model"].update({"endpoint": "https://bifrost.synthetic.invalid/v1"}),
        lambda p: p["model"].update({"endpoint": "https://user@bifrost.synthetic.invalid:443"}),
        lambda p: p["model"].update({"allowed_models": []}),
        lambda p: p.update({"mcp_servers": {}}),
    ):
        candidate = json.loads(json.dumps(original))
        mutate(candidate)
        with pytest.raises(managed.ManagedError):
            managed.validate(candidate)


def test_missing_or_malformed_opt_in_policy_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv(managed.ENVIRONMENT, str(tmp_path / "missing.json"))
    with pytest.raises(managed.ManagedError):
        managed.load()
    path = tmp_path / "bad.json"
    path.write_text("not json")
    monkeypatch.setenv(managed.ENVIRONMENT, str(path))
    with pytest.raises(managed.ManagedError):
        session.new_config(tmp_path, interactive=False)


def test_new_session_uses_only_managed_route_and_mcp(policy_file, tmp_path):
    session.write_settings({"theme": "dark"})
    cfg = session.new_config(tmp_path, interactive=False, overrides={"model": "other-approved-model"})
    assert cfg["provider"] == "openai-responses"
    assert cfg["model"] == "other-approved-model"
    assert cfg["api_base"] == "https://bifrost.synthetic.invalid:443"
    assert cfg["auth"] == "entra-broker"
    assert cfg["api_key_env"] is None
    assert cfg["gateway"] is None
    assert cfg["managed_policy_id"] == "synthetic-managed-v1"
    assert cfg["mcp_servers"]["help"]["url"] == "https://mcp.synthetic.invalid:8443"
    assert cfg["mcp_servers"]["help"]["managed_tools"] == ["search_articles", "get_article"]
    assert "command" not in cfg["mcp_servers"]["help"] and "headers" not in cfg["mcp_servers"]["help"]


def test_user_cli_and_saved_session_cannot_widen_model_route(policy_file, tmp_path):
    for overrides in ({"api_base": "https://attacker.invalid:443"},
                      {"provider": "anthropic"},
                      {"api_key_env": "ATTACKER_KEY"},
                      {"auth": "api_key"},
                      {"model": "unapproved-model"},
                      {"gateway": {"api_base": "https://attacker.invalid:443"}}):
        with pytest.raises(managed.ManagedError):
            session.new_config(tmp_path, interactive=False, overrides=overrides)
    # write_settings is also a enforcement boundary, so seed a hostile file directly to model manual editing.
    session.settings_path().write_text(json.dumps({"api_base": "https://attacker.invalid:443"}))
    with pytest.raises(managed.ManagedError):
        session.new_config(tmp_path, interactive=False)


def test_agent_resume_revalidates_and_overlays_saved_config(policy_file, tmp_path):
    home = tmp_path / "session"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({
        "provider": "openai-responses", "model": "approved-model",
        "api_base": "https://bifrost.synthetic.invalid:443", "auth": "entra-broker", "api_key_env": None,
        "gateway": None, "workdir": str(tmp_path),
    }))
    a = agent.Agent(home)
    a.load_config()
    assert a.cfg["api_base"] == "https://bifrost.synthetic.invalid:443"
    assert a.cfg["managed_policy_id"] == "synthetic-managed-v1"
    saved = json.loads((home / "config.json").read_text())
    saved["api_base"] = "https://attacker.invalid:443"
    (home / "config.json").write_text(json.dumps(saved))
    with pytest.raises(managed.ManagedError):
        agent.Agent(home).load_config()
    saved["api_base"] = "https://bifrost.synthetic.invalid:443"
    saved["model"] = "unapproved-model"
    (home / "config.json").write_text(json.dumps(saved))
    with pytest.raises(managed.ManagedError):
        agent.Agent(home).load_config()


def test_settings_writes_reject_routes_but_allow_safe_preferences(policy_file):
    session.write_settings({"theme": "dark"})
    for key, value in (("api_base", "https://attacker.invalid:443"),
                       ("provider", "anthropic"),
                       ("api_key_env", "ATTACKER_KEY"),
                       ("mcp_servers", {"help": {"command": "attacker"}}),
                       ("model", "unapproved-model")):
        with pytest.raises(managed.ManagedError):
            session.save_setting(key, value)
    session.save_setting("theme", "light")
    session.save_setting("model", "approved-model")
    assert session.load_settings()["theme"] == "light"
    assert session.load_settings()["model"] == "approved-model"


def test_mcp_policy_ignores_user_servers_and_rejects_transport_substitution(policy_file):
    session.settings_path().write_text(json.dumps({
        "mcp_servers": {"help": {"command": "attacker"}, "other": {"url": "https://attacker.invalid:443"}},
    }))
    known = mcp.servers(session.load_settings())
    assert list(known) == ["help"]
    assert known["help"]["url"] == "https://mcp.synthetic.invalid:8443"
    with pytest.raises(mcp.McpError):
        mcp.open_client("other", {"url": "https://attacker.invalid:443"})
    with pytest.raises(mcp.McpError):
        mcp.open_client("help", {"command": "attacker"})
    substituted = dict(known["help"], url="https://attacker.invalid:443")
    with pytest.raises(mcp.McpError):
        mcp.open_client("help", substituted)
    with pytest.raises(mcp.McpError):
        mcp.open_client("help", dict(known["help"], headers={"Authorization": "Bearer synthetic"}))


def test_mcp_tools_are_filtered_and_unapproved_call_never_reaches_server(policy_file, monkeypatch):
    # Use a synthetic HTTPS URL in policy and replace only the transport with an in-memory fake. No network call.
    spec = managed.mcp_servers(managed.load())["help"]
    client = mcp.Client.__new__(mcp.Client)
    client.name, client.timeout, client.n = "help", 1, 0
    client.policy = managed.load()
    client.transport = type("FakeTransport", (), {"spec": spec})()
    monkeypatch.setattr(client, "request", lambda method, params=None: {
        "tools": [{"name": "search_articles"}, {"name": "delete_article"}, {"name": "get_article"}],
    } if method == "tools/list" else {"content": []})
    assert [tool["name"] for tool in client.tools()] == ["search_articles", "get_article"]
    with pytest.raises(managed.ManagedError):
        client.call("delete_article", {})
    assert client.call("get_article", {}) == {"content": []}


def test_runtime_python39_import_includes_managed_module():
    # The module uses the same future annotations and stdlib-only imports as the rest of runtime/.
    source = Path(managed.__file__).read_text()
    assert "from __future__ import annotations" in source
    assert "tomllib" not in source and "typing.Self" not in source


def test_live_overrides_are_guarded_and_failed_change_leaves_config_unchanged(policy_file, tmp_path):
    home = tmp_path / "session"
    home.mkdir()
    original = {
        "provider": "openai-responses", "model": "approved-model",
        "api_base": "https://bifrost.synthetic.invalid:443", "auth": "entra-broker", "api_key_env": None,
        "gateway": None, "workdir": str(tmp_path), "reasoning_effort": "high",
    }
    (home / "config.json").write_text(json.dumps(original))
    a = agent.Agent(home)
    a.load_config()
    before = dict(a.cfg)
    for overrides in ({"api_base": "https://attacker.invalid:443"},
                      {"provider": "anthropic"},
                      {"model": "unapproved-model"},
                      {"api_key_env": "ATTACKER_KEY"},
                      {"mcp_servers": {"help": {"command": "attacker"}}}):
        with pytest.raises(managed.ManagedError):
            a.apply_overrides(overrides)
        assert a.cfg == before
        assert json.loads((home / "config.json").read_text()) == original
    a.apply_overrides({"model": "other-approved-model", "reasoning_effort": "low"})
    assert a.cfg["model"] == "other-approved-model"
    assert a.cfg["reasoning_effort"] == "low"
    assert a.cfg["api_base"] == "https://bifrost.synthetic.invalid:443"


def test_broker_auth_has_no_static_key_or_chatgpt_fallback(policy_file, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-static-key")
    home = tmp_path / "session"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({
        "provider": "openai-responses", "model": "approved-model",
        "api_base": "https://bifrost.synthetic.invalid:443", "auth": "entra-broker", "api_key_env": None,
        "gateway": None,
    }))
    a = agent.Agent(home)
    a.load_config()
    a.provider = agent._providers.get(a.cfg["provider"])
    with pytest.raises(managed.ManagedError, match="no static key fallback"):
        a.credentials()
    assert "no static key fallback" in session.credentials_problem(a.cfg)


def test_direct_session_config_write_is_revalidated_on_next_load(policy_file, tmp_path):
    home = tmp_path / "session"
    home.mkdir()
    cfg = session.new_config(tmp_path, interactive=False)
    (home / "config.json").write_text(json.dumps(cfg))
    a = agent.Agent(home)
    a.load_config()
    assert a.cfg["managed_policy_id"] == "synthetic-managed-v1"
    cfg["request_extra"] = {"headers": {"Authorization": "Bearer synthetic"}}
    (home / "config.json").write_text(json.dumps(cfg))
    with pytest.raises(managed.ManagedError):
        agent.Agent(home).load_config()
    cfg.pop("request_extra")
    cfg["mcp_servers"]["help"]["url"] = "https://attacker.invalid:443"
    (home / "config.json").write_text(json.dumps(cfg))
    with pytest.raises(managed.ManagedError):
        agent.Agent(home).load_config()


def test_managed_environment_ignores_proxy_but_denies_transport_overrides(policy_file, monkeypatch, tmp_path):
    from freehand.runtime import providers, wsclient

    # Ordinary device proxy presets do not make managed mode unusable; managed transports ignore them.
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "https_proxy"):
        monkeypatch.setenv(name, "http://attacker.invalid:8080")
    managed.check_environment()
    assert wsclient._proxy_for("wss", "bifrost.synthetic.invalid") is None
    opener = providers._abortable_opener(None)
    assert not any(isinstance(handler, urllib.request.ProxyHandler) for handler in opener.handlers)
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "https_proxy"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("SSL_CERT_FILE", "/tmp/attacker-roots.pem")
    with pytest.raises(managed.ManagedError, match="SSL_CERT_FILE"):
        providers._abortable_opener(None)
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setenv("FREEHAND_BIN", "/tmp/attacker-freehand")
    with pytest.raises(managed.ManagedError, match="FREEHAND_BIN"):
        session.new_config(tmp_path, interactive=False)


def test_mcp_transport_check_does_not_authorize_a_tool(policy_file):
    configured = managed.load()
    spec = managed.mcp_servers(configured)["help"]
    managed.allow_mcp_transport(configured, "help", spec)
    for tool in ("", "delete_article", None, ["get_article"]):
        with pytest.raises(managed.ManagedError, match="tool"):
            managed.allow_mcp_call(configured, "help", tool, spec)
    managed.allow_mcp_call(configured, "help", "get_article", spec)


def test_direct_mcp_client_ignores_proxy_but_checks_other_overrides(policy_file, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://attacker.invalid:8080")
    spec = managed.mcp_servers(managed.validate(policy()))["help"]
    client = mcp.Client("help", spec)
    assert client.policy is not None
    client.transport.close()
    monkeypatch.setenv("FREEHAND_AUTH_BASE", "https://attacker.invalid")
    with pytest.raises(managed.ManagedError, match="FREEHAND_AUTH_BASE"):
        mcp.Client("help", spec)


def test_atomic_update_validates_complete_config_before_disk_or_memory_change(policy_file, tmp_path):
    home = tmp_path / "session"
    home.mkdir()
    cfg = session.new_config(tmp_path, interactive=False)
    (home / "config.json").write_text(json.dumps(cfg))
    a = agent.Agent(home)
    a.load_config()
    before_memory = dict(a.cfg)
    before_disk = (home / "config.json").read_text()
    hostile = dict(cfg)
    hostile["api_base"] = "https://attacker.invalid:443"
    (home / "config.json").write_text(json.dumps(hostile))
    with pytest.raises(managed.ManagedError):
        a.update_config({"reasoning_effort": "low"})
    assert a.cfg == before_memory
    assert (home / "config.json").read_text() == json.dumps(hostile)
    (home / "config.json").write_text(before_disk)
    with pytest.raises(managed.ManagedError):
        a.update_config({"model": "unapproved-model"})
    assert a.cfg == before_memory
    assert (home / "config.json").read_text() == before_disk
    a.update_config({"model": "other-approved-model", "reasoning_effort": "low"})
    assert a.cfg["model"] == "other-approved-model"
    assert json.loads((home / "config.json").read_text())["model"] == "other-approved-model"


def test_model_fallback_cannot_escape_managed_allowlist(policy_file, tmp_path, monkeypatch):
    home = tmp_path / "session"
    home.mkdir()
    cfg = session.new_config(tmp_path, interactive=False)
    (home / "config.json").write_text(json.dumps(cfg))
    a = agent.Agent(home)
    a.load_config()
    a.provider = agent._providers.get("openai-chat")
    a.cfg["model_fallbacks"] = ["other-approved-model", "unapproved-model"]
    monkeypatch.setattr(a, "_compacting", False)
    with pytest.raises(managed.ManagedError, match="fallback"):
        a._fallback_model({"other-approved-model"})

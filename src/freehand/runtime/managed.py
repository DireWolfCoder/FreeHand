"""Opt-in managed endpoint policy for managed Windows prototypes.

Standard library only and Python 3.9 compatible like the rest of this runtime directory. No machine-policy trust,
WAM/MSAL, token broker, or network implementation lives here yet. Tests use synthetic policy files only.
"""
from __future__ import annotations

import json
import os
from typing import Any, Mapping
from urllib.parse import urlsplit

ENVIRONMENT = "FREEHAND_MANAGED_POLICY"
ROUTING_FIELDS = frozenset(("provider", "api_base", "api_key_env", "auth", "gateway", "request_extra",
                            "model_options", "model_defaults", "model_fallbacks", "accounts", "connections",
                            "active_connection", "connection_id", "mcp_servers"))
GENERATED_FIELDS = frozenset(("connection_id", "model_defaults", "managed_policy_id", "managed_token_audience"))


class ManagedError(ValueError):
    """Managed policy is absent, invalid, or the requested operation would widen it."""


def check_environment(environ: Mapping[str, str] | None = None) -> None:
    """Refuse executable/auth/CA overrides; managed network transports independently ignore proxy variables."""
    env = environ or os.environ
    policy = load(env)
    if policy is None:
        return
    # Proxy variables are ignored by managed transports below, so a machine's ordinary NO_PROXY preset is harmless.
    # Direct connections are selected at the transport seam rather than making the whole process unusable.
    for field in ("FREEHAND_BIN", "FREEHAND_AUTH_BASE", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        if field in env:
            raise ManagedError(f"environment.{field} is not allowed in managed mode")


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    return bool((environ or os.environ).get(ENVIRONMENT))


def load(environ: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    """Return None in ordinary mode; fail closed when the opt-in variable is present but unusable."""
    env = environ or os.environ
    name = env.get(ENVIRONMENT)
    if not name:
        return None
    try:
        with open(name, encoding="utf-8") as source:
            data = json.load(source)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ManagedError(f"managed policy cannot be loaded: {exc}") from None
    return validate(data)


def _object(value: Any, fields: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise ManagedError(f"{label} must contain exactly: {', '.join(sorted(fields))}")
    return value


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or any(ord(c) < 32 for c in value):
        raise ManagedError(f"{label} must be a non-empty trimmed string")
    return value


def _names(value: Any, label: str) -> list[str]:
    if (not isinstance(value, list) or not value
            or any(not isinstance(item, str) or not item or item != item.strip() for item in value)
            or len(set(value)) != len(value)):
        raise ManagedError(f"{label} must be a non-empty list of unique trimmed strings")
    return list(value)


def _origin(value: Any, label: str) -> str:
    raw = _string(value, label)
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ManagedError(f"{label} is invalid: {exc}") from None
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query
            or parsed.fragment or parsed.path not in ("", "/") or port is None or port == 0):
        raise ManagedError(f"{label} must be an explicit-port HTTPS origin")
    host = parsed.hostname
    if host != host.lower() or any(c in host for c in "_/\\"):
        raise ManagedError(f"{label} has a non-canonical host")
    return f"https://{host}:{port}"


def validate(data: Any) -> dict[str, Any]:
    """Validate the deliberately small synthetic schema; unknown fields and credential fields fail closed."""
    root = _object(data, {"schema_version", "policy_id", "model", "mcp_servers"}, "managed policy")
    if root["schema_version"] != 1 or isinstance(root["schema_version"], bool):
        raise ManagedError("managed policy schema_version must be 1")
    _string(root["policy_id"], "policy_id")
    model = _object(root["model"], {"endpoint", "protocol", "allowed_models", "token_audience"}, "model")
    model["endpoint"] = _origin(model["endpoint"], "model.endpoint")
    if model["protocol"] not in ("openai-responses", "anthropic", "openai-chat"):
        raise ManagedError("model.protocol is not supported")
    model["allowed_models"] = _names(model["allowed_models"], "model.allowed_models")
    _string(model["token_audience"], "model.token_audience")
    servers = root["mcp_servers"]
    if not isinstance(servers, dict) or not servers:
        raise ManagedError("mcp_servers must be a non-empty object")
    clean_servers = {}
    for name, value in servers.items():
        _string(name, "MCP server name")
        server = _object(value, {"endpoint", "allowed_tools", "token_audience"}, f"mcp_servers.{name}")
        server["endpoint"] = _origin(server["endpoint"], f"mcp_servers.{name}.endpoint")
        server["allowed_tools"] = _names(server["allowed_tools"], f"mcp_servers.{name}.allowed_tools")
        _string(server["token_audience"], f"mcp_servers.{name}.token_audience")
        clean_servers[name] = server
    return {"schema_version": 1, "policy_id": root["policy_id"], "model": model, "mcp_servers": clean_servers}


def effective_model(policy: Mapping[str, Any], candidate: Mapping[str, Any],
                    requested_model: Any = None) -> dict[str, Any]:
    """Overlay only policy routing onto a candidate; reject attempts to supply alternate route objects."""
    managed = policy["model"]
    for field in ROUTING_FIELDS - {"mcp_servers", *GENERATED_FIELDS}:
        if field not in candidate:
            continue
        expected = {"provider": managed["protocol"], "api_base": managed["endpoint"], "api_key_env": None,
                    "auth": "entra-broker", "gateway": None}.get(field, None)
        if field in ("provider", "api_base", "api_key_env", "auth", "gateway"):
            if type(candidate[field]) is not type(expected) or candidate[field] != expected:
                raise ManagedError(f"{field} cannot override managed model policy")
        elif candidate[field] not in (None, {}, []):
            raise ManagedError(f"{field} cannot override managed model policy")
    model = requested_model if requested_model is not None else candidate.get("model", managed["allowed_models"][0])
    if model not in managed["allowed_models"]:
        raise ManagedError("model is not allowed by managed policy")
    return {"provider": managed["protocol"], "model": model, "api_base": managed["endpoint"],
            "api_key_env": None, "auth": "entra-broker", "gateway": None,
            "managed_policy_id": policy["policy_id"], "managed_token_audience": managed["token_audience"]}


def enforce_session(policy: Mapping[str, Any], candidate: Mapping[str, Any]) -> None:
    """Revalidate a loaded/new session without trusting its saved route or connection snapshot."""
    effective_model(policy, candidate, candidate.get("model"))
    if "managed_policy_id" in candidate and candidate["managed_policy_id"] != policy["policy_id"]:
        raise ManagedError("session belongs to a different managed policy")
    if ("managed_token_audience" in candidate
            and candidate["managed_token_audience"] != policy["model"]["token_audience"]):
        raise ManagedError("session token audience does not match managed policy")
    servers = candidate.get("mcp_servers")
    if servers is None:
        return
    expected = mcp_servers(policy)
    if servers != expected:
        raise ManagedError("session mcp_servers cannot override managed policy")


def mcp_servers(policy: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Build transport specs only from policy; callers cannot supply URLs, commands, headers, or environment."""
    return {name: {"url": server["endpoint"], "managed_policy_id": policy["policy_id"],
                   "managed_token_audience": server["token_audience"], "managed_tools": list(server["allowed_tools"])}
            for name, server in policy["mcp_servers"].items()}


def allow_mcp_transport(policy: Mapping[str, Any], server: Any, spec: Mapping[str, Any]) -> None:
    """Require the exact policy server, endpoint, and audience before constructing a transport."""
    if not isinstance(server, str) or server not in policy["mcp_servers"]:
        raise ManagedError("MCP server is not allowed by managed policy")
    managed = policy["mcp_servers"][server]
    if spec.get("url") != managed["endpoint"] or spec.get("command") or spec.get("headers") or spec.get("env"):
        raise ManagedError("MCP transport does not match managed policy")
    if (spec.get("managed_policy_id") != policy["policy_id"]
            or spec.get("managed_token_audience") != managed["token_audience"]):
        raise ManagedError("MCP credential binding does not match managed policy")


def allow_mcp_call(policy: Mapping[str, Any], server: Any, tool: Any, spec: Mapping[str, Any]) -> None:
    """Require both the exact managed transport and an explicitly allowed tool at the final call boundary."""
    allow_mcp_transport(policy, server, spec)
    if not isinstance(tool, str) or not tool or tool not in policy["mcp_servers"][server]["allowed_tools"]:
        raise ManagedError("MCP tool is not allowed by managed policy")


def check_setting(policy: Mapping[str, Any], key: str, value: Any) -> None:
    """Block writes that would alter managed routes; ordinary display/theme preferences remain unchanged."""
    if key == "model":
        if value not in policy["model"]["allowed_models"]:
            raise ManagedError("model is not allowed by managed policy")
    elif key in ROUTING_FIELDS:
        raise ManagedError(f"{key} cannot be changed in managed mode")

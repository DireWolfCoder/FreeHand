"""Fail-closed effective-config contracts for a future managed Freehand mode.

This synthetic resolver is not connected to session.py, connections.py, mcp.py, or Electron. It models their routing
fields and proves user configuration, environment, CLI overrides and resumed snapshots cannot widen machine policy.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from .policy import PolicyError, allowed_mcp_tool, allowed_model, validate_policy

# Only preferences that cannot select a destination, identity, credential, transport, or executable.
USER_PREFERENCES = frozenset({
    "reasoning_effort", "bash_timeout_s", "shell_environment_policy", "retry_budget_s", "request_max_retries",
    "stream_max_retries", "unbounded_connection_retries", "stream_idle_timeout_ms", "compaction", "progress_updates",
    "next_question", "send_reasoning", "image_max_bytes", "cache_keepalive_s", "cache_keepalive_max",
})
MODEL_ROUTING_FIELDS = frozenset({
    "provider", "model", "api_base", "api_key_env", "auth", "gateway", "request_extra", "service_tier",
    "model_options", "model_defaults", "model_fallbacks", "accounts", "connection_id", "active_connection",
    "connections", "token_audience", "headers",
})
MCP_TRANSPORT_FIELDS = frozenset({"command", "args", "cwd", "env", "url", "headers", "token_audience"})
CONTAINER_FIELDS = frozenset({"model_config", "mcp_servers"})
ENVIRONMENT_ROUTING_FIELDS = frozenset({
    "FREEHAND_BIN", "FREEHAND_HOME", "FREEHAND_AUTH_BASE", "FREEHAND_SESSION", "HTTPS_PROXY", "HTTP_PROXY",
    "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
})


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PolicyError(f"{label} must be an object")
    return value


def _same(candidate: Any, managed: Any, label: str) -> None:
    # JSON semantics: bool is not 1, and objects/lists must match exactly rather than being merged.
    if type(candidate) is not type(managed) or candidate != managed:
        raise PolicyError(f"{label} attempts to override managed policy")


def _model_defaults(policy: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "provider": policy["model"]["protocol"],
        "model": policy["model"]["allowed_models"][0],
        "api_base": policy["model"]["endpoint"],
        "auth": "entra-broker",
        "api_key_env": None,
        "gateway": None,
        "token_audience": policy["model"]["token_audience"],
    }


def _mcp_defaults(policy: Mapping[str, Any]) -> dict[str, Any]:
    return {
        name: {"url": server["endpoint"], "tools": list(server["allowed_tools"]),
               "token_audience": server["token_audience"]}
        for name, server in policy["mcp"]["servers"].items()
    }


def _check_model(candidate: Mapping[str, Any], managed: Mapping[str, Any], policy: Mapping[str, Any],
                 label: str) -> None:
    for field in MODEL_ROUTING_FIELDS:
        if field not in candidate:
            continue
        if field == "model":
            try:
                allowed_model(policy, candidate[field])
            except PolicyError:
                raise PolicyError(f"{label}.model is not allowed by managed policy") from None
        elif field in ("request_extra", "model_options", "model_defaults", "model_fallbacks", "accounts",
                       "connections"):
            if candidate[field] not in (None, {}, []):
                raise PolicyError(f"{label}.{field} is disabled in managed mode")
        elif field in ("active_connection", "connection_id"):
            raise PolicyError(f"{label}.{field} cannot select another connection in managed mode")
        else:
            _same(candidate[field], managed.get(field), f"{label}.{field}")


def _check_mcp(candidate: Mapping[str, Any], managed: Mapping[str, Any], policy: Mapping[str, Any],
               label: str, *, preferences: bool) -> dict[str, Any]:
    if "mcp_servers" not in candidate:
        return deepcopy(dict(managed))
    supplied = _mapping(candidate["mcp_servers"], f"{label}.mcp_servers")
    if set(supplied) - set(managed):
        raise PolicyError(f"{label}.mcp_servers contains an unapproved server")
    result = deepcopy(dict(managed))
    for name, value in supplied.items():
        item_label = f"{label}.mcp_servers.{name}"
        spec = _mapping(value, item_label)
        allowed_fields = {"tools"} if preferences else {"url", "tools", "token_audience", "enabled"}
        if set(spec) - allowed_fields or set(spec) & MCP_TRANSPORT_FIELDS - ({"url", "token_audience"}
                                                                            if not preferences else set()):
            raise PolicyError(f"{item_label} attempts to set an unmanaged MCP transport or credential")
        if not preferences:
            for field in ("url", "token_audience"):
                if field in spec:
                    _same(spec[field], managed[name][field], f"{item_label}.{field}")
            if "enabled" in spec and spec["enabled"] is not True:
                raise PolicyError(f"{item_label}.enabled must be true or omitted")
        if "tools" in spec:
            tools = spec["tools"]
            if not isinstance(tools, list):
                raise PolicyError(f"{item_label}.tools must be a list")
            try:
                unique = len(set(tools)) == len(tools)
            except TypeError:
                unique = False
            if not unique:
                raise PolicyError(f"{item_label}.tools must contain unique strings")
            for tool in tools:
                try:
                    allowed_mcp_tool(policy, name, tool)
                except PolicyError:
                    raise PolicyError(f"{item_label}.tools contains an unapproved tool") from None
            result[name]["tools"] = list(tools)
    return result


def resolve_effective_config(policy_data: Mapping[str, Any], *, user_config: Any = None,
                             environment: Any = None, cli_overrides: Any = None,
                             resumed_config: Any = None) -> dict[str, Any]:
    """Return managed routing plus safe new-session preferences, or raise without a partial result.

    Every source is checked independently, so a matching value in one source cannot launder a hostile value in a
    resumed snapshot. Users may select an allowed model and narrow MCP tools; they may not add transports, profiles,
    credentials, proxy settings, headers, or endpoints. Resumed snapshots supply no preferences.
    """
    policy = validate_policy(policy_data)
    sources = {
        "user_config": _mapping({} if user_config is None else user_config, "user_config"),
        "cli_overrides": _mapping({} if cli_overrides is None else cli_overrides, "cli_overrides"),
        "resumed_config": _mapping({} if resumed_config is None else resumed_config, "resumed_config"),
    }
    environment = _mapping({} if environment is None else environment, "environment")
    managed_model, managed_mcp = _model_defaults(policy), _mcp_defaults(policy)

    for field in ENVIRONMENT_ROUTING_FIELDS:
        if field in environment:
            raise PolicyError(f"environment.{field} is not allowed in managed mode")
    for key in environment:
        if not isinstance(key, str):
            raise PolicyError("environment variable names must be strings")
        if any(marker in key.upper() for marker in ("API_KEY", "ACCESS_TOKEN", "REFRESH_TOKEN", "CLIENT_SECRET")):
            raise PolicyError("environment must not provide managed routing credentials")

    for label, source in sources.items():
        # Nested model_config is accepted as the shape used by saved profiles; unknown containers are not merged.
        model = source.get("model_config", source)
        model = _mapping(model, f"{label}.model_config")
        allowed_fields = MODEL_ROUTING_FIELDS | CONTAINER_FIELDS | (USER_PREFERENCES if label == "user_config"
                                                                    else frozenset())
        unknown = set(model) - allowed_fields
        if unknown:
            raise PolicyError(f"{label} has unrecognized fields: {', '.join(sorted(map(str, unknown)))}")
        _check_model(model, managed_model, policy, label)
        _check_mcp(model, managed_mcp, policy, label, preferences=label == "user_config")
        if label == "resumed_config" and any(field in source for field in USER_PREFERENCES):
            raise PolicyError("resumed_config cannot supply preferences; revalidate against current policy")
        if "model_config" in source:
            if set(source) - {"model_config"}:
                raise PolicyError(f"{label} cannot mix model_config with top-level routing fields")
        elif "mcp_servers" in source and "mcp_servers" not in model:
            raise PolicyError(f"{label}.mcp_servers must be inside model_config")

    # Apply the sole user narrowing only after every source has passed; empty CLI/resumed sources cannot reset it.
    user_model = sources["user_config"].get("model_config", sources["user_config"])
    narrowed_mcp = _check_mcp(user_model, managed_mcp, policy, "user_config", preferences=True)
    requested = sources["cli_overrides"].get("model", sources["user_config"].get("model",
                                                                             managed_model["model"]))
    try:
        selected = allowed_model(policy, requested)
    except PolicyError:
        raise PolicyError("requested model is not allowed by managed policy") from None
    return {
        "policy_id": policy["policy_id"],
        "identity": deepcopy(policy["identity"]),
        "model": {**deepcopy(managed_model), "model": selected},
        "mcp_servers": narrowed_mcp,
        "user_preferences": {key: deepcopy(sources["user_config"][key])
                             for key in USER_PREFERENCES if key in sources["user_config"]},
    }

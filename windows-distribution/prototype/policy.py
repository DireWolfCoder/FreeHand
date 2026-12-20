"""Offline contracts for a proposed Windows distribution; not connected to the Freehand runtime.

Only synthetic configuration belongs here. This standard-library module can be tested on Linux, but successful tests
do not establish Windows packaging, identity, gateway, signing, or Intune behaviour.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Mapping
from urllib.parse import urlsplit

SCHEMA_VERSION = 1
POLICY_FILENAME = "freehand-enterprise-policy.json"
PROTOTYPE_STATE = "FreehandDistributionPrototype"
_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_SECRET_FIELD = re.compile(r"(?:api_?key|access_?token|refresh_?token|id_?token|client_?secret|password)",
                           re.IGNORECASE)


class PolicyError(ValueError):
    """The policy or cleanup request is malformed or outside the prototype's safety boundary."""


def _object(value: Any, label: str, allowed: set[str], required: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PolicyError(f"{label} must be an object")
    required = allowed if required is None else required
    unknown, missing = set(value) - allowed, required - set(value)
    if unknown:
        raise PolicyError(f"{label} has unknown fields: {', '.join(sorted(unknown))}")
    if missing:
        raise PolicyError(f"{label} is missing fields: {', '.join(sorted(missing))}")
    if any(not isinstance(key, str) for key in value):
        raise PolicyError(f"{label} field names must be strings")
    for key in value:
        if _SECRET_FIELD.search(key):
            raise PolicyError(f"{label}.{key} must not contain credential material")
    return dict(value)


def _string(value: Any, label: str) -> str:
    if (not isinstance(value, str) or not value or value != value.strip()
            or any(ord(character) < 32 for character in value)):
        raise PolicyError(f"{label} must be a non-empty, trimmed string without control characters")
    return value


def _names(value: Any, label: str, *, scopes: bool = False) -> list[str]:
    if not isinstance(value, list) or not value:
        raise PolicyError(f"{label} must be a non-empty list of unique names")
    for item in value:
        _string(item, label)
        if not scopes and not _NAME.fullmatch(item):
            raise PolicyError(f"{label} contains an invalid lowercase name")
    if len(set(value)) != len(value):
        raise PolicyError(f"{label} must not contain duplicates")
    return list(value)


def remote_origin(value: Any, label: str) -> str:
    """Return a canonical HTTPS origin; paths, credentials, query strings and loopback are forbidden."""
    raw = _string(value, label)
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise PolicyError(f"{label} is invalid: {exc}") from None
    host = parsed.hostname
    if port == 0:
        raise PolicyError(f"{label} must not use port zero")
    if (parsed.scheme != "https" or not host or parsed.username or parsed.password or parsed.query
            or parsed.fragment or parsed.path not in ("", "/")):
        raise PolicyError(f"{label} must be an HTTPS origin without credentials, path, query, or fragment")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    mapped = address.ipv4_mapped if address is not None and address.version == 6 else None
    # Private HTTPS gateways are valid when explicitly present in machine policy. Loopback is reserved for the
    # OAuth callback and Freehand's existing local UI, not a remote model or MCP dependency.
    if ((address is not None and (address.is_loopback or address.is_unspecified))
            or (mapped is not None and (mapped.is_loopback or mapped.is_unspecified))
            or host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")
            or host.endswith(".")
            or (address is None and (host.replace(".", "").isdigit() or host.lower().startswith("0x")
                                    or any(part.startswith("0") and part.isdigit() for part in host.split("."))))):
        raise PolicyError(f"{label} must not use a loopback, unspecified, or non-canonical numeric host")
    # urlsplit lowercases .hostname, so compare the original authority as well to reject non-canonical input.
    authority = raw.split("//", 1)[1].split("/", 1)[0]
    expected_authority = host if port is None else f"{host}:{port}"
    if ":" in host and not host.startswith("["):
        expected_authority = f"[{host}]" + (f":{port}" if port is not None else "")
    if authority != expected_authority or any(character in host for character in "_/\\"):
        raise PolicyError(f"{label} has an invalid or non-canonical host")
    return f"https://{host}:{port or 443}"


def loopback_redirect(value: Any) -> str:
    """Validate an HTTP loopback auth-code redirect; remote token and API endpoints still require HTTPS."""
    raw = _string(value, "identity.redirect_uri")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise PolicyError(f"identity.redirect_uri is invalid: {exc}") from None
    if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "::1")
            or parsed.path != "/auth/callback" or parsed.query or parsed.fragment or parsed.username
            or parsed.password or not port):
        raise PolicyError("identity.redirect_uri must be an explicit-port HTTP loopback /auth/callback URL")
    return raw


def _identity(value: Any) -> dict[str, Any]:
    identity = _object(value, "identity", {"mode", "tenant_id", "client_id", "redirect_uri", "scopes"})
    if identity["mode"] not in ("pkce-prototype", "wam-required"):
        raise PolicyError("identity.mode must be pkce-prototype or wam-required")
    for name in ("tenant_id", "client_id"):
        _string(identity[name], f"identity.{name}")
        if "REPLACE_" in identity[name]:
            raise PolicyError("identity placeholders must be replaced before validation")
    identity["redirect_uri"] = loopback_redirect(identity["redirect_uri"])
    identity["scopes"] = _names(identity["scopes"], "identity.scopes", scopes=True)
    return identity


def _model(value: Any) -> dict[str, Any]:
    model = _object(value, "model", {"endpoint", "protocol", "allowed_models", "token_audience"})
    model["endpoint"] = remote_origin(model["endpoint"], "model.endpoint")
    if model["protocol"] not in ("openai-responses", "anthropic", "openai-chat"):
        raise PolicyError("model.protocol is not supported")
    model["allowed_models"] = _names(model["allowed_models"], "model.allowed_models")
    model["token_audience"] = _string(model["token_audience"], "model.token_audience")
    return model


def _mcp(value: Any) -> dict[str, Any]:
    mcp = _object(value, "mcp", {"servers"})
    servers = mcp["servers"]
    if not isinstance(servers, dict) or not servers:
        raise PolicyError("mcp.servers must be a non-empty object")
    result = {}
    for name, item in servers.items():
        label = f"mcp.servers.{name}"
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise PolicyError("MCP server names must be lowercase letters, digits, _ or -")
        server = _object(item, label, {"endpoint", "allowed_tools", "token_audience"})
        server["endpoint"] = remote_origin(server["endpoint"], f"{label}.endpoint")
        server["allowed_tools"] = _names(server["allowed_tools"], f"{label}.allowed_tools")
        server["token_audience"] = _string(server["token_audience"], f"{label}.token_audience")
        result[name] = server
    return {"servers": result}


def validate_policy(data: Any) -> dict[str, Any]:
    """Return a canonical copy of a strict policy; never mutate the caller's object."""
    root = _object(data, "policy", {"schema_version", "policy_id", "identity", "model", "mcp"})
    if root["schema_version"] != SCHEMA_VERSION or isinstance(root["schema_version"], bool):
        raise PolicyError(f"policy.schema_version must be {SCHEMA_VERSION}")
    return {
        "schema_version": SCHEMA_VERSION,
        "policy_id": _string(root["policy_id"], "policy.policy_id"),
        "identity": _identity(root["identity"]),
        "model": _model(root["model"]),
        "mcp": _mcp(root["mcp"]),
    }


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise PolicyError("JSON contains a duplicate object key")
    return result


def _invalid_constant(value: str) -> None:
    raise PolicyError(f"invalid JSON number: {value}")


def load_policy(path: str | os.PathLike[str]) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as source:
            data = json.load(source, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PolicyError(f"cannot load policy: {exc}") from None
    return validate_policy(data)


def allowed_endpoint(policy: Mapping[str, Any], kind: str, name: str | None = None) -> str:
    """Resolve only policy endpoints; there is deliberately no arbitrary URL or user-config input."""
    if kind == "model" and name is None:
        return policy["model"]["endpoint"]
    if kind == "mcp" and isinstance(name, str) and name in policy["mcp"]["servers"]:
        return policy["mcp"]["servers"][name]["endpoint"]
    raise PolicyError("endpoint is not allowed by policy")


def allowed_model(policy: Mapping[str, Any], alias: Any) -> str:
    if not isinstance(alias, str) or alias not in policy["model"]["allowed_models"]:
        raise PolicyError("model alias is not allowed by policy")
    return alias


def allowed_mcp_tool(policy: Mapping[str, Any], server: Any, tool: Any) -> tuple[str, str]:
    servers = policy["mcp"]["servers"]
    if not isinstance(server, str) or server not in servers:
        raise PolicyError("MCP server is not allowed by policy")
    if not isinstance(tool, str) or tool not in servers[server]["allowed_tools"]:
        raise PolicyError("MCP tool is not allowed by policy")
    return server, tool


@dataclass(frozen=True)
class Token:
    """A process-local value whose repr and persistence contract exclude all credential fields."""

    value: str = field(repr=False)
    audience: str = field(repr=False)
    subject: str = field(repr=False)
    expires_at: float = field(repr=False)


class MemoryTokenBroker:
    """Process-local token storage with explicit clearing and no persistence API."""

    def __init__(self, clock=time.time) -> None:
        self._tokens: dict[tuple[str, str, str], Token] = {}
        self._clock = clock

    def put(self, subject: str, audience: str, purpose: str, value: str, expires_at: float) -> None:
        for label, item in (("subject", subject), ("audience", audience), ("purpose", purpose), ("token", value)):
            _string(item, label)
        if (not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool)
                or expires_at <= self._clock()):
            raise PolicyError("token expiry must be in the future")
        self._tokens[(subject, audience, purpose)] = Token(value, audience, subject, float(expires_at))

    def get(self, subject: str, audience: str, purpose: str) -> str:
        key = (subject, audience, purpose)
        token = self._tokens.get(key)
        if token is None:
            raise PolicyError("no in-memory token for this subject, audience, and purpose")
        if token.expires_at <= self._clock():
            self.clear(subject=subject, audience=audience, purpose=purpose)
            raise PolicyError("in-memory token has expired")
        return token.value

    def clear(self, subject: str | None = None, audience: str | None = None,
              purpose: str | None = None) -> int:
        keys = [key for key in self._tokens if ((subject is None or key[0] == subject)
                and (audience is None or key[1] == audience) and (purpose is None or key[2] == purpose))]
        for key in keys:
            self._tokens.pop(key, None)
        return len(keys)

    def __len__(self) -> int:
        return len(self._tokens)


def _safe_relative_path(value: Any) -> str:
    raw = _string(value, "manifest path")
    path = PureWindowsPath(raw)
    if path.is_absolute() or path.drive or path.root or ".." in path.parts or not path.parts:
        raise PolicyError("manifest paths must be relative and must not contain '..'")
    if any(part in ("", ".") for part in path.parts):
        raise PolicyError("manifest paths contain an empty or current-directory component")
    return PureWindowsPath(*path.parts).as_posix()


def load_manifest(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load explicit prototype-owned paths; no recursive or user-data deletion is represented."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PolicyError(f"cannot load uninstall manifest: {exc}") from None
    root = _object(data, "manifest", {"schema_version", "state_directory", "files", "directories"})
    if root["schema_version"] != 1 or isinstance(root["schema_version"], bool):
        raise PolicyError("manifest.schema_version must be 1")
    state = _string(root["state_directory"], "manifest.state_directory")
    if PureWindowsPath(state).name != state or state in (".", ".."):
        raise PolicyError("manifest.state_directory must be one directory name")
    if not isinstance(root["files"], list) or not isinstance(root["directories"], list):
        raise PolicyError("manifest files and directories must be lists")
    files = [_safe_relative_path(item) for item in root["files"]]
    directories = [_safe_relative_path(item) for item in root["directories"]]
    if len(set(files)) != len(files) or len(set(directories)) != len(directories) or set(files) & set(directories):
        raise PolicyError("manifest paths must be unique and must not be both files and directories")
    return {"schema_version": 1, "state_directory": state, "files": files, "directories": directories}


def _contained_target(state: Path, relative: str) -> tuple[Path, bool]:
    """Return a target and whether an intermediate link makes it unsafe to access."""
    current = state
    parts = Path(relative).parts
    for part in parts[:-1]:
        current = current / part
        try:
            if current.is_symlink():
                return current / parts[-1], False
        except OSError:
            return current / parts[-1], False
    return state / relative, True


def cleanup_prototype_state(state_parent: str | os.PathLike[str], manifest_path: str | os.PathLike[str],
                            *, remove_user_data: bool = False) -> dict[str, Any]:
    """Remove only empty/manifest-owned prototype state, without following links or deleting user data."""
    if remove_user_data:
        raise PolicyError("this prototype never deletes user conversations, settings, or credentials")
    manifest = load_manifest(manifest_path)
    parent, state = Path(state_parent), Path(state_parent) / manifest["state_directory"]
    if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
        raise PolicyError("state parent must be a real directory, not a link")
    removed_files: list[str] = []
    removed_directories: list[str] = []
    retained: set[str] = set()
    if state.is_symlink():
        # Unlink the link itself, but never traverse it to reach manifest children.
        state.unlink()
        return {"removed_files": ["."], "removed_directories": [], "retained": [], "user_data_removed": False}
    for relative in manifest["files"]:
        target, safe = _contained_target(state, relative)
        if not safe:
            retained.add(relative)
            continue
        try:
            if target.is_symlink() or target.is_file():
                target.unlink()
                removed_files.append(relative)
            elif target.exists():
                retained.add(relative)
        except FileNotFoundError:
            pass
    for relative in sorted(manifest["directories"], key=lambda item: len(Path(item).parts), reverse=True):
        target, safe = _contained_target(state, relative)
        if not safe:
            retained.add(relative)
            continue
        try:
            if target.is_symlink():
                target.unlink()
                removed_files.append(relative)
            elif target.is_dir():
                target.rmdir()  # Non-empty directories fail closed; recursive deletion is intentionally absent.
                removed_directories.append(relative)
            elif target.exists():
                retained.add(relative)
        except OSError:
            if target.exists() or target.is_symlink():
                retained.add(relative)
    try:
        if state.is_dir():
            state.rmdir()
            removed_directories.append(".")
        elif state.exists():
            retained.add(".")
    except OSError:
        retained.add(".")
    return {"removed_files": removed_files, "removed_directories": removed_directories,
            "retained": sorted(retained), "user_data_removed": False}

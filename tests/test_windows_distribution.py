"""Synthetic offline tests for the non-deploying Windows distribution prototype."""
from __future__ import annotations

import copy
import json
import os
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

REPOSITORY = Path(__file__).resolve().parents[1]
ROOT = REPOSITORY / "windows-distribution"
sys.path.insert(0, str(ROOT))
from prototype import broker as broker_module, managed_config, policy



def synthetic_policy():
    return {
        "schema_version": 1,
        "policy_id": "synthetic-windows-prototype-v1",
        "identity": {
            "mode": "pkce-prototype",
            "tenant_id": "00000000-0000-0000-0000-000000000001",
            "client_id": "00000000-0000-0000-0000-000000000002",
            "redirect_uri": "http://127.0.0.1:14550/auth/callback",
            "scopes": ["openid", "api://synthetic-model/.default", "api://synthetic-mcp/.default"],
        },
        "model": {
            "endpoint": "https://bifrost.synthetic.invalid",
            "protocol": "openai-responses",
            "allowed_models": ["approved-model"],
            "token_audience": "api://synthetic-model",
        },
        "mcp": {
            "servers": {
                "help": {
                    "endpoint": "https://mcp.synthetic.invalid:8443",
                    "allowed_tools": ["search_articles", "get_article"],
                    "token_audience": "api://synthetic-mcp",
                },
            },
        },
    }


class PolicyValidationTests(unittest.TestCase):
    def test_synthetic_policy_is_canonical_and_does_not_mutate_input(self):
        original = synthetic_policy()
        original["model"]["endpoint"] += "/"
        before = copy.deepcopy(original)
        loaded = policy.validate_policy(original)
        self.assertEqual(original, before)
        self.assertEqual(loaded["model"]["endpoint"], "https://bifrost.synthetic.invalid:443")
        self.assertEqual(loaded["mcp"]["servers"]["help"]["endpoint"], "https://mcp.synthetic.invalid:8443")

    def test_example_contains_no_real_or_placeholder_credentials(self):
        example = ROOT / "examples" / "synthetic-policy.json"
        loaded = policy.load_policy(example)
        self.assertEqual(loaded["identity"]["mode"], "pkce-prototype")
        serialized = example.read_text().lower()
        for marker in ("replace_with", "begin private key", "client_secret", "access_token", "refresh_token"):
            self.assertNotIn(marker, serialized)

    def test_unknown_missing_and_secret_fields_fail_closed(self):
        cases = []
        unknown = synthetic_policy()
        unknown["model"]["user_endpoint"] = "https://attacker.invalid"
        cases.append(unknown)
        missing = synthetic_policy()
        del missing["model"]["allowed_models"]
        cases.append(missing)
        secret = synthetic_policy()
        secret["model"]["api_key"] = "synthetic-but-forbidden"
        cases.append(secret)
        wrong_version = synthetic_policy()
        wrong_version["schema_version"] = True
        cases.append(wrong_version)
        placeholder = synthetic_policy()
        placeholder["identity"]["client_id"] = "REPLACE_WITH_CLIENT_ID"
        cases.append(placeholder)
        for candidate in cases:
            with self.subTest(candidate=candidate):
                with self.assertRaises(policy.PolicyError):
                    policy.validate_policy(candidate)

    def test_duplicate_keys_and_non_finite_json_are_rejected(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text('{"schema_version": 1, "schema_version": 2}')
            with self.assertRaisesRegex(policy.PolicyError, "duplicate"):
                policy.load_policy(path)
            path.write_text('{"schema_version": NaN}')
            with self.assertRaisesRegex(policy.PolicyError, "invalid JSON number"):
                policy.load_policy(path)

    def test_invalid_identity_redirects_are_rejected(self):
        for redirect in (
            "https://127.0.0.1:14550/auth/callback",
            "http://example.invalid/auth/callback",
            "http://localhost:14550/auth/callback",
            "http://127.0.0.1/auth/callback",
            "http://127.0.0.1:14550/other",
            "http://127.0.0.1:14550/auth/callback?code=synthetic",
            "http://user@127.0.0.1:14550/auth/callback",
        ):
            candidate = synthetic_policy()
            candidate["identity"]["redirect_uri"] = redirect
            with self.subTest(redirect=redirect):
                with self.assertRaises(policy.PolicyError):
                    policy.validate_policy(candidate)

    def test_malformed_name_collections_raise_policy_errors(self):
        for value in ([{}], [["nested"]], [None], ["duplicate", "duplicate"]):
            candidate = synthetic_policy()
            candidate["model"]["allowed_models"] = value
            with self.subTest(value=value):
                with self.assertRaises(policy.PolicyError):
                    policy.validate_policy(candidate)


class EndpointAllowlistTests(unittest.TestCase):
    def setUp(self):
        self.policy = policy.validate_policy(synthetic_policy())

    def test_only_exact_policy_origins_models_servers_and_tools_are_allowed(self):
        self.assertEqual(policy.allowed_endpoint(self.policy, "model"),
                         "https://bifrost.synthetic.invalid:443")
        self.assertEqual(policy.allowed_endpoint(self.policy, "mcp", "help"),
                         "https://mcp.synthetic.invalid:8443")
        self.assertEqual(policy.allowed_model(self.policy, "approved-model"), "approved-model")
        self.assertEqual(policy.allowed_mcp_tool(self.policy, "help", "get_article"), ("help", "get_article"))
        for operation in (
            lambda: policy.allowed_endpoint(self.policy, "model", "https://attacker.invalid"),
            lambda: policy.allowed_endpoint(self.policy, "mcp", "other"),
            lambda: policy.allowed_model(self.policy, "unapproved-model"),
            lambda: policy.allowed_model(self.policy, ["approved-model"]),
            lambda: policy.allowed_mcp_tool(self.policy, "help", "delete_article"),
            lambda: policy.allowed_mcp_tool(self.policy, "other", "get_article"),
            lambda: policy.allowed_endpoint(self.policy, "mcp", ["help"]),
            lambda: policy.allowed_mcp_tool(self.policy, ["help"], "get_article"),
        ):
            with self.assertRaises(policy.PolicyError):
                operation()

    def test_private_https_gateway_is_allowed_only_when_explicitly_in_policy(self):
        candidate = synthetic_policy()
        candidate["model"]["endpoint"] = "https://10.20.30.40:8443"
        loaded = policy.validate_policy(candidate)
        self.assertEqual(policy.allowed_endpoint(loaded, "model"), "https://10.20.30.40:8443")
        self.assertEqual(policy.allowed_endpoint(self.policy, "model"),
                         "https://bifrost.synthetic.invalid:443")

    def test_remote_endpoints_reject_userinfo_paths_http_loopback_and_noncanonical_hosts(self):
        for url in (
            "http://bifrost.synthetic.invalid",
            "https://user:pass@bifrost.synthetic.invalid",
            "https://bifrost.synthetic.invalid/v1",
            "https://bifrost.synthetic.invalid?tenant=other",
            "https://127.0.0.1:4000",
            "https://localhost:4000",
            "https://BIFROST.synthetic.invalid",
            "https://bifrost_synthetic.invalid",
            "https://bifrost.synthetic.invalid:99999",
            "https://bifrost.synthetic.invalid:0",
            "https://127.1",
            "https://2130706433",
            "https://0177.0.0.1",
            "https://0x7f.0.0.1",
            "https://0x7f000001",
            "https://[::ffff:127.0.0.1]",
        ):
            with self.subTest(url=url):
                with self.assertRaises(policy.PolicyError):
                    policy.remote_origin(url, "test endpoint")


class MemoryTokenTests(unittest.TestCase):
    def test_tokens_are_per_subject_audience_and_purpose_and_never_repr(self):
        now = [1000.0]
        broker = policy.MemoryTokenBroker(clock=lambda: now[0])
        broker.put("user-a", "model", "access", "synthetic-a-model", 1100)
        broker.put("user-a", "mcp", "access", "synthetic-a-mcp", 1100)
        broker.put("user-b", "model", "access", "synthetic-b-model", 1100)
        self.assertEqual(broker.get("user-a", "model", "access"), "synthetic-a-model")
        self.assertEqual(broker.get("user-a", "mcp", "access"), "synthetic-a-mcp")
        self.assertEqual(broker.get("user-b", "model", "access"), "synthetic-b-model")
        with self.assertRaises(policy.PolicyError):
            broker.get("user-b", "mcp", "access")
        representation = repr(broker._tokens)
        self.assertNotIn("synthetic-a-model", representation)
        self.assertNotIn("synthetic-b-model", representation)
        self.assertFalse(hasattr(broker, "save"))
        self.assertFalse(hasattr(broker, "load"))

    def test_token_operations_do_not_use_file_or_environment_persistence(self):
        broker = policy.MemoryTokenBroker(clock=lambda: 1000)
        environment = dict(os.environ)
        with (mock.patch("builtins.open", side_effect=AssertionError("unexpected file open")),
              mock.patch("os.open", side_effect=AssertionError("unexpected file descriptor")),
              mock.patch.object(policy.Path, "write_text", side_effect=AssertionError("unexpected file write")),
              mock.patch.object(policy.Path, "mkdir", side_effect=AssertionError("unexpected directory write"))):
            broker.put("user-a", "model", "access", "synthetic-token", 1001)
            self.assertEqual(broker.get("user-a", "model", "access"), "synthetic-token")
            broker.clear()
        self.assertEqual(dict(os.environ), environment)

    def test_expiry_and_explicit_clear_remove_access_without_touching_disk(self):
        now = [1000.0]
        broker = policy.MemoryTokenBroker(clock=lambda: now[0])
        with TemporaryDirectory() as directory:
            before = set(Path(directory).iterdir())
            broker.put("user-a", "model", "access", "synthetic-token", 1001)
            now[0] = 1001
            with self.assertRaisesRegex(policy.PolicyError, "expired"):
                broker.get("user-a", "model", "access")
            self.assertEqual(len(broker), 0)
            self.assertEqual(set(Path(directory).iterdir()), before)
        broker.put("user-a", "model", "access", "synthetic-token", 2000)
        broker.put("user-a", "mcp", "access", "synthetic-token-2", 2000)
        self.assertEqual(broker.clear(subject="user-a", audience="model"), 1)
        self.assertEqual(len(broker), 1)
        self.assertEqual(broker.clear(), 1)
        self.assertEqual(len(broker), 0)

    def test_invalid_or_already_expired_tokens_are_not_accepted(self):
        broker = policy.MemoryTokenBroker(clock=lambda: 1000)
        for expiry in (1000, 999, True, "1001"):
            with self.subTest(expiry=expiry):
                with self.assertRaises(policy.PolicyError):
                    broker.put("user", "audience", "access", "synthetic", expiry)
        with self.assertRaises(policy.PolicyError):
            broker.put("user", "audience", "access", "", 1001)


class EffectiveConfigTests(unittest.TestCase):
    def setUp(self):
        self.policy = synthetic_policy()

    def resolve(self, **kwargs):
        return managed_config.resolve_effective_config(self.policy, **kwargs)

    def test_policy_wins_and_safe_preferences_and_narrowing_survive(self):
        effective = self.resolve(
            user_config={
                "model": "approved-model",
                "api_base": "https://bifrost.synthetic.invalid:443",
                "provider": "openai-responses",
                "auth": "entra-broker",
                "api_key_env": None,
                "gateway": None,
                "reasoning_effort": "high",
                "mcp_servers": {"help": {"tools": ["get_article"]}},
            },
            environment={"UNRELATED_SETTING": "synthetic"},
            cli_overrides={"model": "approved-model"},
            resumed_config={"model": "approved-model", "api_base": "https://bifrost.synthetic.invalid:443"},
        )
        self.assertEqual(effective["model"]["api_base"], "https://bifrost.synthetic.invalid:443")
        self.assertEqual(effective["model"]["auth"], "entra-broker")
        self.assertIsNone(effective["model"]["api_key_env"])
        self.assertEqual(effective["mcp_servers"]["help"]["tools"], ["get_article"])
        self.assertEqual(effective["user_preferences"], {"reasoning_effort": "high"})
        self.assertNotIn("token_audience", effective["user_preferences"])

    def test_user_environment_cli_and_resumed_session_cannot_widen_routes(self):
        hostile = [
            {"user_config": {"api_base": "https://attacker.invalid"}},
            {"user_config": {"provider": "anthropic"}},
            {"user_config": {"auth": "api_key"}},
            {"user_config": {"api_key_env": "ATTACKER_KEY"}},
            {"user_config": {"gateway": {"api_base": "https://attacker.invalid"}}},
            {"user_config": {"model": "unapproved-model"}},
            {"user_config": {"request_extra": {"headers": {"Authorization": "Bearer synthetic"}}}},
            {"user_config": {"model_options": {"approved-model": {"api_base": "https://attacker.invalid"}}}},
            {"user_config": {"connections": {"other": {"config": {"api_base": "https://attacker.invalid"}}}}},
            {"user_config": {"active_connection": "other"}},
            {"cli_overrides": {"api_base": "https://attacker.invalid"}},
            {"cli_overrides": {"model": "unapproved-model"}},
            {"environment": {"HTTPS_PROXY": "http://attacker.invalid:8080"}},
            {"environment": {"FREEHAND_AUTH_BASE": "https://attacker.invalid"}},
            {"environment": {"FREEHAND_BIN": "C:/attacker/freehand.exe"}},
            {"environment": {"SYNTHETIC_API_KEY": "not-a-real-credential"}},
            {"resumed_config": {"api_base": "https://attacker.invalid"}},
            {"resumed_config": {"model": "unapproved-model"}},
            {"resumed_config": {"gateway": {"api_base": "https://attacker.invalid"}}},
            {"resumed_config": {"reasoning_effort": "low"}},
            {"resumed_config": {"model_config": {"api_base": "https://attacker.invalid"}}},
        ]
        for kwargs in hostile:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(policy.PolicyError):
                    self.resolve(**kwargs)

    def test_mcp_transport_credentials_servers_and_tools_cannot_be_added(self):
        hostile_servers = [
            {"other": {"url": "https://attacker.invalid"}},
            {"help": {"url": "https://attacker.invalid"}},
            {"help": {"command": "attacker", "args": []}},
            {"help": {"headers": {"Authorization": "Bearer synthetic"}}},
            {"help": {"env": {"TOKEN": "synthetic"}}},
            {"help": {"token_audience": "attacker"}},
            {"help": {"tools": ["delete_article"]}},
            {"help": {"tools": ["get_article", "get_article"]}},
            {"help": {"tools": [{}]}},
        ]
        for servers in hostile_servers:
            for source in ("user_config", "cli_overrides", "resumed_config"):
                with self.subTest(source=source, servers=servers):
                    with self.assertRaises(policy.PolicyError):
                        self.resolve(**{source: {"mcp_servers": servers}})

    def test_matching_saved_profile_cannot_launder_another_hostile_source(self):
        matching = {"model_config": {"model": "approved-model",
                                     "api_base": "https://bifrost.synthetic.invalid:443",
                                     "mcp_servers": {"help": {"tools": ["get_article"]}}}}
        effective = self.resolve(user_config=matching)
        self.assertEqual(effective["model"]["model"], "approved-model")
        self.assertEqual(effective["mcp_servers"]["help"]["tools"], ["get_article"])
        with self.assertRaises(policy.PolicyError):
            self.resolve(user_config=matching, resumed_config={"api_base": "https://attacker.invalid"})
        with self.assertRaises(policy.PolicyError):
            self.resolve(user_config={"model_config": matching["model_config"], "mcp_servers": {}})

    def test_unknown_fields_are_rejected_instead_of_ignored(self):
        for source in ("user_config", "cli_overrides", "resumed_config"):
            for field in ("unknown_route", "mcp_server", "proxy", "credentials", "model_config_extra"):
                with self.subTest(source=source, field=field):
                    with self.assertRaises(policy.PolicyError):
                        self.resolve(**{source: {field: "synthetic"}})
        with self.assertRaises(policy.PolicyError):
            self.resolve(user_config={"model_config": {"unknown_nested": True}})

    def test_resolver_does_not_mutate_or_share_mutable_input(self):
        user = {"mcp_servers": {"help": {"tools": ["get_article"]}}, "compaction": {"enabled": False}}
        before = copy.deepcopy(user)
        effective = self.resolve(user_config=user)
        self.assertEqual(user, before)
        effective["mcp_servers"]["help"]["tools"].append("search_articles")
        effective["user_preferences"]["compaction"]["enabled"] = True
        self.assertEqual(user, before)
        self.assertEqual(self.resolve(user_config=user)["mcp_servers"]["help"]["tools"], ["get_article"])


class SyntheticBrokerTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.calls = []

        def acquire(subject, audience, purpose, generation):
            self.calls.append((subject, audience, purpose, generation))
            return {"value": f"synthetic-{subject}-{audience}-{generation}", "expires_at": self.now[0] + 60}

        self.broker = broker_module.SyntheticBroker(acquire, clock=lambda: self.now[0])

    def test_tokens_and_sessions_are_isolated_by_user_audience_and_purpose(self):
        first = self.broker.token("user-a", "model", "access")
        self.assertEqual(self.broker.token("user-a", "model", "access"), first)
        self.assertEqual(len(self.calls), 1, "a current grant is cached only in memory")
        other_audience = self.broker.token("user-a", "mcp", "access")
        other_user = self.broker.token("user-b", "model", "access")
        self.assertNotEqual(first, other_audience)
        self.assertNotEqual(first, other_user)
        self.broker.open_session("session-a", "user-a", "model", "access")
        self.broker.authorize("session-a", "user-a", "model", "access")
        for args in (("session-a", "user-b", "model", "access"),
                     ("session-a", "user-a", "mcp", "access"),
                     ("session-b", "user-a", "model", "access")):
            with self.subTest(args=args):
                with self.assertRaises(broker_module.RevokedGrant):
                    self.broker.authorize(*args)
        with self.assertRaises(policy.PolicyError):
            self.broker.open_session("session-a", "user-b", "model", "access")

    def test_revocation_invalidates_cached_tokens_and_existing_sessions(self):
        self.broker.token("user-a", "model", "access")
        self.broker.token("user-a", "mcp", "access")
        self.broker.token("user-b", "model", "access")
        self.broker.open_session("session-a", "user-a", "model", "access")
        self.assertEqual(self.broker.revoke("user-a", audience="model"), 1)
        with self.assertRaises(broker_module.RevokedGrant):
            self.broker.authorize("session-a", "user-a", "model", "access")
        renewed = self.broker.token("user-a", "model", "access")
        self.assertEqual(renewed, "synthetic-user-a-model-1")
        with self.assertRaises(broker_module.RevokedGrant):
            self.broker.authorize("session-a", "user-a", "model", "access")
        self.assertEqual(self.broker.token("user-a", "mcp", "access"), "synthetic-user-a-mcp-0")
        self.assertEqual(self.broker.token("user-b", "model", "access"), "synthetic-user-b-model-0")
        self.broker.open_session("session-new", "user-a", "model", "access")
        self.broker.authorize("session-new", "user-a", "model", "access")

    def test_revocation_before_first_token_invalidates_later_old_session(self):
        self.assertEqual(self.broker.revoke("user-a", "model", "access"), 0)
        # A revocation callback for a not-yet-seen key still advances its generation when acquisition begins.
        self.broker.token("user-a", "model", "access")
        self.assertEqual(self.broker.revoke("user-a", "model", "access"), 1)
        with self.assertRaises(broker_module.RevokedGrant):
            self.broker.open_session("old", "user-a", "model", "access")
        self.assertEqual(self.broker.token("user-a", "model", "access"), "synthetic-user-a-model-2")

    def test_concurrent_callers_share_one_acquisition(self):
        started = threading.Event()
        finish = threading.Event()
        calls = []

        def slow_acquire(subject, audience, purpose, generation):
            calls.append((subject, audience, purpose, generation))
            started.set()
            finish.wait(2)
            return {"value": "synthetic-shared", "expires_at": self.now[0] + 60}

        broker = broker_module.SyntheticBroker(slow_acquire, clock=lambda: self.now[0])
        results = []
        threads = [threading.Thread(target=lambda: results.append(broker.token("user-a", "model", "access")))
                   for _ in range(2)]
        threads[0].start()
        self.assertTrue(started.wait(1))
        threads[1].start()
        finish.set()
        for thread in threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(results, ["synthetic-shared", "synthetic-shared"])
        self.assertEqual(len(calls), 1)

    def test_broker_has_no_persistence_api_and_grant_repr_hides_token(self):
        value = self.broker.token("user-a", "model", "access")
        grant = self.broker._grants[("user-a", "model", "access")]
        self.assertNotIn(value, repr(grant))
        self.assertFalse(hasattr(self.broker, "save"))
        self.assertFalse(hasattr(self.broker, "load"))
        environment = dict(os.environ)
        with (mock.patch("builtins.open", side_effect=AssertionError("unexpected file open")),
              mock.patch("os.open", side_effect=AssertionError("unexpected file descriptor"))):
            self.broker.token("user-a", "model", "access")
            self.broker.revoke("user-a", "model", "access")
        self.assertEqual(dict(os.environ), environment)

    def test_revocation_during_acquire_cannot_repopulate_old_generation(self):
        started = threading.Event()
        finish = threading.Event()

        def slow_acquire(subject, audience, purpose, generation):
            started.set()
            finish.wait(2)
            return {"value": "synthetic-late-token", "expires_at": self.now[0] + 60}

        broker = broker_module.SyntheticBroker(slow_acquire, clock=lambda: self.now[0])
        result = []
        thread = threading.Thread(target=lambda: self._capture_token(broker, result))
        thread.start()
        self.assertTrue(started.wait(1))
        broker.revoke("user-a", "model", "access")
        finish.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(result), 1)
        self.assertIsInstance(result[0], broker_module.RevokedGrant)

    @staticmethod
    def _capture_token(broker, result):
        try:
            result.append(broker.token("user-a", "model", "access"))
        except Exception as error:
            result.append(error)

    def test_expiry_and_malformed_provider_responses_fail_closed(self):
        self.now[0] += 61
        with self.assertRaises(broker_module.RevokedGrant):
            self.broker.open_session("expired", "user-a", "model", "access")
        for response in (None, {}, {"value": "synthetic"}, {"value": "synthetic", "expires_at": True},
                         {"value": "", "expires_at": self.now[0] + 10}):
            broker = broker_module.SyntheticBroker(lambda *args: response, clock=lambda: self.now[0])
            with self.subTest(response=response):
                with self.assertRaises(policy.PolicyError):
                    broker.token("user-a", "model", "access")


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.parent = self.root / "state-parent"
        self.state = self.parent / policy.PROTOTYPE_STATE
        self.state.mkdir(parents=True)
        self.manifest = self.root / "manifest.json"
        self.write_manifest()

    def tearDown(self):
        self.temporary.cleanup()

    def write_manifest(self, **changes):
        data = {
            "schema_version": 1,
            "state_directory": policy.PROTOTYPE_STATE,
            "files": ["policy-cache.json", "nested/owned.txt"],
            "directories": ["nested"],
        }
        data.update(changes)
        self.manifest.write_text(json.dumps(data))

    def test_cleanup_removes_only_owned_files_and_preserves_user_data(self):
        (self.state / "policy-cache.json").write_text("synthetic non-secret policy cache")
        (self.state / "nested").mkdir()
        (self.state / "nested" / "owned.txt").write_text("synthetic")
        user_home = self.root / "user-freehand-home"
        user_home.mkdir()
        for name in ("config.json", "auth.json", "sessions"):
            target = user_home / name
            if name == "sessions":
                target.mkdir()
                (target / "conversation.json").write_text("preserve me")
            else:
                target.write_text("preserve me")
        result = policy.cleanup_prototype_state(self.parent, self.manifest)
        self.assertFalse(self.state.exists())
        self.assertEqual(result["retained"], [])
        self.assertFalse(result["user_data_removed"])
        self.assertEqual((user_home / "config.json").read_text(), "preserve me")
        self.assertEqual((user_home / "auth.json").read_text(), "preserve me")
        self.assertEqual((user_home / "sessions" / "conversation.json").read_text(), "preserve me")

    def test_cleanup_is_idempotent_and_refuses_user_data_deletion(self):
        first = policy.cleanup_prototype_state(self.parent, self.manifest)
        second = policy.cleanup_prototype_state(self.parent, self.manifest)
        self.assertEqual(first["retained"], [])
        self.assertEqual(second["removed_files"], [])
        with self.assertRaises(policy.PolicyError):
            policy.cleanup_prototype_state(self.parent, self.manifest, remove_user_data=True)

    def test_nonempty_or_unlisted_state_is_retained_and_reported(self):
        (self.state / "unlisted-user-data.txt").write_text("do not delete")
        result = policy.cleanup_prototype_state(self.parent, self.manifest)
        self.assertTrue((self.state / "unlisted-user-data.txt").exists())
        self.assertEqual(result["retained"], ["."])
        self.assertFalse(result["user_data_removed"])

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links unavailable")
    def test_cleanup_unlinks_a_listed_symlink_without_touching_its_target(self):
        outside = self.root / "outside.txt"
        outside.write_text("preserve me")
        os.symlink(outside, self.state / "policy-cache.json")
        result = policy.cleanup_prototype_state(self.parent, self.manifest)
        self.assertEqual(outside.read_text(), "preserve me")
        self.assertFalse((self.state / "policy-cache.json").exists())
        self.assertIn("policy-cache.json", result["removed_files"])

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links unavailable")
    def test_cleanup_does_not_traverse_a_symlinked_parent_or_state_directory(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "owned.txt").write_text("preserve me")
        (self.state / "nested").symlink_to(outside, target_is_directory=True)
        result = policy.cleanup_prototype_state(self.parent, self.manifest)
        self.assertEqual((outside / "owned.txt").read_text(), "preserve me")
        self.assertIn("nested/owned.txt", result["retained"])

        other_parent = self.root / "other-parent"
        other_parent.mkdir()
        (other_parent / policy.PROTOTYPE_STATE).symlink_to(outside, target_is_directory=True)
        result = policy.cleanup_prototype_state(other_parent, self.manifest)
        self.assertEqual((outside / "owned.txt").read_text(), "preserve me")
        self.assertTrue(outside.exists())
        self.assertFalse((other_parent / policy.PROTOTYPE_STATE).exists())

        linked_parent = self.root / "linked-parent"
        linked_parent.symlink_to(other_parent, target_is_directory=True)
        with self.assertRaises(policy.PolicyError):
            policy.cleanup_prototype_state(linked_parent, self.manifest)

    def test_manifest_rejects_traversal_absolute_paths_and_unknown_fields(self):
        for changes in (
            {"files": ["../outside.txt"]},
            {"files": ["C:/outside.txt"]},
            {"files": ["/tmp/outside.txt"]},
            {"state_directory": "../outside"},
            {"files": ["policy-cache.json", "policy-cache.json"]},
            {"files": ["nested"], "directories": ["nested"]},
            {"unexpected": True},
        ):
            self.write_manifest(**changes)
            with self.subTest(changes=changes):
                with self.assertRaises(policy.PolicyError):
                    policy.cleanup_prototype_state(self.parent, self.manifest)


class PackagingIsolationTests(unittest.TestCase):
    def test_prototype_is_not_activated_in_existing_desktop_or_release_configuration(self):
        repository = REPOSITORY
        package = (repository / "desktop" / "package.json").read_text()
        workflow = (repository / ".github" / "workflows" / "desktop-release.yml").read_text()
        bundle = (repository / "desktop" / "scripts" / "bundle-cli.sh").read_text()
        self.assertNotIn("windows-distribution", package + workflow + bundle)
        self.assertNotIn('"win"', package)
        fragment = (ROOT / "packaging" / "electron-builder.windows.prototype.yml").read_text()
        self.assertIn("INERT DESIGN FRAGMENT", fragment)
        self.assertIn("deleteAppDataOnUninstall: false", fragment)
        for script in ("Install-Policy-Prototype.ps1", "Uninstall-Prototype.ps1"):
            source = (ROOT / "packaging" / script).read_text()
            self.assertIn("changed = $false", source)
            self.assertNotIn("Remove-Item", source.replace("Remove-Item -Recurse -Force", ""))

if __name__ == "__main__":
    unittest.main()

# Windows distribution investigation and safe prototype

**Status: design and offline contracts only. Not a Windows build, signed installer, working OAuth integration,
approved Bifrost route, working MCP integration, Intune package, or employee rollout.**

The existing `start-freehand.cmd`/`.ps1` described in the delegation was not present in this worktree. Nothing here
uses or endorses that Benjamin-specific WSL launcher or its old bundle. The current `desktop/scripts/bundle-cli.sh`
builds a native, onedir PyInstaller CLI and smoke-tests `--version` in a temporary `FREEHAND_HOME`; it explicitly does
not copy a developer home, settings, or credentials. `desktop/package.json` currently packages macOS and Linux only,
and the release workflow has no Windows runner. The Electron shell expects `freehand web --background` on loopback.
Those facts are starting points, not evidence of Windows support.

## Minimal target architecture

Use the existing Electron shell and bundled native CLI; do not add WSL, a Windows service, a second web stack, or a
cloud-hosted Freehand control plane.

```text
Intune / approved manual installer
  -> per-machine signed app + administrators-controlled policy
       -> per-user Electron process
            -> existing 127.0.0.1 Freehand web UI (random port + local bearer token)
            -> per-user identity broker (WAM preferred; auth-code + PKCE fallback)
            -> server-policy-selected private HTTPS Bifrost route
            -> server-policy-selected private HTTPS MCP gateway
```

1. **Identity:** prefer Windows Web Account Manager (WAM) through MSAL so the signed-in Windows/Entra user gets a
   token without a client secret. If WAM cannot meet the gateway contract, use a native public client with
   authorization code + PKCE, `state`, `nonce`, exact loopback redirect, and system browser. The synthetic schema
   accepts HTTP only for `127.0.0.1`/`::1` OAuth callbacks. Token exchange and all remote APIs require HTTPS.
   Register no redirect or scope until the identity owner supplies the exact tenant, client, audience, and redirect.
2. **Tokens:** keep access tokens in the identity broker/process memory, scoped by user object ID, audience, and
   purpose. Do not write access or refresh tokens to `auth.json`, policy, environment, command lines, logs, crash
   reports, or transcripts. WAM token cache behavior and any refresh-token persistence require a separate Windows
   DPAPI/ACL design and tests; the in-memory prototype is not that implementation. Sign-out and process exit clear
   broker state. No static Bifrost or MCP key is accepted.
3. **Model route:** the machine policy selects one approved Bifrost/gateway origin, protocol, model alias list, and
   token audience. Freehand sends only the user's short-lived token for that audience. Bifrost/gateway validates
   user, group, alias, and route and holds any upstream provider credential. The desktop never receives that
   credential and cannot select an arbitrary provider URL or model alias. Network egress also restricts the host to
   the approved private gateway; application allowlisting alone is not a network boundary.
4. **MCP:** policy names exact gateway origins, server IDs, tool allowlists, and token audiences. A per-user gateway
   session binds token subject, Freehand session, server, grant revision, and exact tools. The gateway performs any
   delegated/OBO exchange and connector credential access. Unknown servers/tools, cross-user session resume, and
   revoked grants fail closed. Freehand's current user-controlled stdio `mcp_servers` configuration must be disabled
   or mediated in this managed mode; the prototype does not yet change it.
5. **Local service:** retain the current random-port loopback UI and per-process local token. Do not expose Bifrost,
   MCP, OAuth callbacks, or the Freehand UI on `0.0.0.0`, a LAN address, or a public ingress. A separate always-on
   Windows broker service is justified only if WAM/policy enforcement cannot safely live in the per-user process.
6. **Policy:** Intune or an elevated signed manual installer writes one versioned JSON policy to an
   administrators-only machine location. Standard users get read/execute only. At startup the app verifies file ACL,
   owner, signature/catalog trust, schema, and policy version, then builds effective configuration itself. Merely
   reading a JSON file from a user-writable location is not enforcement. User `config.json`, environment variables,
   CLI flags, saved connections, and session-resume data must not override managed endpoint, model, MCP, or auth
   policy. Existing sessions need revalidation because they retain connection snapshots.

This division keeps provider secrets at Bifrost/connectors and user credentials at Microsoft identity/the gateway.
The remaining large implementation item is a real enforcement adapter in Freehand; the offline validator alone does
not enforce anything.

## What is implemented here

- `prototype/policy.py`: standard-library strict JSON/schema validation, canonical HTTPS origin checks, exact model
  and MCP server/tool allowlist lookup, explicit private-IP gateway support, loopback callback validation, a
  process-local token broker with expiry and clearing, and manifest-limited cleanup.
- `prototype/managed_config.py`: the original **synthetic** effective-config resolver, retained as a design contract.
  A separate opt-in runtime implementation now exists in `src/freehand/runtime/managed.py`; see the enforcement note
  below. The synthetic resolver checks
  user config, environment, CLI overrides, saved `model_config` profiles, and resumed snapshots independently;
  unknown fields fail closed. Users can select an allowed model, retain explicitly safe preferences, and narrow MCP
  tools, but cannot add endpoints, profiles, gateways, credentials, headers, proxies, stdio commands, or tools.
- `prototype/broker.py`: a **synthetic, not MSAL/WAM** thread-safe in-memory adapter. It isolates grants by subject,
  audience, and purpose; single-flights concurrent acquisition; binds sessions to grant generations; and models
  revocation before first use, of existing sessions, and during in-flight acquisition using tombstones. It has no
  persistence API and its grant repr hides token values. This proves adapter contracts only, not real revocation.
- `desktop/launcher.js` and the existing `desktop/main.js`: native executable discovery now selects `freehand.exe`
  on Windows and `freehand` elsewhere, including the PyInstaller onedir location and Windows local venv layout.
  `startServer` directly spawns the executable with `["web", "--background"]`, without `cmd.exe`, Python, WSL, or a
  shell wrapper. Tests simulate `path.win32` on Linux and exercise the real `startServer` with a fake child process,
  including spaces and `&` in paths. Existing macOS/Linux names and development override behavior remain the default.
  Setting `FREEHAND_MANAGED_POLICY` disables `FREEHAND_BIN`, saved CLI picker, development venv, and PATH fallback so
  only the bundled executable is used; this flag is a prototype boundary, **not** a trusted policy loader or proof of
  enforcement. `launcher.js` is included in existing package files, but no Windows target was added.
- `examples/synthetic-policy.json`: reserved `.invalid` endpoints and all-zero synthetic identity IDs. It is not
  deployable and contains no credentials.
- `examples/uninstall-manifest.json`: explicit prototype-owned paths only.
- `tests/test_windows_distribution.py`: 33 offline synthetic tests, discovered by the repository's normal pytest
  configuration and also runnable with stdlib `unittest`. `tests/desktop_development.js` adds Windows discovery,
  managed override, and real `startServer` argument tests; `tests/test_desktop_workbench.py` now checks launcher
  behavior rather than the old source-text ordering.
- `packaging/electron-builder.windows.prototype.yml`: an **unreferenced** Electron Builder design fragment. It is not
  merged into `desktop/package.json`; it does not produce an installer.
- `packaging/Install-Policy-Prototype.ps1` and `Uninstall-Prototype.ps1`: inert examples that only report
  `changed=false`. They install nothing, stop nothing, delete nothing, and contact no service.

The token tests verify subject/audience/purpose isolation, expiry, explicit clearing, secret-free `repr`, and no
file/environment persistence API or file-write calls. This does not prove that a future MSAL/WAM cache, Python
runtime, crash dump, or child process cannot persist tokens. The cleanup tests verify idempotence, preservation of
user config/auth/sessions, refusal of recursive/user-data deletion, traversal rejection, and symlink/reparse-style
parent handling on Linux. Windows junctions, ACLs, locked files, and actual NSIS uninstall behavior remain untested.

## Implementation plan (each slice needs review and native tests)

1. **Freeze contracts:** identity owner, Bifrost owner, MCP owner, security/privacy, and endpoint owners approve the
   exact audiences, scopes, model alias/protocol, private DNS/IP and ports, MCP servers/tools, token lifetimes,
   revocation/leaver SLA, logging/retention, and test tenant/groups. Record data residency and subprocessor approval.
2. **Native bundle spike:** on Windows x64, make PyInstaller and Electron produce matching x64 binaries. Linux tests
   now cover `.exe`/onedir discovery and direct launch arguments, but a real Windows build must still verify CA
   handling, process shutdown, updater behavior, the bundled `--version`, local UI, and synthetic provider tests. Do
   not publish this spike or activate the inert NSIS fragment without that evidence.
3. **Managed configuration enforcement:** an opt-in runtime slice now loads `FREEHAND_MANAGED_POLICY` and enforces
   exact model/MCP routes at new-session creation, agent resume, live overrides, atomic config updates, settings
   writes, model fallback, MCP transport construction, tool listing, and tool calls. Managed HTTP/WebSocket transports
   ignore environment proxies and reject executable/auth/CA overrides. This is still a **synthetic policy file**, not
   a trusted machine-policy loader: ACL/signature/owner verification, policy rollback, real identity, and production
   deployment remain future work. Connect that trusted loader and test downgrade/tamper attempts on Windows; keep
   ordinary unmanaged behavior separate and explicit.
4. **Identity broker:** replace the synthetic acquisition callback with WAM/MSAL first, or PKCE only by approved
   decision. Validate issuer, tenant, audience, signature/claims, expiry, subject, nonce/state, and redirect. Bind
   tokens to the interactive user; prevent account switching mid-session. Test two users, wrong tenant/audience,
   expiry, refresh, sign-out, process restart, crash dumps, logs, child environment, and token non-persistence.
   Decide refresh caching separately.
5. **Bifrost adapter:** implement only the approved protocol and alias. Prove the gateway injects upstream auth,
   strips untrusted user headers, enforces entitlement/route/residency, and never returns provider credentials. Test
   streaming, errors, stop, retry, model discovery, and denied alias/URL. No live call before route approval.
6. **MCP adapter:** implement only policy-created remote gateway clients; disable arbitrary user stdio/remote MCP in
   managed mode. Prove exact `tools/list` and call grants, per-user isolation, OBO/delegation, revocation of active
   and future sessions, restart behavior, and audit metadata without prompts, arguments, tokens, or tool content.
7. **Packaging and policy deployment:** produce a signed per-machine NSIS/MSIX package chosen by the packaging owner;
   sign inner executables/DLLs and outer installer, timestamp, verify with `signtool`, scan, and record hashes. Deploy
   machine policy with Intune or a signed elevated manual installer. Do not embed user policy or credentials.
8. **Update and uninstall:** decide Intune-managed updates versus the existing GitHub/electron-updater path; do not
   enable both silently. Test signed upgrade, rollback, busy-turn shutdown, and policy version upgrades. Uninstall
   stops only owned processes and removes owned machine/per-user prototype state without recursive deletion. Preserve
   or erase user data only by an explicit product/privacy decision; revoked server grants are separate from local
   deletion.
9. **Pilot gate:** run the complete two-user/test-device matrix below, obtain written security/privacy/operations
   approval, and only then request a separately authorized small pilot. This branch does not request or perform it.

## Exact prerequisites and access decisions

### Packaging, signing, and release

- A Windows x64 build runner or developer device with Windows 11, Visual Studio Build Tools/C++ runtime as required
  by PyInstaller, Python supported by the project, uv, Node **22.12+**, npm, and Electron Builder prerequisites.
  Confirm whether NSIS or MSIX is the approved package format; the fragment chooses NSIS only as a candidate.
- An approved code-signing identity for **all inner binaries and the outer installer**: EV certificate/HSM or Azure
  Key Vault/Trusted Signing, plus timestamp service access. Named release identity, certificate ownership, secret/
  managed-identity access, CI environment approvers, and permission to run `signtool verify /pa /v` are required.
  A test/self-signed certificate is acceptable only on a disposable test VM with its trust and limitations recorded.
- Maintainer/release-owner decision on artifact repository, update feed, app ID, installer elevation, architecture,
  supported Windows versions, SmartScreen/reputation process, malware scanning, SBOM, and signed release retention.
  No GitHub release workflow change is made here.
- Approved third-party/Electron/PyInstaller notices and Microsoft open-source/security/branding reviews.

### Intune or manual installation

- Intune administrator access to create a **test-only** Win32/MSIX app and assignment to a dedicated test device
  group; a managed test tenant/device group, content preparation/storage, detection rules, requirement rules,
  install/uninstall commands, return codes, and deployment reporting access.
- A machine-policy delivery method: Intune custom ADMX/registry/settings catalog only if it can deliver the complete
  versioned policy without user write access; otherwise a signed elevated script/installer. Intune script output must
  not contain tokens. Decide who can update policy and how signed policy rollback works.
- For manual installation: an approved elevated installer package, hash/signature verification steps, local admin on
  the disposable test device, and a documented uninstall command. Standard users must not be able to replace policy.
- Firewall/egress/proxy ownership for exact private Bifrost/MCP FQDNs and ports, private DNS resolution, TLS roots,
  and any Windows Firewall or MDM firewall rules. No broad internet or arbitrary-destination rule.

### Identity, Bifrost, and MCP

- Entra application owner: test tenant, public-client/native app registration, exact redirect URI, MSAL/WAM support,
  scopes and consent, token audiences, group/claims design, conditional access, token lifetime, sign-out/revocation,
  and two synthetic test users. No client secret. WAM broker/OS version and MSA/Entra account behavior must be tested.
- Bifrost/route owner: approved private base origin and protocol path mapping, exact model alias/deployment,
  streaming/tool support, Entra audience and required claims/groups, upstream credential custody, residency/retention,
  rate limits, logging, and revocation. Approve or reject the route in writing; `bifrost.synthetic.invalid` is not a
  route.
- MCP gateway owner: approved private origin, transport (streamable HTTP/SSE), exact server/tool catalog, Entra
  audience/claims, per-user OBO/delegation design, connector credential vault access for the gateway only, grant
  revision and active revocation semantics, audit access, and two users with different grants.
- Security/privacy/operations: threat model for an unsandboxed agent running as the user, managed-mode bypass review,
  EDR/SmartScreen exclusions (prefer none), log/crash-dump redaction, retention/deletion, incident owner, leaver
  cutoff, cost/budget owner, and explicit pilot approval.

### Test devices and acceptance evidence

- At least **two clean, disposable, Intune-managed Windows 11 x64 test devices or VMs**, one per synthetic user;
  include a standard (non-admin) user, supported WAM/OS patch level, enterprise TLS roots, private DNS/network access,
  and no Benjamin WSL launcher, old bundle, developer checkout, cached credentials, or shared `~/.freehand`.
- A separate non-managed/out-of-network device or test account for negative tests; a second Windows architecture only
  if distribution will claim it. Record Windows build, edge/WebView2 runtime, Node/Python build versions, app/CLI
  hashes, signature signer/timestamp, policy version/hash/ACL, and Intune assignment/result IDs without secrets.
- Required acceptance: clean signed install and launch; per-user WAM/PKCE login; A/B token and data isolation; wrong
  tenant/audience/group denial; approved model call through Bifrost with no static/upstream key on device; exact MCP
  tools and denied cross-tool/server/user calls; active revocation and leaver cutoff; user policy/endpoint/model/MCP
  tamper denial; resumed-session enforcement; proxy/off-network denial; log/crash/environment/token inspection;
  signed upgrade/rollback; Intune detection and uninstall; local cleanup with user-data preservation; server grant
  revocation; and a standard-user reinstall/repair attempt. Capture results without tokens, prompts, or user content.

## Verification boundary

Run from the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests/test_windows_distribution.py -v
# With project dependencies available:
python3 -m pytest -q tests/test_windows_distribution.py tests/test_packaging.py tests/test_release_workflows.py
```

No real model/MCP API, Entra login, cloud read/write, installer build, push, or employee deployment is part of this
prototype. The external managed resolver and broker remain synthetic; the separate runtime policy module is connected
to the enforcement points described above, but `entra-broker` credentials intentionally fail closed because no real
broker exists. The managed launcher flag and runtime policy variable do not validate machine-policy ownership,
ACLs, or signatures. See the North Star receipt for exact checks, known baseline test limitations, and unresolved
decisions.

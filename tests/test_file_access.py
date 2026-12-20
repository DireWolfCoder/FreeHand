"""Explicit per-session folder grants for reply links, previews, downloads and images."""
from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from urllib.request import urlopen
from urllib.error import HTTPError

import pytest

from freehand import server, session
import test_web_e2e as e2e
from test_server import Client


chrome_page = e2e.chrome_page


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # Keep pytest's own temporary tree outside the default temporary-folder allowance.
    allowed = tmp_path / "default-temp"
    allowed.mkdir()
    monkeypatch.setattr(server.tempfile, "gettempdir", lambda: str(allowed))
    real_path = Path

    def scoped_path(raw):
        return real_path(allowed if raw == "/tmp" else raw)

    monkeypatch.setattr(server, "Path", scoped_path)
    monkeypatch.setattr("freehand.control.Path", scoped_path)
    c = Client(tmp_path / "project")
    session.set_trust(c.hub.cwd, True)
    try:
        yield c
    finally:
        c.close()


def endpoint(sid, route, path):
    return f"/api/sessions/{sid}/{route}?path=" + quote(str(path), safe="")


def grant(client, sid, folder, remove=False):
    return client.request(f"/api/sessions/{sid}/file-access", {"path": str(folder), "remove": remove})


@pytest.fixture()
def launches(monkeypatch):
    calls = []
    real_run = subprocess.run

    def run(args, **kwargs):
        if args[0] in ("/usr/bin/open", "xdg-open", "explorer.exe"):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0)
        return real_run(args, **kwargs)

    monkeypatch.setattr(server.subprocess, "run", run)
    monkeypatch.setattr(server, "sys", SimpleNamespace(platform="darwin"))
    return calls


def test_granted_folder_allows_all_file_routes_but_not_its_sibling(client, tmp_path, launches):
    sid = client.request("/api/sessions", {})[1]["id"]
    allowed = tmp_path / "shared"
    allowed.mkdir()
    note = allowed / "note.md"
    note.write_text("Granted contents", encoding="utf-8")
    image = allowed / "pixel.png"
    image.write_bytes(PNG)
    sibling = tmp_path / "shared-private"
    sibling.mkdir()
    secret = sibling / "secret.md"
    secret.write_text("Not granted", encoding="utf-8")

    for path in (note, secret, image):
        assert client.request(endpoint(sid, "file-preview", path))[0] == 404
    status, state = grant(client, sid, allowed)
    assert status == 200 and state["state"]["file_roots"] == [str(allowed.resolve())]
    assert client.request(endpoint(sid, "file-preview", note))[1]["text"] == "Granted contents"
    assert client.request(endpoint(sid, "file-info", note))[0] == 200
    assert client.raw(endpoint(sid, "download", note))[1] == b"Granted contents"
    assert client.raw(endpoint(sid, "file", image))[1] == PNG
    assert client.request(f"/api/sessions/{sid}/file-action", {"path": str(note), "action": "open"})[0] == 200
    for route in ("file-preview", "file-info", "download", "file"):
        assert client.request(endpoint(sid, route, secret))[0] == 404


def test_grant_checks_canonical_paths_and_symlink_escapes(client, tmp_path):
    sid = client.request("/api/sessions", {})[1]["id"]
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    secret = outside / "secret.md"
    secret.write_text("Outside", encoding="utf-8")
    alias = tmp_path / "alias"
    alias.symlink_to(allowed, target_is_directory=True)
    status, data = grant(client, sid, alias)
    assert status == 200 and data["state"]["file_roots"] == [str(allowed.resolve())]
    (allowed / "escape.md").symlink_to(secret)
    assert client.request(endpoint(sid, "file-preview", allowed / "escape.md"))[0] == 404
    assert client.request(endpoint(sid, "file-preview", secret))[0] == 404

    # Re-resolving a saved root would turn replacement by a symlink into a new grant. It must not do that.
    allowed.rename(tmp_path / "original")
    allowed.symlink_to(outside, target_is_directory=True)
    assert client.request(endpoint(sid, "file-preview", allowed / "secret.md"))[0] == 404
    assert grant(client, sid, allowed, remove=True)[0] == 200
    assert session.file_roots(session.info(client.hub.controller(sid).dir)) == []


def test_revocation_is_immediate_and_survives_controller_restart(client, tmp_path):
    sid = client.request("/api/sessions", {})[1]["id"]
    allowed = tmp_path / "granted"
    allowed.mkdir()
    note = allowed / "note.txt"
    note.write_text("Revocable", encoding="utf-8")
    image = allowed / "pixel.png"
    image.write_bytes(PNG)
    assert grant(client, sid, allowed)[0] == 200
    assert client.request(endpoint(sid, "file-preview", note))[0] == 200
    assert client.raw(endpoint(sid, "file", image))[1] == PNG

    client.hub.controllers.pop(sid)                 # a new Controller reads the persisted session metadata
    assert client.request(endpoint(sid, "file-preview", note))[0] == 200
    assert client.raw(endpoint(sid, "file", image))[1] == PNG
    assert grant(client, sid, allowed, remove=True)[1]["state"]["file_roots"] == []
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    assert client.request(endpoint(sid, "file", image))[0] == 404
    client.hub.controllers.pop(sid)
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    assert client.request(endpoint(sid, "file", image))[0] == 404
    assert "file_roots" not in json.loads((client.hub.controller(sid).dir / "session.json").read_text())


def test_model_markdown_link_does_not_grant_a_folder(client, tmp_path):
    sid = client.request("/api/sessions", {})[1]["id"]
    c = client.hub.controller(sid)
    outside = tmp_path / "model-choice"
    outside.mkdir()
    note = outside / "note.md"
    note.write_text("Model link", encoding="utf-8")
    c.agent.journal("assistant", text=f"[Model chosen file]({note})")
    c.mine()
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    assert session.file_roots(session.info(c.dir)) == []
    assert c.state()["file_roots"] == []


def test_no_project_session_can_grant_and_revoke_a_folder(client, tmp_path):
    sid = client.request("/api/sessions", {"project": None})[1]["id"]
    c = client.hub.controller(sid)
    assert c.state()["project"] is None and c.cwd != client.hub.cwd
    allowed = tmp_path / "no-project-grant"
    allowed.mkdir()
    note = allowed / "note.txt"
    note.write_text("No project", encoding="utf-8")
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    assert grant(client, sid, allowed)[0] == 200
    assert client.request(endpoint(sid, "file-preview", note))[1]["text"] == "No project"
    assert grant(client, sid, allowed, remove=True)[0] == 200
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404


def test_html_preview_url_rechecks_revocation(client, tmp_path):
    sid = client.request("/api/sessions", {})[1]["id"]
    allowed = tmp_path / "site"
    allowed.mkdir()
    page = allowed / "index.html"
    page.write_text("<h1>Granted</h1>", encoding="utf-8")
    assert grant(client, sid, allowed)[0] == 200
    data = client.request(endpoint(sid, "file-preview", page))[1]
    url = data["preview_url"]
    with urlopen(url, timeout=5) as response:
        assert response.status == 200
    assert grant(client, sid, allowed, remove=True)[0] == 200
    try:
        urlopen(url, timeout=5)
    except HTTPError as exc:
        assert exc.code == 404
    else:
        raise AssertionError("A removed folder's existing HTML preview URL still works")


@pytest.mark.parametrize("body", [
    {}, {"path": "relative"}, {"path": "/definitely/not/a/freehand/test/folder"},
    {"path": None}, {"path": 4}, {"path": "bad\npath"},
])
def test_file_access_rejects_invalid_grants(client, body):
    sid = client.request("/api/sessions", {})[1]["id"]
    assert client.request(f"/api/sessions/{sid}/file-access", body)[0] == 400
    assert client.request(f"/api/sessions/{sid}/file-access", body, token=False)[0] == 403
    assert session.file_roots(session.info(client.hub.controller(sid).dir)) == []


def test_file_access_dialog_adds_lists_and_revokes_in_real_browser(client, tmp_path, chrome_page):
    sid = client.request("/api/sessions", {})[1]["id"]
    allowed = tmp_path / "browser grant"
    allowed.mkdir()
    note = allowed / "note.md"
    note.write_text("Granted in the browser", encoding="utf-8")
    c = client.hub.controller(sid)
    c.agent.journal("assistant", text=f"[Granted note]({note})")
    c.mine()
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f"openSession({json.dumps(sid)})")
    page.wait_for("Boolean(view.state) && Boolean(log.querySelector('.file-open'))")
    page.eval("document.getElementById('more').click()")
    page.eval("[...document.querySelectorAll('.pop button')].find(b => b.textContent === 'File access…').click()")
    page.wait_for("Boolean(document.querySelector('dialog.file-access[open]'))")
    assert page.eval("document.querySelector('dialog.file-access').textContent.includes('No additional folders')")
    page.eval("[...document.querySelectorAll('dialog.file-access button')].find(b => b.textContent === 'Add folder')"
              ".click()")
    page.wait_for("Boolean(document.querySelector('dialog.stacked[open] input'))")
    page.eval("document.querySelector('dialog.stacked[open] input').value = " + json.dumps(str(allowed)))
    page.eval("document.querySelector('dialog.stacked[open] form').requestSubmit()")
    page.wait_for("view.state.file_roots.length === 1")
    assert page.eval("view.state.file_roots") == [str(allowed.resolve())]
    assert page.eval("document.querySelector('.file-access-row > span').textContent") == str(allowed.resolve())
    page.eval("document.querySelector('.file-open').click()")
    page.wait_for("activeFile?.data?.text === 'Granted in the browser'")
    page.eval("closeDrawer()")
    page.eval("document.querySelector('.file-access-row button').click()")
    page.wait_for("view.state.file_roots.length === 0")
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404
    page.eval("document.querySelector('.file-open').click()")
    page.wait_for("document.querySelector('.file-preview:not([hidden]) .preview-error')"
                  "?.textContent.includes('explicitly allowed folders')")
    assert not page.exceptions


@pytest.mark.parametrize("roots", [None, "not-a-list", [None, 4, "relative", "", "/absolute"]])
def test_malformed_saved_grants_fail_closed(client, tmp_path, roots):
    sid = client.request("/api/sessions", {})[1]["id"]
    c = client.hub.controller(sid)
    metadata = json.loads((c.dir / "session.json").read_text())
    metadata["file_roots"] = roots
    (c.dir / "session.json").write_text(json.dumps(metadata))
    outside = tmp_path / "outside"
    outside.mkdir()
    note = outside / "note.txt"
    note.write_text("Still denied", encoding="utf-8")
    expected = ["/absolute"] if roots == [None, 4, "relative", "", "/absolute"] else []
    assert session.saved_file_roots(c.dir) == expected
    assert client.request(endpoint(sid, "file-preview", note))[0] == 404

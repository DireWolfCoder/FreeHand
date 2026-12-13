"""Human task completion and queue navigation, using real Chromium and no model APIs."""
from __future__ import annotations

import json

from freehand import server
from test_no_project import record
import test_web_workbench as wb
from test_web_workbench import start
from test_workbench import create


chrome_page = wb.chrome_page
client = wb.client


def queue(client, page):
    ids = [create(client, True) for _ in range(3)]
    for index, sid in enumerate(ids):
        controller = client.hub.controller(sid)
        record(controller.dir, f"Task {index}", 1)
        path = controller.dir / "session.json"
        data = json.loads(path.read_text())
        data["created"] = f"2026-12-{index + 1:02}T10:00:00+0000"
        path.write_text(json.dumps(data))
        controller.emit({"type": "turn_end", "status": "replied", "summary": ""})
    start(page, client, ids[0])
    page.eval("freehandWorkbench.open('tasks')")
    page.wait_for("document.querySelectorAll('.act-card').length === 3")
    return ids


def cards(page):
    return page.eval("[...document.querySelectorAll('.act-card:not(.leaving)')].map(c => c.dataset.id)")


def test_completion_is_explicit_persists_and_is_reversible(client, chrome_page):
    page = chrome_page
    ids = queue(client, page)
    assert cards(page) == ids[::-1]
    assert page.eval("document.querySelector('.act-tabs .on').dataset.filter") == "open"
    assert page.eval("[...document.querySelectorAll('.act-now')].map(n => n.textContent)") == ["Reply ready"] * 3
    page.eval("document.querySelector('.act-card').click()")
    page.wait_for(f"view.session === {ids[2]!r} && "
                  f"document.querySelector('.act-card.selected')?.dataset.id === {ids[2]!r}")
    assert page.eval("view.drawer") == "workbench"
    assert cards(page) == ids[::-1]                  # opening and marking seen is not task completion
    page.eval("document.querySelector('.act-card.selected .act-complete').click()")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 2")
    assert cards(page) == ids[1::-1]
    page.eval("[...document.querySelectorAll('#toasts button')].find(b => b.textContent === 'Undo').click()")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 3")
    page.eval("document.querySelector('.act-card.selected .act-complete').click(); freehandStorage.flush()")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 2")
    page.navigate(server.address(client.httpd, client.hub) + "#" + ids[2])
    page.wait_for("Boolean(view.state) && Boolean(window.freehandWorkbench)")
    page.eval("freehandWorkbench.open('tasks')")
    page.wait_for("document.querySelectorAll('.act-card').length === 2")
    assert cards(page) == ids[1::-1]                 # still completed after refreshing and viewing its history
    page.eval("document.querySelector('.act-tabs [data-filter=completed]').click()")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 1")
    assert cards(page) == [ids[2]]
    assert page.eval("document.querySelector('.act-now').textContent") == "Completed by you"
    page.eval("document.querySelector('.act-complete').click()")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 0")
    page.eval("document.querySelector('.act-tabs [data-filter=open]').click()")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 3")
    page.eval(f"setTaskCompleted({ids[2]!r}, 123); show({{type:'user', text:'Another iteration', n:2}})")
    assert not page.eval(f"taskCompleted({ids[2]!r})")
    # A later agent reply cannot confirm completion on the person's behalf.
    page.eval("show({type:'assistant', text:'Ready for review'})")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 3")
    assert all(client.hub.controller(sid).agent.meta["model_calls"] == 0 for sid in ids)
    assert not page.exceptions


def key(page, name, modifiers=0):
    page.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": name, "code": name, "modifiers": modifiers})
    page.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": name, "code": name, "modifiers": modifiers})


def test_keyboard_browsing_preserves_drawer_and_respects_editing(client, chrome_page):
    page = chrome_page
    ids = queue(client, page)
    page.eval("document.querySelector('.act-card').click()")
    page.wait_for(f"view.session === {ids[2]!r} && Boolean(view.state)")
    page.wait_for("document.activeElement.matches('.act-card')")
    key(page, "ArrowDown", 2)
    page.wait_for(f"view.session === {ids[1]!r}")
    assert page.eval("document.activeElement.dataset.id") == ids[1]
    key(page, "ArrowDown", 2)
    page.wait_for(f"view.session === {ids[0]!r}")
    key(page, "ArrowDown", 2)
    assert page.eval("view.session") == ids[0]       # no wrap at the end
    key(page, "ArrowUp")
    page.wait_for(f"view.session === {ids[1]!r}")
    assert page.eval("view.drawer === 'workbench' && !$('drawer').hidden && !app.classList.contains('nav')")
    page.eval("input.focus(); setInput('draft kept while browsing')")
    key(page, "ArrowUp", 2)
    assert page.eval("view.session") == ids[1]
    assert page.eval("input.value") == "draft kept while browsing"
    page.eval("document.querySelector('.act-card.selected').focus(); $('dialog').showModal()")
    key(page, "ArrowUp", 2)
    assert page.eval("view.session") == ids[1]
    page.eval("$('dialog').close()")
    controller = client.hub.controller(ids[1])
    try:
        controller.busy = True
        page.eval("freehandWorkbench.open('tasks')")
        page.wait_for("Boolean(document.querySelector('.act-card.selected .act-stop'))")
        assert not page.eval("Boolean(document.querySelector('.act-card.selected .act-complete'))")
    finally:
        controller.busy = False
    assert all(client.hub.controller(sid).agent.meta["model_calls"] == 0 for sid in ids)
    assert not page.exceptions


def test_clicking_preserves_activity_scroll_and_filter(client, chrome_page):
    page = chrome_page
    ids = queue(client, page)
    page.eval("document.querySelector('.act-tabs [data-filter=all]').click()")
    page.wait_for("document.querySelectorAll('.act-card').length === 3")
    page.eval("document.querySelector('.act-list').style.paddingBottom = '1500px'; "
              "$('drawer-body').scrollTop = 40")
    before = page.eval("$('drawer-body').scrollTop")
    assert before == 40
    page.eval(f"[...document.querySelectorAll('.act-card')].find(c => c.dataset.id === {ids[1]!r}).click()")
    page.wait_for(f"view.session === {ids[1]!r} && Boolean(view.state)")
    assert page.eval("$('drawer-body').scrollTop") == before
    assert page.eval("document.querySelector('.act-tabs .on').dataset.filter") == "all"
    assert page.eval("view.drawer") == "workbench"
    assert not page.exceptions


def test_ctrl_right_skips_busy_and_completed_wraps_and_preserves_draft(client, chrome_page):
    page = chrome_page
    ids = queue(client, page)
    busy = client.hub.controller(ids[1])
    try:
        busy.busy = True
        page.eval("freehandWorkbench.open('tasks')")
        page.wait_for("Boolean(document.querySelector('.act-stop'))")
        page.eval(f"[...document.querySelectorAll('.act-card')].find(c => c.dataset.id === {ids[2]!r}).click()")
        page.wait_for(f"view.session === {ids[2]!r} && Boolean(view.state)")
        key(page, "ArrowRight", 2)
        page.wait_for(f"view.session === {ids[0]!r}")
        key(page, "ArrowRight", 2)
        page.wait_for(f"view.session === {ids[2]!r}")  # wrap past the running task
        page.eval(f"setTaskCompleted({ids[0]!r}, 123)")
        page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 2")
        key(page, "ArrowRight", 2)
        assert page.eval("view.session") == ids[2]  # no eligible alternative
        page.eval("input.focus(); setInput('draft must survive')")
        key(page, "ArrowRight", 2)
        assert page.eval("input.value") == "draft must survive"
        assert page.eval("view.session") == ids[2]
        page.eval(f"setTaskCompleted({ids[0]!r}, 0)")
        page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 3")
        page.eval("document.querySelector('.act-tabs [data-filter=running]').click()")
        page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 1")
        page.eval("document.querySelector('.act-card').focus()")
        key(page, "ArrowRight", 2)
        page.wait_for(f"view.session === {ids[0]!r} && Boolean(view.state)")
        assert page.eval("document.querySelector('.act-tabs .on').dataset.filter") == "open"
        assert page.eval("view.drawer") == "workbench"
    finally:
        busy.busy = False
    assert all(client.hub.controller(sid).agent.meta["model_calls"] == 0 for sid in ids)
    assert not page.exceptions


def test_open_project_counts_filter_navigation_and_completion(client, chrome_page, monkeypatch):
    page = chrome_page
    ids = queue(client, page)
    from freehand import session

    monkeypatch.setattr(session, 'project_path',
                        lambda s: '/synthetic/Beta' if s['id'] == ids[0] else '/synthetic/Alpha')
    page.eval("freehandWorkbench.open('tasks')")
    page.wait_for("document.querySelectorAll('.act-projects button').length === 3")
    assert page.eval("document.querySelector('.act-projects [data-project=\"/synthetic/Alpha\"] .count').textContent") == '2'
    assert page.eval("document.querySelector('.act-projects [data-project=\"/synthetic/Beta\"] .count').textContent") == '1'
    page.eval("document.querySelector('.act-projects [data-project=\"/synthetic/Alpha\"]').click()")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 2")
    assert cards(page) == ids[:0:-1]
    page.eval("document.querySelector('.act-card').click()")
    page.wait_for(f"view.session === {ids[2]!r} && Boolean(view.state)")
    key(page, 'ArrowRight', 2)
    page.wait_for(f"view.session === {ids[1]!r}")
    key(page, 'ArrowRight', 2)
    page.wait_for(f"view.session === {ids[2]!r}")  # stays inside project
    page.eval("document.querySelector('.act-card.selected .act-complete').click()")
    page.wait_for("document.querySelector('.act-projects [data-project=\"/synthetic/Alpha\"] .count').textContent === '1'")
    page.eval(f"setTaskCompleted({ids[1]!r}, 123)")
    page.wait_for("document.querySelector('.act-projects [data-project=\"/synthetic/Alpha\"] .count').textContent === '0'")
    assert not cards(page)
    page.eval("document.querySelector('.act-projects [data-project=\"\"]').click()")
    page.wait_for("document.querySelectorAll('.act-card:not(.leaving)').length === 1")
    assert cards(page) == [ids[0]]
    assert all(client.hub.controller(sid).agent.meta['model_calls'] == 0 for sid in ids)
    assert not page.exceptions

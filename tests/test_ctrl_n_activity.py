"""Ctrl+N from the Activity panel: the drawer stays, the sidebar does not open."""
from __future__ import annotations

import time

import test_web_workbench as wb
from test_web_activity_queue import queue

chrome_page = wb.chrome_page
client = wb.client


def _ctrl_n(page):
    page.eval("document.dispatchEvent(new KeyboardEvent('keydown', "
              "{code: 'KeyN', key: 'n', ctrlKey: true, bubbles: true, cancelable: true}))")
    time.sleep(0.2)


def test_ctrl_n_keeps_activity_drawer_open(client, chrome_page):
    page = chrome_page
    ids = queue(client, page)
    assert page.eval("view.drawer === 'workbench' && !$('drawer').hidden")
    _ctrl_n(page)
    assert page.eval("view.session") is None
    assert page.eval("view.drawer === 'workbench' && !$('drawer').hidden"), "Activity drawer closed on Ctrl+N"
    assert page.eval("window.freehandWorkbench.selected()") == "tasks"
    assert not page.eval("$('app').classList.contains('nav')"), "left sidebar opened on Ctrl+N"
    assert page.eval("document.querySelector('.welcome') !== null"), "no Freehand start page in the log"


def test_ctrl_n_closes_other_drawers(client, chrome_page):
    page = chrome_page
    ids = queue(client, page)
    page.eval("freehandWorkbench.open('git')")
    page.wait_for("view.drawer === 'workbench' && Boolean(document.querySelector('.workbench[data-section=git]'))")
    _ctrl_n(page)
    assert page.eval("view.drawer") is None and page.eval("$('drawer').hidden"), "non-Activity drawer stayed open"
    assert not page.eval("$('app').classList.contains('nav')")

"""Copy works with a restricted browser API without losing a draft, selection or modal focus."""
from __future__ import annotations

import json

import pytest

import browser_ui as ui

from freehand import server

import test_web_timeline as timeline
import test_web_files as files

page = timeline.page
client = files.client
chrome_page = files.chrome_page


def restrict_clipboard(page, mode):
    value = "undefined" if mode == "missing" else "{writeText:async () => {throw Error('denied')}}"
    page.eval("Object.defineProperty(navigator, 'clipboard', {configurable:true, value:" + value + "})")


@pytest.mark.parametrize("mode", ["missing", "denied"])
@pytest.mark.parametrize("text", ["", "First line\nFinnish: hyvää — Swedish: hej 👋\n<script>not HTML</script>"])
def test_copy_fallback_selects_exact_text_and_restores_draft(page, mode, text):
    restrict_clipboard(page, mode)
    page.eval("input.value = 'Keep this unsent draft'; input.focus(); input.setSelectionRange(5, 9, 'backward'); "
              "window.copyCommands = []; document.execCommand = command => { "
              "copyCommands.push({command, text:document.activeElement.value, "
              "selected:document.activeElement.selectionEnd - document.activeElement.selectionStart}); return true; }")
    page.eval(f"copy({json.dumps(text)}, 'reply copied')")
    assert page.eval("copyCommands") == [{"command": "copy", "text": text,
                                         "selected": len(text.encode("utf-16-le")) // 2}]
    assert page.eval("document.activeElement === input && input.value === 'Keep this unsent draft'")
    assert page.eval("[input.selectionStart, input.selectionEnd, input.selectionDirection]") == [5, 9, "backward"]
    assert page.eval("document.querySelector('.clipboard-copy')") is None
    assert "Reply copied" in page.eval("$('toasts').textContent")


def test_copy_fallback_preserves_conversation_selection_and_scroll(page):
    restrict_clipboard(page, "missing")
    page.eval("log.replaceChildren(sayNode('Selected conversation text')); log.tabIndex = -1; log.focus(); "
              "const range = document.createRange(); range.selectNodeContents(log.querySelector('p')); "
              "getSelection().removeAllRanges(); getSelection().addRange(range); "
              "window.beforeCopyScroll = [scrollX, scrollY, log.scrollTop]; "
              "document.execCommand = () => true")
    before = page.eval("getSelection().toString()")
    page.eval("copy('Copy something else')")
    assert page.eval("getSelection().toString()") == before
    assert page.eval("JSON.stringify([scrollX, scrollY, log.scrollTop]) === JSON.stringify(beforeCopyScroll)")


def test_copy_fallback_works_inside_a_modal_and_restores_its_focus(page):
    restrict_clipboard(page, "denied")
    page.eval("void confirmDialog('Copy test', 'Keep this modal open', 'Confirm')")
    page.wait_for("dialog.open && dialog.contains(document.activeElement)")
    page.eval("window.beforeCopyFocus = document.activeElement; window.modalCopy = null; "
              "document.execCommand = command => { const field = document.activeElement; "
              "modalCopy = [command, field.value, field.closest('dialog') === dialog]; return true; }")
    page.eval("copy('Modal text')")
    assert page.eval("modalCopy") == ["copy", "Modal text", True]
    assert page.eval("dialog.open && document.activeElement === beforeCopyFocus")
    assert page.eval("document.querySelector('.clipboard-copy')") is None


@pytest.mark.parametrize("result", ["false", "throw Error('blocked')"])
def test_failed_fallback_cleans_up_and_does_not_claim_success(page, result):
    restrict_clipboard(page, "denied")
    page.eval("input.value = 'Unsent'; input.focus(); input.setSelectionRange(1, 3); "
              "log.replaceChildren(sayNode('```text\\ncopy me\\n```')); "
              "document.execCommand = () => { " + ("return false" if result == "false" else result) + "; }")
    page.eval("log.querySelector('[data-copy]').click()")
    page.wait_for("$('toasts').textContent.includes('Could not reach the clipboard')")
    assert page.eval("document.activeElement === input && input.value === 'Unsent'")
    assert page.eval("[input.selectionStart, input.selectionEnd]") == [1, 3]
    assert page.eval("document.querySelector('.clipboard-copy')") is None
    assert page.eval("log.querySelector('[data-copy]').classList.contains('copied')") is False


def test_copy_fallback_keeps_button_feedback_and_restores_its_label(page):
    restrict_clipboard(page, "denied")
    page.eval("log.replaceChildren(sayNode('```text\\noriginal code\\n```')); "
              "window.copyValue = null; document.execCommand = () => { "
              "copyValue = document.activeElement.value; return true; }; "
              "log.querySelector('[data-copy]').focus(); log.querySelector('[data-copy]').click()")
    page.wait_for("log.querySelector('[data-copy]').title === 'Copied'")
    assert page.eval("copyValue") == "original code"
    assert page.eval("document.activeElement === log.querySelector('[data-copy]')")
    page.wait_for("log.querySelector('[data-copy]').title === 'Copy code'")


def test_successful_browser_api_does_not_use_selection_fallback(page):
    page.eval("window.copyValue = null; window.fallbackCalled = false; "
              "Object.defineProperty(navigator, 'clipboard', {configurable:true, "
              "value:{writeText:async text => {copyValue = text}}}); "
              "document.execCommand = () => {fallbackCalled = true; return false}")
    page.eval("copy('Modern API text')")
    assert page.eval("copyValue") == "Modern API text"
    assert page.eval("fallbackCalled") is False


def test_copy_button_writes_real_clipboard_without_async_api(page):
    origin = page.eval("location.origin")
    page.call("Browser.setPermission", {"permission": {"name": "clipboard-read"},
                                        "setting": "granted", "origin": origin})
    page.eval("window.browserClipboard = navigator.clipboard; "
              "log.replaceChildren(sayNode('```text\\nfirst line\\npäivä 👋\\n```'))")
    restrict_clipboard(page, "missing")
    ui.click(page, "#log [data-copy]")
    page.wait_for("log.querySelector('[data-copy]').title === 'Copied'")
    assert page.eval("browserClipboard.readText()") == "first line\npäivä 👋"


def choose_menu_item(page, label):
    page.wait_for("Boolean(document.querySelector('.pop'))")
    page.eval(f"[...document.querySelectorAll('.pop button')]"
              f".find(button => button.textContent === {json.dumps(label)}).click()")


def test_web_link_context_menu_copies_exact_url_without_navigation(page):
    href = "https://example.com/a%20path/中文?q=one&lang=zh#parttwo"
    page.eval(f"""(() => {{
      window.copiedURL = null;
      window.pageURL = location.href;
      Object.defineProperty(navigator, 'clipboard', {{configurable: true, value: {{
        writeText: async text => {{ window.copiedURL = text; }}
      }}}});
      log.replaceChildren(sayNode('[different link text]({href})'));
    }})()""")
    ui.right_click(page, "#log a.web-link")
    assert page.eval("document.querySelector('.pop').textContent") == "Copy link address"
    choose_menu_item(page, "Copy link address")
    page.wait_for("window.copiedURL !== null")
    assert page.eval("copiedURL") == href
    assert page.eval("copiedURL") != page.eval("log.querySelector('a.web-link').textContent")
    assert page.eval("location.href") == page.eval("pageURL")
    assert page.eval("view.drawer") is None
    assert "Link address copied" in page.eval("$('toasts').textContent")


def test_web_link_menu_keyboard_copy_and_failure_toast(page):
    restrict_clipboard(page, "denied")
    page.eval("""document.execCommand = () => false;
      log.replaceChildren(sayNode('[docs](https://example.com/docs?q=1#top)'));
      window.pageURL = location.href;
      document.querySelector('#log a.web-link').focus()""")
    ui.key(page, "F10", modifiers=8)
    page.wait_for("Boolean(document.querySelector('.pop'))")
    page.wait_for("document.activeElement.getAttribute('role') === 'menu'")
    ui.key(page, "ArrowDown")
    assert page.eval("document.activeElement.textContent") == "Copy link address"
    ui.key(page, "Enter")
    page.wait_for("$('toasts').textContent.includes('Could not reach the clipboard')")
    assert page.eval("location.href") == page.eval("pageURL")
    assert not page.eval("document.querySelector('.pop')")


def test_link_menu_preserves_modified_clicks_and_unsafe_schemes(page):
    page.eval("""window.clickEvents = [];
      log.replaceChildren(sayNode('[docs](https://example.com/docs) [bad](javascript:alert(1)) '
        + '[also bad](data:text/html,test)'));
      log.addEventListener('click', event => clickEvents.push({defaultPrevented: event.defaultPrevented,
        ctrlKey: event.ctrlKey, metaKey: event.metaKey, tag: event.target.closest('a')?.tagName || null}));
      window.pageURL = location.href""")
    assert page.eval("log.querySelectorAll('a.web-link').length") == 1
    assert page.eval("log.querySelectorAll('[data-file]').length") == 0
    assert "javascript:" in page.eval("log.textContent") and "data:text/html" in page.eval("log.textContent")
    for modifiers in (2, 4, 8):
        page.eval("document.querySelector('#log a.web-link').dispatchEvent(new MouseEvent('click', "
                  "{bubbles:true, cancelable:true, ctrlKey:" + str(modifiers == 2).lower() + ", metaKey:"
                  + str(modifiers == 4).lower() + ", shiftKey:" + str(modifiers == 8).lower() + "}))")
        assert page.eval("clickEvents.at(-1).defaultPrevented") is False
        assert not page.eval("document.querySelector('.pop')")
    assert page.eval("location.href") == page.eval("pageURL")


def test_file_link_copy_address_preserves_authored_url_and_file_actions(client, chrome_page):
    sid = client.request("/api/sessions", {})[1]["id"]
    name = "review notes.txt"
    (client.hub.cwd / name).write_text("local fixture")
    controller = client.hub.controller(sid)
    controller.agent.journal("assistant", text=f"[Review notes](<{name}>)")
    controller.mine()
    chrome_page.navigate(server.address(client.httpd, client.hub))
    chrome_page.eval(f"openSession({json.dumps(sid)})")
    chrome_page.wait_for("Boolean(log.querySelector('.file-open'))")
    chrome_page.eval("""window.copiedValues = []; Object.defineProperty(navigator, 'clipboard',
      {configurable: true, value: {writeText: async text => { copiedValues.push(text); }}})""")
    ui.right_click(chrome_page, "#log .file-open")
    chrome_page.wait_for("Boolean(document.querySelector('.pop'))")
    labels = chrome_page.eval("[...document.querySelectorAll('.pop button')].map(button => button.textContent)")
    assert "Copy link address" in labels and "Copy path" in labels and "Download" in labels
    choose_menu_item(chrome_page, "Copy link address")
    chrome_page.wait_for("copiedValues.length === 1")
    assert chrome_page.eval("copiedValues[0]") == name
    assert chrome_page.eval("view.drawer") is None
    ui.right_click(chrome_page, "#log .file-open")
    choose_menu_item(chrome_page, "Copy path")
    chrome_page.wait_for("copiedValues.length === 2")
    assert chrome_page.eval("copiedValues[1]") == str((client.hub.cwd / name).resolve())
    chrome_page.eval("log.querySelector('.say').append(sentFileList([{name: 'review notes.txt', "
                    "path: 'review notes.txt'}])); "
                    "log.querySelector('.sent-file').dispatchEvent(new MouseEvent('contextmenu', "
                    "{bubbles:true, cancelable:true}))")
    chrome_page.wait_for("Boolean(document.querySelector('.pop'))")
    attachmentLabels = chrome_page.eval("[...document.querySelectorAll('.pop button')]"
                                      ".map(button => button.textContent)")
    assert "Copy path" in attachmentLabels and "Copy link address" not in attachmentLabels
    chrome_page.eval("closeMenus(); window.fileKeyPreview = 0; window.realPreviewFile = previewFile; "
                    "previewFile = () => { fileKeyPreview++; }; "
                    "log.querySelector('.file-open').dispatchEvent(new KeyboardEvent('keydown', "
                    "{key:'Enter', bubbles:true, cancelable:true})); "
                    "log.querySelector('.file-open').dispatchEvent(new KeyboardEvent('keydown', "
                    "{key:'F10', shiftKey:true, bubbles:true, cancelable:true}));")
    assert chrome_page.eval("fileKeyPreview") == 0
    assert not chrome_page.eval("document.querySelector('.pop')")
    assert not chrome_page.exceptions

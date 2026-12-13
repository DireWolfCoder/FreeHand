"""Copy works with a restricted browser API without losing a draft, selection or modal focus."""
from __future__ import annotations

import json

import pytest

import browser_ui as ui

import test_web_timeline as timeline

page = timeline.page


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

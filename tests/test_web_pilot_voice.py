"""The pilot preload submits through the signed-in web UI, not its isolated world."""
import json

import pytest

from fake_providers import FakeChat
from fakes import FakeResponses, say
from freehand import session
from test_web_e2e import CDPPage, _serve_page


@pytest.fixture
def voice_page(chrome_binary):
    page = CDPPage(chrome_binary)
    try:
        yield page
    finally:
        page.close()


@pytest.mark.parametrize("provider", [None, "openai-chat"])
def test_voice_bridge_uses_current_chat_without_touching_drafts(tmp_path, voice_page, provider):
    reply = 'The voice reply is in this chat.'
    second = 'The second voice reply is here.'
    model = (FakeResponses([[say(reply)], [say(second)]]) if provider is None
             else FakeChat([{'content': reply}, {'content': second}]))
    if provider is not None:
        session.save_setting('provider', provider)
    voice_page.call('Page.addScriptToEvaluateOnNewDocument', {'source': '''
        window.testVoiceEvents = [];
        window.freehandDesktop = {
          pilotHandleVoice(fn) { window.testVoice = fn; },
          pilotChatEvent(event) { window.testVoiceEvents.push(event); },
        };
    '''})
    httpd = _serve_page(tmp_path, model, voice_page)
    try:
        page = voice_page
        start = page.eval("testVoice({action:'prepare'})")
        sid = start['session']
        page.wait_for('view.state && view.stream && view.stream.readyState === EventSource.OPEN')
        page.eval("input.value = 'unsent draft'; input.dispatchEvent(new Event('input', {bubbles:true}));")
        page.eval("window.requestVoice = (action, text, session = view.session) => testVoice({action, session, text})")
        denied = page.eval("requestVoice('message', 'Do not send', 'previous-chat').catch(e => e.message)")
        assert 'changed' in denied
        assert not model.requests
        assert page.eval("requestVoice('context', 'Context for the next turn.')") == 'shared'
        assert not model.requests
        assert page.eval("requestVoice('message', 'The first voice message.')") == 'started'
        page.wait_for(f'log.textContent.includes({json.dumps(reply)}) && !atWork(view.state)')
        assert page.eval("requestVoice('message', 'The second voice message.')") == 'started'
        page.wait_for("log.textContent.includes('The second voice reply is here.') && !atWork(view.state)")
        assert page.eval('input.value') == 'unsent draft'
        assert page.eval('view.session') == sid
        assert page.eval("testVoiceEvents.filter(e => e.type === 'user').map(e => e.text)") == [
            'The first voice message.', 'The second voice message.',
        ]
        assert page.eval("testVoiceEvents.filter(e => e.type === 'turn_end').map(e => e.status)") == [
            'replied', 'replied',
        ]
        assert len(model.requests) == 2
    finally:
        httpd.shutdown()
        httpd.server_close()
        model.close()

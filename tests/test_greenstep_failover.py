"""Offline tests for the Greenstep pilot's same-connection throttling fallback."""
import json
import types

import pytest

from fake_providers import FakeChat
from fakes import load_runtime, make_session


def setup(tmp_path, srv, **extra):
    h = make_session(tmp_path, srv.url + '/v1', provider='openai-chat', model='primary',
                     model_fallbacks=['next', 'last'], request_max_retries=0, stream_max_retries=0, **extra)
    agent = load_runtime(h).Agent(h)
    agent.start()
    return h, agent


def test_throttle_falls_forward_preserving_connection_history_and_user_default(tmp_path):
    srv = FakeChat([('error', 429, {'error': {'code': 'rate_limit_exceeded'}}),
                    ('error', 429, {'error': {'code': 'rate_limit_error'}}), {'content': 'recovered'}])
    try:
        h, agent = setup(tmp_path, srv)
        agent.items = [{'role': 'user', 'content': 'hello'},
                       {'role': 'assistant', 'content': 'previous answer', 'reasoning_content': 'old reasoning'}]
        before = json.dumps(agent.items)
        result = agent.call_model()
        assert result
        assert json.dumps(agent.items) == before
        assert [r['model'] for r in srv.requests] == ['primary', 'next', 'last']
        assert all(p == '/v1/chat/completions' for p in srv.paths)
        cfg = json.loads((h / 'config.json').read_text())
        assert cfg['model'] == 'last' and cfg['api_base'] == srv.url + '/v1'
        assert 'reasoning_content' not in srv.requests[-1]['messages'][-1]
    finally:
        srv.close()


def test_exhausted_models_stop_without_cycle(tmp_path):
    srv = FakeChat([('error', 429, {'error': {'code': 'rate_limit_exceeded'}})] * 4)
    try:
        _, agent = setup(tmp_path, srv)
        with pytest.raises(Exception, match='HTTP 429'):
            agent.call_model()
        assert [r['model'] for r in srv.requests] == ['primary', 'next', 'last']
    finally:
        srv.close()


@pytest.mark.parametrize('status,code', [(401, 'authentication_error'), (403, 'permission_error'),
                                       (401, 'rate_limit_error'),
                                       (429, 'insufficient_quota'), (400, 'content_policy_violation')])
def test_auth_quota_and_policy_failures_do_not_switch(tmp_path, status, code):
    srv = FakeChat([('error', status, {'error': {'code': code}})])
    try:
        _, agent = setup(tmp_path, srv)
        with pytest.raises(Exception):
            agent.call_model()
        assert [r['model'] for r in srv.requests] == ['primary']
    finally:
        srv.close()


def test_stream_throttling_falls_forward(tmp_path):
    srv = FakeChat([{'content': 'recovered'}])
    try:
        h, agent = setup(tmp_path, srv)
        send = agent._send_request
        def throttled(token, kind):
            if agent.cfg['model'] == 'primary':
                raise agent_module.StreamFailure('rate_limit_error', '{"error":{"code":"rate_limit_error"}}')
            return send(token, kind)
        agent_module = load_runtime(h)
        agent._send_request = throttled
        assert agent.call_model()
        assert [r['model'] for r in srv.requests] == ['next']
    finally:
        srv.close()


@pytest.mark.parametrize('fallbacks', [[], ['primary', 'primary'], 'next', [123], ['bad\nmodel']])
def test_missing_or_invalid_chain_never_switches(tmp_path, fallbacks):
    srv = FakeChat([('error', 429, {'error': {'code': 'rate_limit_exceeded'}})])
    try:
        _, agent = setup(tmp_path, srv)
        agent.cfg['model_fallbacks'] = fallbacks
        with pytest.raises(Exception, match='HTTP 429'):
            agent.call_model()
        assert [r['model'] for r in srv.requests] == ['primary']
    finally:
        srv.close()


def test_fallback_settings_reach_new_chat(tmp_path, monkeypatch):
    from freehand import session
    monkeypatch.setattr(session, 'load_settings', lambda: {
        'provider': 'openai-chat', 'api_base': 'https://example.invalid/v1',
        'model': 'primary', 'model_fallbacks': ['next'],
    })
    assert session.new_config(tmp_path, interactive=True)['model_fallbacks'] == ['next']


def test_fallback_reaches_browser_observer():
    from freehand.control import Controller
    events = []
    controller = types.SimpleNamespace(_said='old partial', emit=events.append, state=lambda: {'model': 'next'})
    Controller.observe(controller, 'model_fallback', {'previous': 'primary', 'model': 'next'})
    assert controller._said == ''
    assert events == [{'type': 'model_fallback', 'previous': 'primary', 'model': 'next', 'state': {'model': 'next'}}]


def test_completed_tool_is_not_replayed_after_throttling(tmp_path):
    srv = FakeChat([{'tool_calls': [('bash', {'command': 'echo once >> calls.txt'})]},
                    ('error', 429, {'error': {'code': 'rate_limit_error'}}), {'content': 'done'}])
    try:
        _, agent = setup(tmp_path, srv)
        assert agent.run_turn()[0] == 'done'
        assert (tmp_path / 'work/calls.txt').read_text() == 'once\n'
        assert [r['model'] for r in srv.requests] == ['primary', 'primary', 'next']
        assert srv.requests[1]['messages'] == srv.requests[2]['messages']
    finally:
        srv.close()


def test_connection_editor_accepts_fallback_list():
    from freehand import connections
    cfg = connections.validate({'provider': 'openai-chat', 'api_base': 'https://example.invalid/v1',
                                'model': 'primary', 'model_fallbacks': ['next']})
    assert cfg['model_fallbacks'] == ['next']


@pytest.mark.parametrize('status,body', [
    (429, {'error': {'message': 'Token rate limit exceeded'}}),
    (503, {'error': {'code': 'rate_limit_error'}}),
])
def test_fallback_happens_before_any_reconnect_wait(tmp_path, status, body):
    srv = FakeChat([('error', status, body), {'content': 'recovered'}])
    try:
        _, agent = setup(tmp_path, srv)
        agent.cfg.update(request_max_retries=4, stream_max_retries=5)
        waits = []
        agent._sleep = waits.append
        assert agent.call_model()
        assert waits == []
        assert [r['model'] for r in srv.requests] == ['primary', 'next']
    finally:
        srv.close()


def test_cancel_prevents_fallback(tmp_path):
    srv = FakeChat([])
    try:
        h, agent = setup(tmp_path, srv)
        import sys
        mod = sys.modules[agent.__class__.__module__]

        def cancel(token, kind):
            agent.cancel()
            raise mod._providers.HTTPStatusError(429, '{"error":{"code":"rate_limit_error"}}')

        agent._send_request = cancel
        with pytest.raises(mod.Cancelled):
            agent.call_model()
        assert agent.cfg['model'] == 'primary'
    finally:
        srv.close()


def test_fallback_setting_is_validated_through_advanced_endpoint(tmp_path):
    from test_server import Client

    client = Client(tmp_path / 'project')
    try:
        assert client.request('/api/workbench/advanced', {'values': {'model_fallbacks': ['next']}})[0] == 200
        assert client.request('/api/workbench/advanced', {'values': {'model_fallbacks': [123]}})[0] == 400
    finally:
        client.close()

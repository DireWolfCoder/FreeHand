const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../desktop/main.js'), 'utf8');
const start = source.indexOf('function clipboardPermissionAllowed(');
assert.notEqual(start, -1, 'desktop shell must define its clipboard permission boundary');
const end = source.indexOf('\nfunction trusted(', start);
assert.notEqual(end, -1, 'clipboard policy must be followed by the separate trusted IPC guard');
const context = vm.createContext({URL});
vm.runInContext(source.slice(start, end) + '\nthis.checkClipboard = clipboardPermissionAllowed;', context);

function check(permission, {url = 'http://127.0.0.1:50000', main = true, focused = true,
                            sender = true, origin = 'http://127.0.0.1:50000'} = {}) {
  const window = {isFocused: () => focused, webContents: {}};
  context.win = window;
  context.allowedOrigin = origin;
  return context.checkClipboard(sender ? window.webContents : {}, permission, url, {isMainFrame: main});
}

test('focused Freehand window may write to the clipboard', () => {
  assert.equal(check('clipboard-sanitized-write'), true);
});

test('other permissions, including clipboard reads, stay denied', () => {
  for (const permission of ['clipboard-read', 'deprecated-sync-clipboard-read', 'notifications', 'media',
                            'display-capture', 'unknown']) {
    assert.equal(check(permission), false, permission);
  }
});

test('background windows, embedded frames, external and malformed origins stay denied', () => {
  for (const options of [{focused: false}, {main: false}, {sender: false},
                         {url: 'https://example.com'}, {url: 'http://127.0.0.1:50001'}, {url: 'not a URL'}]) {
    assert.equal(check('clipboard-sanitized-write', options), false, JSON.stringify(options));
  }
});

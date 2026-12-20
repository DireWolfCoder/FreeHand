"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const { install } = require("../desktop/development");
const launcher = require("../desktop/launcher");
const root = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-ui-source-"));

async function check() {
  fs.writeFileSync(path.join(root, "index.html"), "current page");
  fs.writeFileSync(path.join(root, "app.js"), "current script");
  fs.writeFileSync(path.join(root, "private.json"), "not a UI asset");
  fs.writeFileSync(path.join(root, "splash.js"), "new script");
  let handler, registrations = 0, forwarded, upstream;
  const session = {
    protocol: { handle(scheme, fn) { assert.equal(scheme, "http"); handler = fn; registrations++; } },
    async fetch(request, options) {
      assert.equal(options.bypassCustomProtocolHandlers, true);
      forwarded = request;
      return upstream;
    },
  };
  const origin = "http://127.0.0.1:8123";
  const request = (route, options) => new Request(origin + route, options);
  const old = () => new Response("old UI", { headers: { "content-length": "6", etag: "old",
    "content-security-policy": "default-src 'self'", "x-content-type-options": "nosniff" } });
  install(session, root, () => origin);
  install(session, root, () => origin);
  assert.equal(registrations, 1);
  upstream = old();
  const page = await handler(request("/"));
  assert.equal(await page.text(), "current page");
  assert.equal(page.headers.get("content-security-policy"), "default-src 'self'");
  assert.equal(page.headers.get("cache-control"), "no-store");
  assert.equal(page.headers.get("content-type"), "text/html; charset=utf-8");
  assert.equal(page.headers.get("content-length"), null);
  assert.equal(page.headers.get("etag"), null);
  upstream = new Response('<!doctype html>\n<html lang="en" data-theme="dark">\nold page');
  fs.writeFileSync(path.join(root, "index.html"), '<!doctype html>\n<html lang="en">\ncurrent page');
  assert.equal(await (await handler(request("/"))).text(),
    '<!doctype html>\n<html data-theme="dark" lang="en">\ncurrent page', "the chosen theme is kept");
  fs.writeFileSync(path.join(root, "app.js"), "edited after launch");
  upstream = old();
  assert.equal(await (await handler(request("/app.js"))).text(), "edited after launch");

  for (const status of [303, 401, 403, 404, 503]) {
    upstream = new Response("service response", { status, headers: { location: "/" } });
    assert.equal(await handler(request("/")), upstream, `keep service status ${status}`);
  }
  // a file added to the UI after the service started: the old service does not know it
  upstream = new Response("not found", { status: 404, headers: { "content-type": "text/plain" } });
  const added = await handler(request("/splash.js"));
  assert.equal(added.status, 200);
  assert.equal(await added.text(), "new script");
  assert.equal(added.headers.get("content-type"), "text/javascript; charset=utf-8");
  upstream = new Response("not found", { status: 404 });
  assert.equal(await handler(request("/missing.js")), upstream);
  upstream = new Response("sign in", { status: 403 });
  assert.equal(await handler(request("/splash.js")), upstream, "a refused sign-in is never bypassed");
  upstream = old();
  const signedIn = await handler(request("/?token=test-only"));
  assert.equal(signedIn.status, 200);
  assert.match(await signedIn.text(), /current page/);      // auth.js reads the token from the address
  upstream = old();
  assert.equal(await handler(request("/private.json")), upstream);
  assert.equal(await handler(new Request("http://localhost:9000/app.js")), upstream);
  const post = request("/api/workbench/state", { method: "POST", body: '{"changes":{}}' });
  assert.equal(await handler(post), upstream);
  assert.equal(forwarded, post);
  assert.equal(await forwarded.text(), '{"changes":{}}');
  const stream = new ReadableStream({ start(controller) { controller.enqueue(new TextEncoder().encode("data: hi\n"));
    controller.close(); } });
  upstream = new Response(stream, { headers: { "content-type": "text/event-stream" } });
  assert.equal(await handler(request("/api/sessions/test/events")), upstream);
  assert.equal(await upstream.text(), "data: hi\n");

  const main = fs.readFileSync(path.join(__dirname, "..", "desktop", "main.js"), "utf8");
  const accessible = new Set(["/repo/.venv/bin/freehand", "/resources/freehand/freehand", "/installed/freehand"]);
  const context = vm.createContext({ __dirname: "/repo/desktop", path, os, app: { isPackaged: false },
    process: { env: { PATH: "/installed" }, platform: "darwin", resourcesPath: "/resources" },
    fs: { constants: { X_OK: 1 }, accessSync(file) { if (!accessible.has(file)) throw new Error("missing"); } },
    readState: () => ({}), launcher,
  });
  vm.runInContext(main.slice(main.indexOf("function findFreehand()"), main.indexOf("const statePath =")), context);
  const cli = () => vm.runInContext("findFreehand()", context);
  assert.equal(cli(), "/repo/.venv/bin/freehand");
  context.process.env.FREEHAND_BIN = "/explicit/freehand";
  assert.equal(cli(), "/explicit/freehand");
  delete context.process.env.FREEHAND_BIN;
  context.app.isPackaged = true;
  assert.equal(cli(), "/resources/freehand/freehand");
  context.app.isPackaged = false;
  accessible.delete("/repo/.venv/bin/freehand");
  accessible.delete("/resources/freehand/freehand");
  assert.equal(cli(), "/installed/freehand");

  // Simulate win32 path semantics on Linux; no Windows executable or installer is needed for these contracts.
  const windows = path.win32;
  const windowsAccessible = new Set([
    "C:\\Freehand Build\\resources\\freehand\\freehand.exe",
    "C:\\Users\\test\\AppData\\Local\\Programs\\Freehand\\freehand.exe",
  ]);
  const windowsFs = { constants: { X_OK: 1 }, accessSync(file) {
    if (!windowsAccessible.has(file)) throw new Error("missing");
  } };
  const base = { platform: "win32", resourcesPath: "C:\\Freehand Build\\resources",
    checkoutRoot: "C:\\src\\FreeHand", env: { PATH: "C:\\empty" }, home: "C:\\Users\\test",
    packaged: true, chosen: null, fsApi: windowsFs, pathApi: windows };
  assert.equal(launcher.findExecutable(base), "C:\\Freehand Build\\resources\\freehand\\freehand.exe");
  windowsAccessible.delete("C:\\Freehand Build\\resources\\freehand\\freehand.exe");
  assert.equal(launcher.findExecutable({ ...base, env: { ...base.env,
    LOCALAPPDATA: "C:\\Users\\test\\AppData\\Local" } }),
  "C:\\Users\\test\\AppData\\Local\\Programs\\Freehand\\freehand.exe");
  const explicitWindows = { ...base, env: { ...base.env, FREEHAND_BIN: "D:\\tools & tests\\freehand.exe" } };
  assert.equal(launcher.findExecutable(explicitWindows), "D:\\tools & tests\\freehand.exe");
  assert.equal(launcher.findExecutable({ ...base, env: { PATH: "C:\\empty" } }), null);
  windowsAccessible.add("C:\\Freehand Build\\resources\\freehand\\freehand.exe");
  assert.equal(launcher.findExecutable({ ...base, allowOverrides: false, chosen: "D:\\attacker\\freehand.exe",
    env: { ...base.env, FREEHAND_BIN: "D:\\attacker\\freehand.exe", PATH: "D:\\attacker" } }),
  "C:\\Freehand Build\\resources\\freehand\\freehand.exe");
  windowsAccessible.delete("C:\\Freehand Build\\resources\\freehand\\freehand.exe");
  assert.equal(launcher.findExecutable({ ...base, allowOverrides: false,
    env: { ...base.env, FREEHAND_BIN: "D:\\attacker\\freehand.exe" } }), null);
  assert.equal(launcher.bundledExecutable("C:\\resources", "darwin", windows),
    "C:\\resources\\freehand\\freehand", "non-Windows names stay unchanged even with win32 path semantics");
  const launch = launcher.serviceLaunch("C:\\Freehand Build & Test\\freehand.exe", "win32");
  assert.equal(launch.file, "C:\\Freehand Build & Test\\freehand.exe");
  assert.deepEqual(launch.args, ["web", "--background"]);
  assert.equal(launch.windowsVerbatimArguments, true);
  assert.deepEqual(launcher.serviceLaunch("/opt/Freehand Build/freehand", "linux"), {
    file: "/opt/Freehand Build/freehand", args: ["web", "--background"], windowsVerbatimArguments: false,
  });
  assert.throws(() => launcher.serviceLaunch("bad\0exe", "win32"), /valid Freehand executable/);

  // Exercise the real startServer function with a fake child process; no Electron window or model service is needed.
  const spawned = [];
  const { EventEmitter } = require("node:events");
  const serviceContext = vm.createContext({
    launcher, process: { platform: "win32" }, URL, lastFolder: () => "C:\\work folder",
    setTimeout: () => 1, clearTimeout() {},
    spawn(file, args, options) {
      spawned.push({ file, args: Array.from(args), options });
      const child = new EventEmitter();
      child.stdout = new EventEmitter();
      child.stderr = new EventEmitter();
      child.kill = () => {};
      queueMicrotask(() => {
        child.stdout.emit("data", JSON.stringify({ url: "http://127.0.0.1:8123/?token=synthetic", stale: false }));
        child.emit("exit", 0);
      });
      return child;
    },
  });
  const startSource = main.slice(main.indexOf("function startServer(bin)"), main.indexOf("// While the app is open"));
  vm.runInContext(startSource, serviceContext);
  const server = await vm.runInContext('startServer("C:\\\\Freehand Build & Test\\\\freehand.exe")', serviceContext);
  assert.equal(server.url, "http://127.0.0.1:8123/?token=synthetic");
  assert.equal(spawned.length, 1);
  assert.equal(spawned[0].file, "C:\\Freehand Build & Test\\freehand.exe");
  assert.deepEqual(spawned[0].args, ["web", "--background"]);
  assert.equal(spawned[0].options.cwd, "C:\\work folder");
  assert.equal(spawned[0].options.windowsVerbatimArguments, true);
  assert.deepEqual(Array.from(spawned[0].options.stdio), ["ignore", "pipe", "pipe"]);

  let setShortcuts, remembered;
  const shortcuts = vm.createContext({ trusted: () => true, buildMenu() {},
    remember(value) { remembered = value; }, ipcMain: { handle(name, handler) {
      assert.equal(name, "set-shortcuts"); setShortcuts = handler;
    } },
  });
  vm.runInContext(main.slice(main.indexOf('ipcMain.handle("set-shortcuts"')), shortcuts);
  setShortcuts({}, { new: "Mod+N", panel: "Mod+Alt+B" });
  assert.equal(remembered.shortcuts.panel, "Mod+Alt+B");
  assert.throws(() => setShortcuts({}, { panel: "Mod+Q" }), /conflicting/);
}

check().then(() => console.log("ok")).catch((error) => { console.error(error); process.exitCode = 1; })
  .finally(() => fs.rmSync(root, { recursive: true, force: true }));

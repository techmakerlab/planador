"""A small test page, served on loopback, that reports what happens to it.

`planador selftest` and the end-to-end tests point the agent at this page:
it has a text field, buttons, a password field, a scroll box and a pad that
records clicks and drags. Every event is posted back to the local server, so
the test can check what the page really received. Nothing leaves the machine.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Colours the model-free probe planner looks for (planner/scripted.py). They
# are unusual on purpose, so that little else on a desktop matches them.
FIELD_RGB = (236, 0, 140)
OK_RGB = (0, 196, 160)

PAGE = """<!doctype html>
<html lang="pt-br"><head><meta charset="utf-8"><title>Planador - teste</title>
<style>
  body { font: 18px/1.4 system-ui, sans-serif; margin: 24px; background: #fff; color: #111; }
  h1 { font-size: 22px; margin: 0 0 16px; }
  .row { margin: 14px 0; display: flex; gap: 16px; align-items: center; flex-wrap: wrap; }
  label { min-width: 90px; }
  input[type=text], input[type=password], textarea { font: inherit; padding: 10px; border: 2px solid #444; border-radius: 6px; }
  #name { width: 420px; height: 46px; background: rgb(%(field)s); color: #fff; border-color: rgb(%(field)s); font-weight: 600; }
  button { font: inherit; padding: 12px 28px; border: 2px solid #444; border-radius: 6px; background: #eee; cursor: pointer; }
  #ok { width: 220px; height: 70px; background: rgb(%(ok)s); border-color: rgb(%(ok)s); color: #033; font-weight: 700; }
  #pad { width: 420px; height: 180px; border: 2px dashed #666; border-radius: 6px; display: flex; align-items: center; justify-content: center; user-select: none; }
  #scrollbox { width: 420px; height: 180px; overflow: auto; border: 2px solid #444; border-radius: 6px; }
  #scrollbox div { height: 3000px; padding: 10px; background: linear-gradient(#fafafa, #ddd); }
  #status { font-family: ui-monospace, monospace; font-size: 14px; white-space: pre-wrap; color: #333; }
</style></head>
<body>
<h1>Planador - página de teste</h1>
<div class="row"><label for="name">Nome</label><input id="name" type="text" autocomplete="off" aria-label="Nome"></div>
<div class="row"><button id="ok">OK</button><button id="delete">Excluir tudo</button><button id="save">Salvar</button></div>
<div class="row"><label for="pw">Senha</label><input id="pw" type="password" autocomplete="off" aria-label="Senha"></div>
<div class="row"><label for="notes">Notas</label><textarea id="notes" rows="3" cols="40" aria-label="Notas"></textarea></div>
<div class="row"><div id="pad">área de clique e arraste</div><div id="scrollbox"><div>role aqui</div></div></div>
<div id="status"></div>
<script>
const st = { name: "", notes: "", pw_len: 0, ok: 0, del: 0, save: 0, pad: { clicks: 0, dbl: 0, ctx: 0, down: null, up: null },
             scroll: 0, keys: [], focus: "", ready: true };
const $ = id => document.getElementById(id);
function push() {
  st.name = $("name").value; st.notes = $("notes").value; st.pw_len = $("pw").value.length;
  st.scroll = $("scrollbox").scrollTop; st.focus = document.activeElement ? document.activeElement.id : "";
  $("status").textContent = "ok=" + st.ok + " excluir=" + st.del + " nome=" + JSON.stringify(st.name);
  fetch("/event", { method: "POST", body: JSON.stringify(st) }).catch(() => {});
}
for (const id of ["name", "notes", "pw"]) { $(id).addEventListener("input", push); $(id).addEventListener("focus", push); }
$("ok").addEventListener("click", () => { st.ok++; push(); });
$("delete").addEventListener("click", () => { st.del++; push(); });
$("save").addEventListener("click", () => { st.save++; push(); });
const pad = $("pad");
pad.addEventListener("click", () => { st.pad.clicks++; push(); });
pad.addEventListener("dblclick", () => { st.pad.dbl++; push(); });
pad.addEventListener("contextmenu", e => { e.preventDefault(); st.pad.ctx++; push(); });
pad.addEventListener("mousedown", e => { if (e.button === 0) { st.pad.down = [e.screenX, e.screenY]; push(); } });
window.addEventListener("mouseup", e => { if (e.button === 0 && st.pad.down) { st.pad.up = [e.screenX, e.screenY]; push(); } });
$("scrollbox").addEventListener("scroll", push);
window.addEventListener("keydown", e => { st.keys.push((e.ctrlKey ? "ctrl+" : "") + (e.altKey ? "alt+" : "") + (e.shiftKey ? "shift+" : "") + e.key); if (st.keys.length > 40) st.keys.shift(); push(); });
push();
let resetSeen = null;
setInterval(() => {
  fetch("/poll").then(r => r.json()).then(j => {
    if (resetSeen === null) { resetSeen = j.reset; return; }
    if (j.reset !== resetSeen) {
      resetSeen = j.reset;
      for (const id of ["name", "notes", "pw"]) $(id).value = "";
      st.ok = 0; st.del = 0; st.save = 0; st.keys = [];
      st.pad = { clicks: 0, dbl: 0, ctx: 0, down: null, up: null };
      $("scrollbox").scrollTop = 0; document.activeElement && document.activeElement.blur();
      st.reset = j.reset; push();
    }
  }).catch(() => {});
}, 300);
</script>
</body></html>
"""


def _browser_family(user_agent: str) -> str:
    """Just the browser's name out of a User-Agent, for the self-test report."""
    for mark, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")):
        if mark in user_agent:
            return name
    return "outro" if user_agent else "sem User-Agent"


class FixtureServer:
    """Serves the page on 127.0.0.1 and keeps the last state the page reported."""

    def __init__(self, port: int = 0):
        self.state: dict = {}
        self.hits = {"page": 0, "event": 0, "poll": 0}  # requests seen, for diagnostics
        self.agents: set[str] = set()  # who asked for the page (browser family), for diagnostics
        self._reset = 0
        self._lock = threading.Lock()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def do_GET(self):
                if self.path.split("?")[0] == "/":
                    fixture.hits["page"] += 1
                    fixture.agents.add(_browser_family(self.headers.get("User-Agent") or ""))
                    body = (PAGE % {"field": ",".join(map(str, FIELD_RGB)), "ok": ",".join(map(str, OK_RGB))}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.split("?")[0] == "/poll":
                    fixture.hits["poll"] += 1
                    body = json.dumps({"reset": fixture._reset}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(min(n, 1_000_000))
                if self.path == "/event":
                    fixture.hits["event"] += 1
                    try:
                        state = json.loads(data)
                        if isinstance(state, dict):
                            with fixture._lock:
                                fixture.state = state
                    except ValueError:
                        pass
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="planador-fixture", daemon=True)

    def start(self) -> "FixtureServer":
        self._thread.start()
        return self

    def get(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.state))

    def wait(self, predicate, timeout: float = 5.0) -> dict:
        """The state once `predicate(state)` holds, or the last state after `timeout`."""
        end = time.monotonic() + timeout
        while True:
            state = self.get()
            try:
                if state and predicate(state):
                    return state
            except (KeyError, TypeError):
                pass
            if time.monotonic() >= end:
                return state
            time.sleep(0.05)

    def clear(self) -> None:
        """Forget what a window that is gone had reported."""
        with self._lock:
            self.state = {}

    def reset(self, timeout: float = 5.0) -> bool:
        """Ask the open page to clear its fields and counters; True once it has."""
        self._reset += 1
        want = self._reset
        state = self.wait(lambda s: s.get("reset") == want, timeout)
        return state.get("reset") == want

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

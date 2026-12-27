"""Shared fixtures. The end-to-end ones need Linux with Xvfb and Playwright's
Chromium; where those are missing the tests that use them are skipped."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

# on Windows a .cmd beside the script runs it with this Python
FAKE_CLAUDE = str(Path(__file__).parent / "fake_claude" / ("claude.cmd" if sys.platform == "win32" else "claude"))
SCREEN = (2560, 1440)  # larger than the planner's 1280 px image, so the mapping is really exercised


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    """Environment for the fake CLI: returns a helper to set its mode and read its call log."""
    state = tmp_path / "fake-state"
    state.mkdir()
    monkeypatch.setenv("FAKE_CLAUDE_STATE", str(state))
    monkeypatch.delenv("FAKE_CLAUDE_MODE", raising=False)
    monkeypatch.delenv("FAKE_CLAUDE_HELP", raising=False)
    monkeypatch.setenv("PLANADOR_TEST_PYTHON", sys.executable)

    class Fake:
        bin = FAKE_CLAUDE

        def mode(self, mode, script=None):
            monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
            if script is not None:
                path = state / "script.json"
                path.write_text(json.dumps(script), encoding="utf-8")
                monkeypatch.setenv("FAKE_CLAUDE_SCRIPT", str(path))
            return self

        def heartbeats(self):
            alive = state / "alive"
            return alive.stat().st_size if alive.exists() else 0

        def calls(self):
            log = state / "calls.jsonl"
            if not log.exists():
                return []
            return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    return Fake()


@pytest.fixture(scope="session")
def xdisplay():
    if sys.platform != "linux" or not shutil.which("Xvfb"):
        pytest.skip("needs Linux with Xvfb")
    number = 90 + os.getpid() % 9
    name = f":{number}"
    proc = subprocess.Popen(
        ["Xvfb", name, "-screen", "0", f"{SCREEN[0]}x{SCREEN[1]}x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(1.0)
    if proc.poll() is not None:
        pytest.skip("Xvfb did not start")
    old = os.environ.get("DISPLAY")
    os.environ["DISPLAY"] = name
    yield name
    if old is None:
        os.environ.pop("DISPLAY", None)
    else:
        os.environ["DISPLAY"] = old
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="session")
def chromium_exe():
    """Path of Playwright's Chromium, asked in a separate process (the sync API cannot be started twice in one)."""
    code = "from playwright.sync_api import sync_playwright as s\nwith s() as p: print(p.chromium.executable_path)"
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no Chromium: {exc}")
    path = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
    if r.returncode != 0 or not os.path.isfile(path):
        pytest.skip("no Chromium from Playwright")
    return path


@pytest.fixture(scope="session")
def browser(xdisplay):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("needs Playwright")
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(
                headless=False,
                args=[
                    "--window-position=0,0",
                    f"--window-size={SCREEN[0]},{SCREEN[1]}",
                    "--force-device-scale-factor=1",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-background-networking",
                    "--disable-sync",
                    "--disable-component-update",
                ],
                env={**os.environ, "DISPLAY": xdisplay},
            )
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium did not start: {exc}")
        yield b
        b.close()


class Stage:
    """The fixture page open in a real browser on the virtual screen, and an X11 backend."""

    def __init__(self, server, page, backend):
        self.server = server
        self.page = page
        self.backend = backend

    def offset(self):
        """Where the page's top-left is on the screen (the browser's own bars are above it)."""
        sx, sy, ow, oh, iw, ih = self.page.evaluate(
            "[screenX, screenY, outerWidth, outerHeight, innerWidth, innerHeight]"
        )
        return sx + (ow - iw) // 2, sy + (oh - ih)

    def screen_rect(self, selector):
        box = self.page.locator(selector).bounding_box()
        ox, oy = self.offset()
        return (round(box["x"] + ox), round(box["y"] + oy), round(box["width"]), round(box["height"]))

    def image_point(self, selector, max_edge=1280, fx=0.5, fy=0.5):
        """A point inside an element, in the pixels of the screenshot the planner sees."""
        left, top, w, h = self.screen_rect(selector)
        scale = max(SCREEN) / max_edge
        return round((left + w * fx) / scale), round((top + h * fy) / scale)

    def state(self):
        return self.server.get()

    def wait(self, predicate, timeout=5.0):
        return self.server.wait(predicate, timeout)


@pytest.fixture
def stage(browser, xdisplay):
    from planador.backends.x11 import x11_backend
    from planador.fixture import FixtureServer

    server = FixtureServer().start()
    context = browser.new_context(no_viewport=True)
    page = context.new_page()
    page.goto(server.url)
    page.bring_to_front()
    server.wait(lambda s: s.get("ready"), 5)
    backend = x11_backend(xdisplay)
    backend.input.move(5, SCREEN[1] - 5)  # park the pointer away from the page's controls
    time.sleep(0.2)
    yield Stage(server, page, backend)
    backend.close()
    context.close()
    server.stop()

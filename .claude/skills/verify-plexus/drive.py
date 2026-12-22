#!/usr/bin/env python3
"""Drive a running Plexus in a headless Edge or Chrome, as a user would, and keep the evidence.

Helper of the verify-plexus skill (``.claude/skills/verify-plexus/SKILL.md``). Run it
from the repo root with the repo's ``.venv`` Python (it needs ``websockets``, which
``uvicorn[standard]`` brings).

``doctor`` checks an instance you started, read-only apart from one sign-in: the
process listening on each port, ``/api/health`` (database up, startup and
migrations done), ``/api/version`` against ``VERSION``, the Vite page and its
``/api`` proxy reaching the same backend, and a sign-in with the dev admin.

``run`` starts its own headless browser (or attaches to one it kept), signs in
through the login form, runs the steps in the order given, and writes into the
evidence folder a screenshot and the visible text at each ``--shot`` and at a
failure, plus ``result.json`` (steps, console errors, HTTP errors). Exit 0 when
every step passed, 1 at the first failed step.

Steps (repeatable; they run in command-line order):
  --goto PATH         open PATH as if typed in the address bar
  --wait-for CSS      wait for a visible element matching CSS
  --wait-text TEXT    wait for TEXT in the visible text ("CSS >> TEXT": in that element);
                      text matches ignore case and runs of white space
  --absent-text TEXT  fail when TEXT is visible now (same "CSS >> TEXT" form)
  --wait-url TEXT     wait until path + query contains TEXT
  --click CSS         click the first visible match with the mouse
  --click-text TEXT   click the first visible button, link, tab or label whose text is
                      TEXT (exact, else prefix); "CSS >> TEXT" searches inside CSS only
  --fill CSS=VALUE    type into an input or textarea, or choose a select option by
                      value or label (native setter plus input/change: React sees it);
                      VALUE starts at the first = after the selector's last ]
  --fill-label L=V    the same for the field whose <label> (or aria-label) is L; a select
                      option may be given by the start of its label ("CSS >> L=V" scopes it)
  --count CSS=N       wait until exactly N visible elements match CSS
  --drag CSS=A-B      press the mouse at fraction A of the first visible CSS match's width,
                      move to fraction B and release, half way down (0.3-0.6; a chart's
                      drag zoom)
  --press KEY         press Enter, Escape, Tab, Space or an arrow key
  --assert JS         wait until a JavaScript expression is truthy
  --eval JS           record the value of a JavaScript expression
  --fetch PATH        GET an API path from the signed-in page; record status and body
  --post PATH         POST {} with the session's CSRF token: seed data only
                      (/api/sources/sample), never the proof of a journey
  --shot NAME         screenshot NAME.png and visible text NAME.txt; fails when the page
                      shows "Failed to load" or "Something went wrong" (an API or render
                      error) unless --allow-error-text

Examples (Git Bash rewrites an argument starting with / into a Windows path:
keep MSYS_NO_PATHCONV=1 in front, as here):
  MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py doctor --api 8093 --ui 5181
  MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui 5181 \\
      --name smoke --goto / --wait-text "h2.page-title >> Dashboard" --shot dashboard

Sign-in: the first step uses the login form (#login-username, #login-password)
with --user/--password (default the APP_ENV=dev admin, or PLEXUS_VERIFY_USER and
PLEXUS_VERIFY_PASSWORD); --no-login leaves the form to your own steps.

Browser: ``--browser`` or ``PLEXUS_VERIFY_BROWSER``, else Edge, Chrome or Chromium
from PATH and the standard install folders, started headless with its own
profile and a free DevTools port, and closed (profile deleted) at the end.
``--keep-browser`` leaves it running and prints its PID and port; a later run
takes ``--attach <port>``; stop it by that PID when done.

Evidence: ``--out`` or ``PLEXUS_VERIFY_EVIDENCE``, else ``<system temp>/plexus-verify``;
one folder per run, never removed by this script. A folder inside the repo is
refused unless git ignores it.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from websockets.sync.client import connect
except ImportError:  # pragma: no cover - depends on the interpreter
    sys.exit("drive.py needs the websockets package: run it with the repo's .venv Python")

REPO = Path(__file__).resolve().parents[3]
DEFAULT_USER = "admin"
DEFAULT_PASSWORD = "netcontrol"  # the APP_ENV=dev bootstrap admin (netcontrol/app.py)
SIGNED_IN = 'nav[aria-label="Main navigation"]'
# What QueryError and the error boundary show (src/components): a screen with either is broken.
ERROR_TEXTS = ("Failed to load", "Something went wrong")

# Evaluated before every expression: visibility, CSS lookup and text lookup.
PRELUDE = r"""
const vis = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
// Text compares ignore case: innerText applies CSS text-transform (badges show OPEN for Open).
const low = (s) => norm(s).toLowerCase();
const first = (css) => [...document.querySelectorAll(css)].find(vis) || null;
const scope = (css) => (css ? first(css) : document.body);
const CLICKABLE = 'button, a, [role=tab], [role=button], [role=menuitem], [role=option], [role=link], label, summary';
const byText = (css, text) => {
  const root = scope(css);
  if (!root) return null;
  const items = [...root.querySelectorAll(CLICKABLE)].filter(vis);
  const want = low(text);
  return items.find((e) => low(e.innerText) === want) || items.find((e) => low(e.innerText).startsWith(want)) || null;
};
const byLabel = (css, text) => {
  const root = scope(css);
  if (!root) return null;
  for (const l of root.querySelectorAll('label')) {
    if (!vis(l) || low(l.innerText) !== low(text)) continue;
    const c = l.htmlFor ? document.getElementById(l.htmlFor) : l.querySelector('input, select, textarea');
    if (c) return c;
  }
  return [...root.querySelectorAll('input, select, textarea')].find((e) => vis(e) && e.getAttribute('aria-label') === text) || null;
};
const describe = (el) => {
  if (!el) return null;
  const cls = typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\s+/).join('.') : '';
  return el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + cls + ' "' + norm(el.innerText).slice(0, 60) + '"';
};
"""

KEYS = {
    "Enter": (13, "\r"),
    "Escape": (27, ""),
    "Tab": (9, ""),
    "Space": (32, " "),
    "ArrowUp": (38, ""),
    "ArrowDown": (40, ""),
    "ArrowLeft": (37, ""),
    "ArrowRight": (39, ""),
}


class StepFailed(Exception):
    """A step did not reach its expected state."""


def js_expr(body: str) -> str:
    """An expression running ``body`` (which returns a value) after the prelude."""
    return f"(async () => {{ {PRELUDE}\n{body} }})()"


def split_scope(arg: str) -> tuple[str | None, str]:
    """``"CSS >> TEXT"`` into its scope and text; plain text has no scope."""
    if " >> " in arg:
        css, text = arg.split(" >> ", 1)
        return css.strip() or None, " ".join(text.split())
    return None, " ".join(arg.split())


SECRET_KEY_RE = re.compile(r"csrf|token|password|secret|api_key", re.IGNORECASE)


def redact(value: Any) -> Any:
    """``value`` with the text of secret-looking keys replaced (flags such as
    ``must_change_password`` stay): evidence gets shared."""
    if isinstance(value, dict):
        return {
            k: "<redacted>" if isinstance(v, str) and v and SECRET_KEY_RE.search(str(k)) else redact(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def base_url(value: str) -> str:
    """A port number means a local server; anything else is used as a URL."""
    return f"http://127.0.0.1:{value}" if value.isdigit() else value.rstrip("/")


# ── processes and ports ──────────────────────────────────────────────────────


def listeners(port: int) -> list[int]:
    """PIDs listening on a TCP port (``netstat`` on Windows, ``lsof`` elsewhere)."""
    pids: set[int] = set()
    if os.name == "nt":
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, check=False).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 5 and parts[0] == "TCP" and parts[1].rsplit(":", 1)[-1] == str(port):
                if parts[3] == "LISTENING" and parts[4].isdigit():
                    pids.add(int(parts[4]))
    elif shutil.which("lsof"):
        out = subprocess.run(
            ["lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, check=False
        ).stdout
        pids.update(int(p) for p in out.split() if p.isdigit())
    return sorted(pids)


def find_browser(explicit: str | None) -> str:
    """The Chromium-family browser to start: flag, env var, PATH, then install folders."""
    wanted = explicit or os.environ.get("PLEXUS_VERIFY_BROWSER")
    if wanted:
        if Path(wanted).is_file() or shutil.which(wanted):
            return shutil.which(wanted) or wanted
        sys.exit(f"browser not found: {wanted}")
    names = ["msedge", "microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable"]
    names += ["chrome", "chromium", "chromium-browser"]
    for name in names:
        if found := shutil.which(name):
            return found
    candidates: list[Path] = []
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        root = os.environ.get(env)
        if root:
            candidates += [
                Path(root, "Microsoft", "Edge", "Application", "msedge.exe"),
                Path(root, "Google", "Chrome", "Application", "chrome.exe"),
            ]
    candidates += [
        Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    sys.exit("no Edge, Chrome or Chromium found: pass --browser or set PLEXUS_VERIFY_BROWSER")


def kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def http_json(url: str, timeout: float = 5.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # a local CDP endpoint
        return json.loads(resp.read().decode())


class Browser:
    """A headless browser this run started (closed at the end) or one it attaches to."""

    def __init__(self, path: str | None, attach: int | None, viewport: tuple[int, int], keep: bool) -> None:
        self.proc: subprocess.Popen[bytes] | None = None
        self.profile: str | None = None
        self.keep = keep
        if attach is None:
            self.profile = tempfile.mkdtemp(prefix="plexus-verify-profile-")
            args = [
                find_browser(path),
                "--headless=new",
                "--remote-debugging-port=0",  # the browser picks a free port: no clash with other sessions
                f"--user-data-dir={self.profile}",
                f"--window-size={viewport[0]},{viewport[1]}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-sync",
                "--disable-background-networking",
                "--disable-component-update",
                "--no-pings",
                "about:blank",
            ]
            flags: dict[str, Any] = {}
            if os.name == "nt":
                flags["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                flags["start_new_session"] = True
            self.proc = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags
            )
        self.port = attach or 0
        try:
            if attach is None:
                self.port = self._active_port()
            self.version = http_json(f"http://127.0.0.1:{self.port}/json/version").get("Browser", "")
            pages = [t for t in http_json(f"http://127.0.0.1:{self.port}/json/list") if t.get("type") == "page"]
            if not pages:
                raise StepFailed("the browser has no page target")
            self.page_ws = pages[0]["webSocketDebuggerUrl"]
        except BaseException:
            self.keep = False  # a browser that never got going is not worth keeping
            self.close()
            raise

    def _active_port(self) -> int:
        assert self.profile is not None and self.proc is not None
        marker = Path(self.profile, "DevToolsActivePort")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise StepFailed(f"the browser exited at start (code {self.proc.returncode})")
            try:
                first_line = marker.read_text(encoding="utf-8").splitlines()[:1]
            except OSError:  # not written yet, or still open for writing
                first_line = []
            if first_line and first_line[0].isdigit():
                return int(first_line[0])
            time.sleep(0.2)
        raise StepFailed("the browser did not open its DevTools port within 30 s")

    def close(self) -> None:
        if self.proc is None:
            return
        if self.keep:
            print(f"browser kept: pid={self.proc.pid} cdp_port={self.port} profile={self.profile}")
            return
        try:
            with connect(http_json(f"http://127.0.0.1:{self.port}/json/version")["webSocketDebuggerUrl"]) as ws:
                ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
        except Exception:  # the kill below covers a browser that will not close
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        kill_tree(self.proc.pid)
        for _ in range(10):  # the profile is scratch state; files may stay locked for a moment
            shutil.rmtree(self.profile or "", ignore_errors=True)
            if not self.profile or not Path(self.profile).exists():
                break
            time.sleep(0.5)


class Page:
    """One CDP session on a page target, recording console and HTTP errors as they arrive."""

    def __init__(self, ws: Any, timeout: float) -> None:
        self.ws = ws
        self.timeout = timeout
        self.next_id = 0
        self.console_errors: list[str] = []
        self.http_errors: list[dict[str, Any]] = []
        for domain in ("Page", "Runtime", "Network", "Log"):
            self.call(f"{domain}.enable")

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30) -> dict[str, Any]:
        self.next_id += 1
        msg_id = self.next_id
        self.ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StepFailed(f"{method}: no answer from the browser in {timeout:.0f} s")
            try:
                msg = json.loads(self.ws.recv(timeout=remaining))
            except TimeoutError:
                raise StepFailed(f"{method}: no answer from the browser in {timeout:.0f} s") from None
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise StepFailed(f"{method}: {msg['error'].get('message')}")
                return msg.get("result", {})
            self._event(msg)

    def _event(self, msg: dict[str, Any]) -> None:
        method, params = msg.get("method"), msg.get("params", {})
        if method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            args = params.get("args", [])
            self.console_errors.append(" ".join(str(a.get("value", a.get("description", ""))) for a in args)[:500])
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails", {})
            text = details.get("exception", {}).get("description") or details.get("text", "")
            self.console_errors.append(str(text)[:500])
        elif method == "Log.entryAdded" and params.get("entry", {}).get("level") == "error":
            self.console_errors.append(str(params["entry"].get("text", ""))[:500])
        elif method == "Network.responseReceived":
            response = params.get("response", {})
            if int(response.get("status", 0)) >= 400:
                self.http_errors.append({"status": response.get("status"), "url": response.get("url")})

    def js(self, body: str) -> Any:
        result = self.call(
            "Runtime.evaluate", {"expression": js_expr(body), "returnByValue": True, "awaitPromise": True}
        )
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            raise StepFailed(details.get("exception", {}).get("description") or details.get("text", "script error"))
        return result.get("result", {}).get("value")

    def wait(self, body: str, what: str, timeout: float | None = None) -> Any:
        """Poll ``body`` until it returns a truthy value."""
        deadline = time.monotonic() + (timeout or self.timeout)
        last_error = ""
        while time.monotonic() < deadline:
            try:
                value = self.js(body)
                if value:
                    return value
            except StepFailed as exc:
                last_error = f" (last error: {exc})"
            time.sleep(0.25)
        raise StepFailed(f"timed out after {timeout or self.timeout:.0f} s waiting for {what}{last_error}")

    def navigate(self, url: str) -> None:
        self.call("Page.navigate", {"url": url})
        self.wait("return document.readyState === 'complete' && location.href !== 'about:blank';", f"{url} to load")

    def click(self, finder: str, what: str) -> str:
        """Mouse-click the element ``finder`` (a JS expression) returns, once visible, still, enabled and on top."""
        probe = (
            f"const el = {finder}; if (!el) return null;"
            " el.scrollIntoView({block: 'center', inline: 'center'});"
            # A card or dialog that slides in would take the click where the control was.
            " const was = el.getBoundingClientRect(); await new Promise((r) => setTimeout(r, 100));"
            " const r = el.getBoundingClientRect();"
            " const moving = Math.hypot(r.left - was.left, r.top - was.top) > 1; const x = r.left + r.width / 2, y = r.top + r.height / 2;"
            " const hit = document.elementFromPoint(x, y);"
            " const covered = hit && hit !== el && !el.contains(hit) && !hit.contains(el) ? describe(hit) : null;"
            " return {x, y, covered, moving, disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',"
            " label: describe(el)};"
        )
        deadline = time.monotonic() + self.timeout
        target: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            target = self.js(probe)
            if target and not target["covered"] and not target["moving"] and not target["disabled"]:
                break
            time.sleep(0.25)
        else:
            if not target:
                raise StepFailed(f"no visible element for {what}")
            reason = f"covered by {target['covered']}" if target["covered"] else "disabled"
            if target["moving"]:
                reason = "in motion"
            raise StepFailed(f"{what} ({target['label']}) stayed {reason}")
        x, y = target["x"], target["y"]
        self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})
        return str(target["label"])

    def fill(self, finder: str, what: str, value: str) -> None:
        """Set the control ``finder`` (a JS expression) returns; a select takes an option value or label, once it has it."""
        body = (
            f"const el = {finder}; if (!el) return 'missing'; let v = {json.dumps(value)};"
            " if (el instanceof HTMLSelectElement && ![...el.options].some((o) => o.value === v)) {"
            "   const opts = [...el.options];"
            "   const o = opts.find((o) => norm(o.text) === norm(v)) || opts.find((o) => norm(o.text).startsWith(norm(v)));"
            "   if (!o) return 'no option ' + v + ' among: ' + opts.map((o) => norm(o.text)).join(' | ');"
            "   v = o.value; }"
            " const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype"
            "   : el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;"
            " el.focus(); Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);"
            " el.dispatchEvent(new Event('input', {bubbles: true}));"
            " el.dispatchEvent(new Event('change', {bubbles: true}));"
            " return 'set:' + v;"
        )
        deadline = time.monotonic() + self.timeout
        result = "missing"
        while time.monotonic() < deadline:
            result = str(self.js(body))
            if result.startswith("set:"):
                break
            time.sleep(0.25)
        if not result.startswith("set:"):
            raise StepFailed(f"fill {what}: {result}")
        # A controlled React field shows the new value once its state (or the URL) has it.
        target = json.dumps(result[4:])
        try:
            self.wait(f"const el = {finder}; return !!el && el.value === {target};", f"{what} to keep the value")
        except StepFailed:
            raise StepFailed(
                f"fill {what}: the field went back to {self.js(f'const el = {finder}; return el && el.value;')!r}"
            )

    def press(self, key: str) -> None:
        if key not in KEYS:
            raise StepFailed(f"unknown key {key}; use one of {', '.join(KEYS)}")
        code, text = KEYS[key]
        down: dict[str, Any] = {"type": "keyDown", "key": key, "windowsVirtualKeyCode": code}
        if text:
            down["text"] = text
        self.call("Input.dispatchKeyEvent", down)
        self.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "windowsVirtualKeyCode": code})

    def settle(self, limit: float = 10.0) -> bool:
        """Best effort before a screenshot: no visible spinner (aria-busy) for two polls, then two frames."""
        deadline = time.monotonic() + limit
        quiet = 0
        while time.monotonic() < deadline:
            busy = self.js("return [...document.querySelectorAll('[aria-busy=true]')].some(vis);")
            quiet = 0 if busy else quiet + 1
            if quiet >= 2:
                self.js("await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))); return 1;")
                return True
            time.sleep(0.25)
        return False

    def shot(self, folder: Path, name: str) -> list[str]:
        # Park the pointer in the corner: the control clicked last would show its hover style.
        self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
        self.settle()
        png = base64.b64decode(self.call("Page.captureScreenshot", {"format": "png"})["data"])
        (folder / f"{name}.png").write_bytes(png)
        text = self.js("return location.pathname + location.search + '\\n\\n' + document.body.innerText;")
        (folder / f"{name}.txt").write_text(str(text), encoding="utf-8")
        return [f"{name}.png", f"{name}.txt"]


# ── run ──────────────────────────────────────────────────────────────────────


def evidence_folder(out: str | None, name: str) -> Path:
    root = Path(out or os.environ.get("PLEXUS_VERIFY_EVIDENCE") or Path(tempfile.gettempdir(), "plexus-verify"))
    root = root.resolve()
    if root == REPO or REPO in root.parents:
        ignored = subprocess.run(["git", "check-ignore", "-q", str(root / "x")], cwd=REPO, check=False)
        if ignored.returncode != 0:
            sys.exit(
                f"refusing to write evidence into the repo at {root}: use a folder outside it or a git-ignored one"
            )
    folder = root / f"{re.sub(r'[^A-Za-z0-9_.-]+', '-', name)}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=False)
    return folder


def sign_in(page: Page, base: str, user: str, password: str) -> str:
    page.navigate(base + "/")
    state = page.wait(
        f"return first({json.dumps(SIGNED_IN)}) ? 'in' : first('#login-username') ? 'form' : null;",
        "the login form or the signed-in layout",
    )
    if state == "in":
        return "already signed in"
    page.fill("first('#login-username')", "Username", user)
    page.fill("first('#login-password')", "Password", password)
    page.click("first('button[type=submit]')", "the Sign In button")
    outcome = page.wait(
        f"const err = first('.login-error'); if (err) return 'error: ' + norm(err.innerText);"
        f" return first({json.dumps(SIGNED_IN)}) ? 'in' : null;",
        "the signed-in layout after Sign In",
    )
    if outcome != "in":
        raise StepFailed(f"sign-in failed: {outcome}")
    return f"signed in as {user}"


def app_path(arg: str) -> str:
    """An app path with its leading ``/``; refuses one Git Bash turned into a Windows path."""
    if re.match(r"[A-Za-z]:[\\/]", arg):
        raise StepFailed(f"{arg!r} looks like a path Git Bash rewrote: set MSYS_NO_PATHCONV=1 or drop the leading /")
    return arg if arg.startswith("/") else "/" + arg


def run_step(page: Page, base: str, folder: Path, kind: str, arg: str, allow_error_text: bool) -> dict[str, Any]:
    detail: dict[str, Any] = {}
    if kind == "goto":
        page.navigate(arg if "://" in arg else base + app_path(arg))
    elif kind == "wait-for":
        page.wait(f"return !!first({json.dumps(arg)});", f"a visible {arg}")
    elif kind in ("wait-text", "absent-text"):
        css, text = split_scope(arg)
        body = f"const root = scope({json.dumps(css)}); return !!root && low(root.innerText).includes(low({json.dumps(text)}));"
        if kind == "wait-text":
            page.wait(body, f"the text {text!r}" + (f" in {css}" if css else ""))
        elif page.js(body):
            raise StepFailed(f"the text {text!r} is shown" + (f" in {css}" if css else ""))
    elif kind == "wait-url":
        app_path(arg)
        page.wait(f"return (location.pathname + location.search).includes({json.dumps(arg)});", f"a URL with {arg}")
    elif kind == "click":
        detail["clicked"] = page.click(f"first({json.dumps(arg)})", arg)
    elif kind == "click-text":
        css, text = split_scope(arg)
        detail["clicked"] = page.click(f"byText({json.dumps(css)}, {json.dumps(text)})", f"the {text!r} control")
    elif kind == "fill":
        split = arg.find("=", arg.rfind("]") + 1)
        if split < 0:
            raise StepFailed("--fill takes CSS=VALUE")
        page.fill(f"first({json.dumps(arg[:split])})", arg[:split], arg[split + 1 :])
    elif kind == "fill-label":
        css, rest = split_scope(arg) if " >> " in arg else (None, arg)
        label, sep, value = rest.partition("=")
        if not sep:
            raise StepFailed("--fill-label takes LABEL=VALUE")
        page.fill(f"byLabel({json.dumps(css)}, {json.dumps(label.strip())})", f"the {label.strip()!r} field", value)
    elif kind == "count":
        css, _, want = arg.rpartition("=")
        if not css or not want.isdigit():
            raise StepFailed("--count takes CSS=N")
        # Wrapped in a list: wait() polls for a truthy value, and N may be 0.
        detail["count"] = page.wait(
            f"const n = [...document.querySelectorAll({json.dumps(css)})].filter(vis).length; return n === {want} ? [n] : null;",
            f"{want} visible {css}",
        )[0]
    elif kind == "drag":
        css, _, span = arg.rpartition("=")
        low_s, _, high_s = span.partition("-")
        try:
            a, b = float(low_s), float(high_s)
        except ValueError:
            raise StepFailed("--drag takes CSS=A-B, fractions of the width such as canvas=0.3-0.6") from None
        if not css or not (0 <= a <= 1 and 0 <= b <= 1):
            raise StepFailed("--drag takes CSS=A-B, fractions of the width such as canvas=0.3-0.6")
        box = page.js(
            f"const el = first({json.dumps(css)}); if (!el) return null; el.scrollIntoView({{block: 'center'}});"
            " const r = el.getBoundingClientRect(); return {left: r.left, top: r.top, width: r.width, height: r.height};"
        )
        if not box:
            raise StepFailed(f"no visible element for {css}")
        y = box["top"] + box["height"] / 2
        x0, x1 = box["left"] + box["width"] * a, box["left"] + box["width"] * b
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x0, "y": y})
        page.call(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x0, "y": y, "button": "left", "buttons": 1, "clickCount": 1},
        )
        for i in range(1, 9):
            x = x0 + (x1 - x0) * i / 8
            page.call(
                "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "left", "buttons": 1}
            )
        page.call(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x1, "y": y, "button": "left", "buttons": 0, "clickCount": 1},
        )
        detail["dragged"] = f"{css} {a}-{b}"
    elif kind == "press":
        page.press(arg)
    elif kind == "assert":
        detail["value"] = page.wait(f"return ({arg});", f"{arg} to be true")
    elif kind == "eval":
        detail["value"] = page.js(f"return ({arg});")
    elif kind in ("fetch", "post"):
        body = (
            "const opts = {credentials: 'include', headers: {Accept: 'application/json'}};"
            + (
                " const s = await (await fetch('/api/auth/status', opts)).json();"
                " opts.method = 'POST'; opts.body = '{}';"
                " opts.headers = {...opts.headers, 'Content-Type': 'application/json', 'X-CSRF-Token': s.csrf_token};"
                if kind == "post"
                else ""
            )
            + f" const r = await fetch({json.dumps(app_path(arg))}, opts); const t = await r.text();"
            " let b; try { b = JSON.parse(t); } catch { b = t.slice(0, 2000); } return {status: r.status, body: b};"
        )
        detail["response"] = redact(page.js(body))
        if int(detail["response"]["status"]) >= 400:
            raise StepFailed(f"{kind.upper()} {arg} answered {detail['response']['status']}")
    elif kind == "shot":
        detail["files"] = page.shot(folder, re.sub(r"[^A-Za-z0-9_.-]+", "-", arg))
        shown = (folder / detail["files"][1]).read_text(encoding="utf-8")
        if not allow_error_text and (found := [e for e in ERROR_TEXTS if e in shown]):
            raise StepFailed(f"the page shows {found[0]!r}; see {detail['files'][0]}")
    else:
        raise StepFailed(f"unknown step {kind}")
    return detail


def run_plan(page: Page, args: argparse.Namespace, base: str, folder: Path, steps: list[dict[str, Any]]) -> bool:
    """Run the sign-in and the steps in order; stop at the first failure with a screenshot."""
    plan: list[tuple[str, str]] = list(args.steps or [])
    if not args.no_login:
        plan.insert(0, ("sign-in", args.user))
    for index, (kind, arg) in enumerate(plan, 1):
        started = time.monotonic()
        entry: dict[str, Any] = {"step": index, "kind": kind, "arg": arg}
        steps.append(entry)
        try:
            if kind == "sign-in":
                entry["detail"] = sign_in(page, base, args.user, args.password)
            else:
                entry.update(run_step(page, base, folder, kind, arg, args.allow_error_text))
            entry["ok"] = True
        except StepFailed as exc:
            entry["ok"], entry["error"] = False, str(exc)
        entry["ms"] = int((time.monotonic() - started) * 1000)
        try:
            entry["url"] = page.js("return location.pathname + location.search;")
        except StepFailed:  # the page is navigating; the next step waits for it
            entry["url"] = None
        print(
            f"{'ok  ' if entry['ok'] else 'FAIL'} {index:>2} {kind} {arg}"
            + ("" if entry["ok"] else f": {entry['error']}")
        )
        if not entry["ok"]:
            try:
                entry["files"] = page.shot(folder, "failure")
            except StepFailed as exc:
                entry["files"] = f"no failure screenshot: {exc}"
            return False
    return True


def cmd_run(args: argparse.Namespace) -> int:
    base = base_url(args.ui)
    folder = evidence_folder(args.out, args.name)
    width, height = (int(n) for n in args.viewport.lower().split("x"))
    steps: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "name": args.name,
        "base": base,
        "started": dt.datetime.now().isoformat(timespec="seconds"),
    }
    browser: Browser | None = None
    ok = False
    try:
        browser = Browser(args.browser, args.attach, (width, height), args.keep_browser)
        result["browser"] = browser.version
        with connect(browser.page_ws, max_size=None, open_timeout=15) as ws:
            page = Page(ws, args.timeout)
            # Device-size emulation: the headless window alone stops at about 496px wide.
            page.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
            try:
                ok = run_plan(page, args, base, folder, steps)
            finally:
                result["console_errors"], result["http_errors"] = page.console_errors, page.http_errors
    except Exception as exc:  # an error outside the steps still writes result.json and closes the browser
        result["error"] = f"{type(exc).__name__}: {exc}"
        print(f"FAIL {result['error']}")
    finally:
        if browser is not None:
            browser.close()
        result.update(ok=ok, steps=steps, finished=dt.datetime.now().isoformat(timespec="seconds"))
        (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    errors = len(result.get("console_errors", [])), len(result.get("http_errors", []))
    print(
        f"{'PASS' if ok else 'FAIL'} {args.name}: {len(steps)} steps, {errors[0]} console errors, {errors[1]} HTTP errors"
    )
    print(f"evidence: {folder}")
    return 0 if ok else 1


# ── doctor ───────────────────────────────────────────────────────────────────


def cmd_doctor(args: argparse.Namespace) -> int:
    api, ui = base_url(args.api), base_url(args.ui)
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    problems: list[str] = []

    def get(url: str, data: dict[str, Any] | None = None) -> tuple[int, str]:
        request = urllib.request.Request(url, method="POST" if data is not None else "GET")
        if data is not None:
            request.data = json.dumps(data).encode()
            request.add_header("Content-Type", "application/json")
        try:
            with opener.open(request, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except OSError as exc:
            return 0, str(exc)

    def check(label: str, good: bool, detail: str) -> None:
        print(f"{'ok  ' if good else 'FAIL'} {label}: {detail}")
        if not good:
            problems.append(label)

    for label, url in (("backend", api), ("ui", ui)):
        parts = urllib.parse.urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        pids = listeners(port)
        check(
            f"{label} port {port}",
            bool(pids),
            f"listening PID {', '.join(map(str, pids))}" if pids else "nothing listens",
        )
    status, body = get(api + "/api/health")
    check("backend /api/health", status == 200, f"{status} {body[:120]}")
    status, body = get(api + "/api/version")
    want = (REPO / "VERSION").read_text(encoding="utf-8").strip()
    got = json.loads(body).get("version") if status == 200 else None
    check("backend /api/version", got == want, f"{got} (this checkout: {want})")
    status, body = get(api + "/api/auth/login", {"username": args.user, "password": args.password})
    check("sign-in", status == 200, f"{status} as {args.user}" + ("" if status == 200 else f": {body[:160]}"))
    if status == 200:
        status, body = get(api + "/api/auth/status")
        info = json.loads(body) if status == 200 else {}
        must_change = bool(info.get("must_change_password") or (info.get("user") or {}).get("must_change_password"))
        check("session", status == 200 and not must_change, f"{status}, must change password: {must_change}")
    status, body = get(ui + "/")
    check("ui page", status == 200 and 'id="root"' in body, f"{status}")
    status_api, body_api = get(api + "/api/health")
    status_ui, body_ui = get(ui + "/api/health")
    same = False
    if status_api == 200 and status_ui == 200:
        a, b = json.loads(body_api).get("uptime_seconds"), json.loads(body_ui).get("uptime_seconds")
        same = isinstance(a, int) and isinstance(b, int) and abs(a - b) <= 2
    check("ui /api proxy", same, f"{status_ui}, same backend as {api}: {same}")
    print("DOCTOR OK" if not problems else f"DOCTOR FAILED: {', '.join(problems)}")
    return 0 if not problems else 1


# ── command line ─────────────────────────────────────────────────────────────


# The step flags of ``run``, in the order --help lists them.
STEP_FLAGS = (
    "goto wait-for wait-text absent-text wait-url click click-text fill fill-label count drag press assert eval fetch post shot"
).split()


class Step(argparse.Action):
    """Collect every step flag into one ordered list."""

    def __call__(
        self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: Any, option: Any = None
    ) -> None:
        steps = list(getattr(namespace, "steps", None) or [])
        steps.append((self.dest, values))
        namespace.steps = steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    login = argparse.ArgumentParser(add_help=False)
    login.add_argument("--user", default=os.environ.get("PLEXUS_VERIFY_USER", DEFAULT_USER))
    login.add_argument("--password", default=os.environ.get("PLEXUS_VERIFY_PASSWORD", DEFAULT_PASSWORD))

    doctor = sub.add_parser("doctor", parents=[login], help="read-only health check of an instance you started")
    doctor.add_argument("--api", required=True, help="backend port or URL")
    doctor.add_argument("--ui", required=True, help="Vite port or URL")

    run = sub.add_parser(
        "run",
        parents=[login],
        help="sign in and run steps in a headless browser",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    run.add_argument("--ui", required=True, help="Vite port or URL (the app as a user opens it)")
    run.add_argument("--name", default="journey", help="evidence folder prefix")
    run.add_argument("--out", help="evidence root (default PLEXUS_VERIFY_EVIDENCE, else <temp>/plexus-verify)")
    run.add_argument("--browser", help="browser executable (default PLEXUS_VERIFY_BROWSER, else found)")
    run.add_argument("--attach", type=int, help="CDP port of a browser an earlier --keep-browser run left")
    run.add_argument("--keep-browser", action="store_true", help="leave the browser running; prints pid and port")
    run.add_argument("--no-login", action="store_true", help="skip the sign-in step")
    run.add_argument("--allow-error-text", action="store_true", help="a --shot of an error screen does not fail")
    run.add_argument("--timeout", type=float, default=20.0, help="seconds each wait may take")
    run.add_argument(
        "--viewport",
        default="1440x1000",
        help="WIDTHxHEIGHT; applied with device-size emulation, since the headless window alone stops at about"
        " 496px wide (375x812 for a phone; check innerWidth before trusting a phone shot)",
    )
    for flag in STEP_FLAGS:
        run.add_argument(f"--{flag}", dest=flag, action=Step, metavar="ARG")
    run.set_defaults(steps=[])

    args = parser.parse_args(argv)
    return cmd_doctor(args) if args.command == "doctor" else cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())

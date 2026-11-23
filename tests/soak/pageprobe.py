"""One Chromium page kept open for the whole S1 run, measured through the debugging protocol.

No Playwright: the shared environment has none for Python, so this speaks the protocol itself
(`websockets`, synchronous) to a headless Chromium it starts. It loads the server's page, and
reads, on request: the JavaScript heap after a forced collection, the DOM node count, the console
errors and the main-frame navigations that the run did not ask for. The page here is a viewer
(telemetry, Plots, 3D); the harness's Python clients hold control (see `tests/soak/session.py`).

``SOAK_INJECT_PAGE`` (the harness's own, for proving criteria 6, 7 and 8) adds a script to the
page: ``heap:<KB per second>``, ``dom:<nodes per second>`` or ``console:<seconds>``.
"""

# ruff: noqa: SIM105, SIM102
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from websockets.sync.client import connect


def find_chromium() -> Path | None:
    override = os.environ.get("SOAK_CHROME")
    if override and Path(override).is_file():
        return Path(override)
    root = Path.home() / ".cache" / "ms-playwright"
    for pattern in ("chromium-*/chrome-linux*/chrome", "chromium-*/chrome-win*/chrome.exe"):
        found = sorted(root.glob(pattern))
        if found:
            return found[-1]
    return None


def _inject_script(spec: str) -> str:
    kind, _, text = spec.partition(":")
    value = float(text) if text else 1.0
    if kind == "heap":
        return (
            "window.__leak=[];setInterval(()=>window.__leak.push("
            f"new Array({int(value * 128)}).fill(Math.random())),1000);"
        )
    if kind == "dom":
        return (
            "setInterval(()=>{const d=document.createElement('div');"
            f"for(let i=0;i<{int(value)};i++)d.appendChild(document.createElement('span'));"
            "document.body&&document.body.appendChild(d);},1000);"
        )
    if kind == "console":
        return f"setInterval(()=>console.error('soak injected error'),{int(value * 1000)});"
    return ""


# Elements per test id (the page marks its parts with data-testid): the twelve largest, and the
# whole document. Says which part of the page grew (criterion 7).
_PANELS_JS = (
    "(()=>{const o={};document.querySelectorAll('[data-testid]').forEach(e=>{"
    "const k=e.getAttribute('data-testid');o[k]=(o[k]||0)+e.getElementsByTagName('*').length+1});"
    "const top=Object.entries(o).sort((a,b)=>b[1]-a[1]).slice(0,12);"
    "const r=Object.fromEntries(top);r['__all']=document.getElementsByTagName('*').length;"
    "return JSON.stringify(r)})()"
)

# The parts of criterion 7 (ruling 176(a)), in elements: the whole document, the Recording panel,
# the self-test panel, whether the self-test panel shows a result (`selftest-result` exists) and
# the rows of the list of recordings (`record-item`; the `recordings-more` line is not a row).
_PARTS_JS = (
    "(()=>{const n=e=>e?e.getElementsByTagName('*').length+1:0;"
    "const q=t=>document.querySelector('[data-testid=\"'+t+'\"]');"
    "return JSON.stringify({all:document.getElementsByTagName('*').length,"
    "record:n(q('panel-record')),selftest:n(q('panel-selftest')),"
    "result:q('selftest-result')!==null,"
    "rows:document.querySelectorAll('[data-testid=\"record-item\"]').length})})()"
)


class PageProbe:
    def __init__(self, url: str, inject: str = "", size: tuple[int, int] = (1600, 1000)) -> None:
        chrome = find_chromium()
        if chrome is None:
            raise RuntimeError("no Chromium found (set SOAK_CHROME)")
        self.url = url
        self._profile = tempfile.mkdtemp(prefix="soak-chrome-")
        self.proc = subprocess.Popen(
            [
                str(chrome),
                "--headless=new",
                "--no-sandbox",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                "--remote-debugging-port=0",
                f"--user-data-dir={self._profile}",
                f"--window-size={size[0]},{size[1]}",
                "--no-first-run",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert self.proc.stderr is not None
        endpoint = ""
        deadline = time.perf_counter() + 20.0
        while time.perf_counter() < deadline:
            line = self.proc.stderr.readline()
            found = re.search(r"ws://\S+", line)
            if found:
                endpoint = found.group(0)
                break
            if not line and self.proc.poll() is not None:
                break
        if not endpoint:
            self.close()
            raise RuntimeError("Chromium printed no debugging address")
        self._drain_thread = threading.Thread(target=self._drain, daemon=True, name="chrome-stderr")
        self._drain_thread.start()
        self._browser = connect(endpoint, max_size=None, legacy=True)
        self._next = 0
        self.console_errors: list[str] = []
        self.navigations = 0
        self.asked_reloads = 0
        target = self._call_on("Target.createTarget", {"url": "about:blank"})["targetId"]
        attached = self._call_on("Target.attachToTarget", {"targetId": target, "flatten": True})
        self._session = attached["sessionId"]
        for domain in ("Page", "Runtime", "Log", "HeapProfiler"):
            self.call(f"{domain}.enable")
        script = _inject_script(inject)
        if script:
            self.call("Page.addScriptToEvaluateOnNewDocument", {"source": script})
        self.call("Page.navigate", {"url": url})

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for _ in self.proc.stderr:
            pass

    def _call_on(self, method: str, params: dict[str, Any], session: str | None = None) -> Any:
        self._next += 1
        ident = self._next
        message: dict[str, Any] = {"id": ident, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        self._browser.send(json.dumps(message))
        deadline = time.perf_counter() + 30.0
        while time.perf_counter() < deadline:
            try:
                raw = self._browser.recv(timeout=max(deadline - time.perf_counter(), 0.01))
            except TimeoutError:
                break
            data = json.loads(raw)
            if data.get("id") == ident:
                if "error" in data:
                    raise RuntimeError(f"{method}: {data['error']}")
                return data.get("result", {})
            if "method" in data:
                self._event(data)
        raise TimeoutError(f"no answer from the browser to {method}")

    def _event(self, data: dict[str, Any]) -> None:
        method, params = data["method"], data.get("params", {})
        if method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            self.console_errors.append(json.dumps(params.get("args", [])[:1])[:200])
        elif method == "Runtime.exceptionThrown":
            self.console_errors.append(str(params.get("exceptionDetails", {}).get("text")))
        elif method == "Log.entryAdded" and params.get("entry", {}).get("level") == "error":
            self.console_errors.append(params["entry"].get("text", "")[:200])
        elif method == "Page.frameNavigated" and not params.get("frame", {}).get("parentId"):
            if params["frame"].get("url", "").startswith(self.url.split("?")[0]):
                self.navigations += 1

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self._call_on(method, params or {}, self._session)

    def pump(self, seconds: float = 0.2) -> None:
        """Read the events that are waiting (console, navigations)."""
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            try:
                raw = self._browser.recv(timeout=max(end - time.perf_counter(), 0.01))
            except TimeoutError:
                return
            data = json.loads(raw)
            if "method" in data:
                self._event(data)

    def reload(self) -> None:
        """A reload the run asked for (a disturbance): counted apart from unasked navigations."""
        self.asked_reloads += 1
        self.call("Page.reload")

    def measure(self) -> dict[str, Any]:
        """Heap after a forced collection, DOM nodes, errors and navigations so far."""
        self.pump(0.05)
        self.call("HeapProfiler.collectGarbage")
        heap = self.call("Runtime.getHeapUsage")
        dom = self.call("Memory.getDOMCounters")
        self.pump(0.05)
        probe = self.call("Runtime.evaluate", {"expression": _PANELS_JS, "returnByValue": True})
        panels = (probe.get("result") or {}).get("value")
        parts_probe = self.call(
            "Runtime.evaluate", {"expression": _PARTS_JS, "returnByValue": True}
        )
        parts = (parts_probe.get("result") or {}).get("value")
        parts = json.loads(parts) if isinstance(parts, str) else {}
        return {
            "heap_mb": heap["usedSize"] / (1024.0 * 1024.0),
            "dom_panels": json.loads(panels) if isinstance(panels, str) else None,
            "dom_nodes": dom["nodes"],
            "dom_all": parts.get("all"),
            "dom_record": parts.get("record"),
            "dom_selftest": parts.get("selftest"),
            "selftest_result": parts.get("result"),
            "record_rows": parts.get("rows"),
            "console_errors": len(self.console_errors),
            "navigations": self.navigations,
        }

    def unasked_reloads(self) -> int:
        """Main-frame navigations beyond the first load and the reloads that were asked for."""
        return max(self.navigations - 1 - self.asked_reloads, 0)

    def close(self) -> None:
        browser = getattr(self, "_browser", None)
        if browser is not None:
            try:
                browser.close()
            except Exception:  # noqa: BLE001 - already gone
                pass
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        drain = getattr(self, "_drain_thread", None)
        if drain is not None:
            drain.join(3.0)
        if self.proc.stderr is not None:
            self.proc.stderr.close()
        shutil.rmtree(self._profile, ignore_errors=True)

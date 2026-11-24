"""The soak harness's library (M7 section 8, T7.8): parameters, statistics, the result file, the
sampler of the server's process, the server as a child process, and the S1 criteria.

Nothing here is product code and nothing here talks to a robot: the server under test runs
``--sim`` on fake robots on localhost. The numbers of the criteria are the task file's (M7
section 8.2); they are constants in `S1_LIMITS` and are never loosened to make a run pass.

What is judged how
------------------
A criterion that cannot be measured is `INCOMPLETE`, never `PASS` (section 8.2). A run's verdict
is `FAIL` if any criterion failed, else `INCOMPLETE` if any is incomplete, else `PASS`. A failing
criterion never stops a run (section 8.6).

Every length of S1 is a parameter with the task file's value as the default (`SoakParams`): the
run's minutes (`SOAK_MINUTES`, 480), the warm-up (`SOAK_WARMUP_MIN`, 30), the sampling period
(`SOAK_SAMPLE_S`, 60), the length of the "hour" that criteria 9 to 11 bin by (`SOAK_HOUR_S`,
3600) and of the "first and last hour" of criteria 4 and 5 (the same). A short proving run sets
them smaller; the criteria's limits do not change.

Each criterion of S1 and the deliberate break that proves it (acceptance 2). The breaks are made
by the harness's own injector (`tests/soak/inject_site/sitecustomize.py`, switched on by the
environment variable ``SOAK_INJECT`` of the server child; no product file is edited):

    1, 2   memory grows               SOAK_INJECT=memory:<MB per minute>
    3      a thread left per cycle    SOAK_INJECT=threads:<seconds between threads>
    4, 5   a socket not closed        SOAK_INJECT=sockets:<seconds between sockets>
    21     a log file grows           SOAK_INJECT=logfile:<MB per minute>
    9, 11  the loop's period drifts   SOAK_INJECT=drift:<ppm per minute>   (the process's clock runs slow)
    12     (a ticker paced by a relative sleep) is the same drift break: the jog's duration is
           ``(n - 1) x 30 ms`` only while the loop's deadlines are absolute.
    6, 7   the page's heap and DOM    SOAK_INJECT_PAGE=heap:<KB per second> | dom:<nodes per second>
           (a script the harness adds to the page through the debugging protocol)
    8      a console error            SOAK_INJECT_PAGE=console:<seconds between errors>
    14, 15 a feedback gap             a disturbance outside the list (`feedback_silent` held for
           0.5 s with no disturbance recorded) is injected with SOAK_INJECT_FAULT=silent:<every s>
    16..20 (state, other robot, fake counters, log lines): the sim's own counters and the log are
           read as they are; each is proven by the unit self-tests of `tests/soak/test_harness.py`
           on synthetic samples, because the product does not break in those ways on request.
    22, 23 (file sizes and counts): as 21, on the motion-records folder and `backups/`.
    25     the run ends early / the harness raised: a ``SOAK_INJECT=harness`` raises in the sampler.
"""

# ruff: noqa: PLC0415, E501
from __future__ import annotations

import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from tests.portutil import free_port
from tests.uibuildutil import require_real_build, write_stub_build

REPO_ROOT = Path(__file__).resolve().parents[1]
# The harness's HTTP clients keep no connection alive, so that the server's sockets at an idle
# point are the long-lived ones (the pages' and clients' WebSockets), not a keep-alive pool.
NO_KEEPALIVE = httpx.Limits(max_keepalive_connections=0)
PYTHON = sys.executable
LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform == "win32"

# -- the limits of M7 section 8.2 (the task file's numbers; never tuned) -------------------------

S1_LIMITS: dict[str, float] = {
    "memory_slope_mb_h": 2.0,  # 1
    "memory_step_mb": 20.0,  # 2
    "fd_growth": 2.0,  # 4 (Windows: 20)
    "fd_growth_windows": 20.0,
    "heap_slope_mb_h": 1.0,  # 6
    "heap_step_mb": 10.0,  # 6
    "dom_ratio": 1.10,  # 7
    "servoj_median_ms": 30.0,  # 9
    "servoj_median_tol_ms": 0.5,
    "servoj_late_share": 0.001,  # 10 (share above 35 ms)
    "servoj_late_ms": 35.0,
    "servoj_max_ms": 45.0,
    "median_drift_ms": 0.1,  # 11
    "p999_drift_ms": 2.0,
    "jog_duration_tol_ms": 5.0,  # 12
    "servoj_period_ms": 30.0,
    "late_fraction_slack": 0.001,  # 13
    "packet_rate_hz": 125.0,  # 14
    "packet_rate_tol_hz": 2.0,
    "backlog_window_s": 2.0,  # 15
    "other_gap_ms": 45.0,  # 18
    "masters_at_idle": 1.0,  # 19
    "log_total_mb": 61.0,  # 21
    "records_file_bytes": 4 * 1024 * 1024,  # 22 (plus one record: see `RECORD_SLACK_BYTES`)
    "backups_per_kind": 10.0,  # 23
}
RECORD_SLACK_BYTES = 4096  # "plus one record"; a motion record is well below this


@dataclass(frozen=True)
class SoakParams:
    """What a run is told: the task file's values by default."""

    minutes: float = 480.0
    warmup_min: float = 30.0
    sample_s: float = 60.0
    hour_s: float = 3600.0
    cycle_scale: float = 1.0  # 1.0: a cycle of about 5 minutes
    out_dir: Path = REPO_ROOT / "data" / "soak"
    inject: str = ""
    inject_page: str = ""
    expected_codes: tuple[str, ...] = ()
    disturbances: tuple[str, ...] = ()  # empty: the whole list in order
    page: bool = True

    @property
    def warmup_s(self) -> float:
        return self.warmup_min * 60.0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> SoakParams:
        e = os.environ if env is None else env
        return cls(
            minutes=float(e.get("SOAK_MINUTES", "480")),
            warmup_min=float(e.get("SOAK_WARMUP_MIN", "30")),
            sample_s=float(e.get("SOAK_SAMPLE_S", "60")),
            hour_s=float(e.get("SOAK_HOUR_S", "3600")),
            cycle_scale=float(e.get("SOAK_CYCLE_SCALE", "1.0")),
            out_dir=Path(e.get("SOAK_OUT", str(REPO_ROOT / "data" / "soak"))),
            inject=e.get("SOAK_INJECT", ""),
            inject_page=e.get("SOAK_INJECT_PAGE", ""),
            expected_codes=tuple(c for c in e.get("SOAK_EXPECTED_CODES", "").split(",") if c),
            disturbances=tuple(c for c in e.get("SOAK_DISTURBANCES", "").split(",") if c),
            page=e.get("SOAK_PAGE", "1") != "0",
        )


# -- statistics -------------------------------------------------------------------------------


def slope(xs: list[float], ys: list[float]) -> float | None:
    """Least-squares slope of ys on xs; None for fewer than three points or no spread in xs."""
    n = len(xs)
    if n < 3 or len(ys) != n:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0.0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx


def median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def percentile(values: list[float], fraction: float) -> float | None:
    """Nearest-rank percentile (fraction 0..1)."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]


# -- the result -------------------------------------------------------------------------------


@dataclass
class Criterion:
    number: int
    figure: str
    limit: str
    measured: str
    status: str  # PASS, FAIL, INCOMPLETE, REPORTED


TOO_SHORT = "TOO SHORT"
# Thread pools whose threads start on demand and end when idle: the asyncio default executor
# (``asyncio_<n>``, at most ``min(32, cpu_count + 4)``) and anyio's worker threads of the web
# framework's blocking calls (``AnyIO worker th``, its default limiter of 40). Measured: the first
# cycle had four more of the second kind than a later idle point (they end after 10 s idle).
POOL_NAME = re.compile(r"^(asyncio_\d+|AnyIO worker th.*)$")
ANYIO_BOUND = 40


def recordings_shown_max() -> int:
    """The page's bound on the list of recordings, read as text from the Record panel's source
    so that the harness cannot drift from the page; an error that says so if it cannot be read."""
    path = REPO_ROOT / "frontend" / "src" / "panels" / "record" / "RecordPanel.tsx"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"criterion 7 cannot read RECORDINGS_SHOWN_MAX: {exc!r}") from exc
    found = re.search(r"export const RECORDINGS_SHOWN_MAX\s*=\s*(\d+)\s*;", text)
    if found is None:
        raise RuntimeError(f"criterion 7: no `RECORDINGS_SHOWN_MAX = <n>` in {path}")
    return int(found.group(1))


def _dom_parts(sample: dict[str, Any]) -> tuple[int, int, int, bool, int | None]:
    """(outside the two panels, the Recording panel, the self-test panel's nodes if it shows a
    result else 0, has a result, rows of the list) of one sample, in elements. A sample from
    before the probe gave the parts has its `dom_nodes` as the whole and no panels."""
    if sample.get("dom_all") is None:
        return int(sample.get("dom_nodes") or 0), 0, 0, False, None
    record = int(sample.get("dom_record") or 0)
    selftest = int(sample.get("dom_selftest") or 0)
    has_result = bool(sample.get("selftest_result"))
    return (
        int(sample["dom_all"]) - record - selftest,
        record,
        selftest if has_result else 0,
        has_result,
        sample.get("record_rows"),
    )


def judge_dom(page: list[dict[str, Any]], limit: float) -> Criterion:
    """Criterion 7 (ruling 176(a)): the whole document in three parts at the idle points:
    (a) outside the Recording panel and the self-test panel, at most `limit` x the first cycle's;
    (b) the list never above the page's bound of rows, and from the first idle point with the
    bound's rows on at most `limit` x that point's nodes; (c) the self-test panel at most
    `limit` x its nodes at the first idle point with a result. A part whose reference the run did
    not reach is judged by what can be judged; none of this is TOO SHORT."""
    idle = [
        _dom_parts(s) for s in page if s.get("idle") and (s.get("dom_all") or s.get("dom_nodes"))
    ]
    figure = "page DOM nodes at the last idle point: (a) outside the two panels, (b) Recording panel, (c) self-test panel"
    limit_text = (
        f"(a) <= {limit} x the first cycle's; (b) rows <= bound, then <= {limit} x the first "
        f"full list's; (c) <= {limit} x the first result's"
    )
    if len(idle) < 2:
        return ok(7, figure, limit_text, "n/a", None)
    bound = recordings_shown_max()
    good_a = idle[-1][0] <= limit * idle[0][0]
    rows = [r[4] for r in idle if r[4] is not None]
    max_rows = max(rows, default=None)
    good_b = max_rows is None or max_rows <= bound
    full = next((r for r in idle if r[4] is not None and r[4] >= bound), None)
    if full is not None and good_b:
        good_b = idle[-1][1] <= limit * full[1]
    first_result = next((r for r in idle if r[3]), None)
    good_c = True
    if first_result is not None:
        good_c = idle[-1][2] <= limit * first_result[2]
    b_ref = "never full" if full is None else str(full[1])
    c_ref = "no result" if first_result is None else str(first_result[2])
    measured = (
        f"(a) {idle[0][0]} -> {idle[-1][0]} ({idle[-1][0] / max(idle[0][0], 1):.3f}); "
        f"(b) {b_ref} -> {idle[-1][1]}, rows at most {max_rows} of {bound}; "
        f"(c) {c_ref} -> {idle[-1][2]}"
    )
    return ok(7, figure, limit_text, measured, good_a and good_b and good_c)


def pool_bound() -> int:
    """The bound of the asyncio default executor: ``min(32, cpu_count + 4)`` (`concurrent.futures`)."""
    return min(32, (os.cpu_count() or 1) + 4)


# The shortest run for which a criterion that compares times means anything (a number that a run
# below it measures is shown, but never judged: PASS or FAIL on it would say nothing). Chosen from
# the 10-minute proving runs: the server's memory was still rising at 230 MB/h after a 2-minute
# warm-up and the page heap's slope was 3 MB/h, both transients of the first minutes (logs,
# recordings and caches filling), so a slope needs a full hour after the 30-minute warm-up and at
# least 30 samples in it; two half-hour windows (criterion 2) need an hour after the warm-up too;
# the hour windows of 4 and 11 need real hours (`SOAK_HOUR_S` 3600) and two of them; a share of
# 0.001 (criterion 10) needs a thousand intervals to be resolved.
MIN_SLOPE_SPAN_S = 3600.0
MIN_SLOPE_SAMPLES = 30
MIN_STEP_SPAN_S = 3600.0
MIN_HOURS_RUN_S = 7200.0
MIN_INTERVALS = 1000


def too_short(
    criteria: list[Criterion],
    samples: list[dict[str, Any]],
    arrivals: dict[str, Any],
    params: SoakParams,
) -> list[Criterion]:
    """Turn the PASS or FAIL of a criterion that needs a length the run does not have into
    ``TOO SHORT`` (the measured value stays, so the number is still reported)."""
    end_s = max([s["t_s"] for s in samples], default=0.0)
    after = [s for s in samples if s["t_s"] >= params.warmup_s]
    span = (after[-1]["t_s"] - after[0]["t_s"]) if len(after) > 1 else 0.0
    n_iv = sum(1 for items in arrivals.values() for a in items if not a.get("disturbed"))
    needs = {
        1: (span >= MIN_SLOPE_SPAN_S and len(after) >= MIN_SLOPE_SAMPLES, "slope span"),
        2: (span >= MIN_STEP_SPAN_S, "two half-hour windows"),
        4: (end_s >= MIN_HOURS_RUN_S and params.hour_s >= 3600.0, "first and last hour"),
        6: (span >= MIN_SLOPE_SPAN_S and len(after) >= MIN_SLOPE_SAMPLES, "slope span"),
        10: (n_iv >= MIN_INTERVALS, "intervals"),
        11: (end_s >= MIN_HOURS_RUN_S and params.hour_s >= 3600.0, "hour bins"),
    }
    for c in criteria:
        enough, what = needs.get(c.number, (True, ""))
        if not enough and c.status in ("PASS", "FAIL"):
            c.measured = f"{c.measured} [too short: needs {what}]"
            c.status = TOO_SHORT
    return criteria


def verdict_of(criteria: list[Criterion]) -> str:
    states = {c.status for c in criteria}
    if "FAIL" in states:
        return "FAIL"
    if "INCOMPLETE" in states or TOO_SHORT in states:
        return "INCOMPLETE"
    return "PASS"


def ok(number: int, figure: str, limit: str, measured: str, good: bool | None) -> Criterion:
    """A judged criterion: `good` None means it could not be measured."""
    status = "INCOMPLETE" if good is None else ("PASS" if good else "FAIL")
    return Criterion(number, figure, limit, measured, status)


def git_facts() -> dict[str, Any]:
    def run(*args: str) -> str | None:
        try:
            done = subprocess.run(
                ["git", *args],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        except OSError:
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    commit = run("rev-parse", "HEAD")
    changed = run("status", "--porcelain", "--untracked-files=no")
    return {
        "commit": commit or "unknown",
        "checkout_clean": None if changed is None else changed == "",
    }


def machine_facts() -> dict[str, str]:
    """The machine as `scripts/pc_tests.py` reports it (same field names), without importing it."""
    cpu = platform.processor() or "unknown"
    if LINUX:
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("model name"):
                    cpu = line.split(":", 1)[1].strip()
                    break
        except OSError:
            pass
    load = ""
    if hasattr(os, "getloadavg"):
        load = " ".join(f"{v:.2f}" for v in os.getloadavg())
    return {
        "System": platform.platform(),
        "CPU": cpu,
        "Logical cores": str(os.cpu_count()),
        "Python (tool)": platform.python_version(),
        "Load average at start": load or "n/a",
    }


class Result:
    """What one run collects, and writes as ``soak-<profile>-<UTC time>.json`` and ``.txt``."""

    def __init__(self, profile: str, config: dict[str, Any], out_dir: Path) -> None:
        self.profile = profile
        self.config = config
        self.out_dir = out_dir
        self.start_utc = datetime.now(UTC)
        self.end_utc: datetime | None = None
        self.samples: list[dict[str, Any]] = []
        self.criteria: list[Criterion] = []
        self.disturbances: list[dict[str, Any]] = []
        self.unexpected: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self.extra: dict[str, Any] = {}
        self.harness_error: str | None = None

    def unexpected_event(self, what: str, log_lines: list[str] | None = None) -> None:
        self.unexpected.append(
            {"t_utc": datetime.now(UTC).isoformat(), "what": what, "log_before": log_lines or []}
        )

    @property
    def verdict(self) -> str:
        return verdict_of(self.criteria)

    def document(self) -> dict[str, Any]:
        return {
            "format_version": 1,
            "profile": self.profile,
            "machine": machine_facts(),
            **git_facts(),
            "config": self.config,
            "start_utc": self.start_utc.isoformat(),
            "end_utc": (self.end_utc or datetime.now(UTC)).isoformat(),
            "samples": self.samples,
            "criteria": [asdict(c) for c in self.criteria],
            "disturbances": self.disturbances,
            "unexpected": self.unexpected,
            "notes": self.notes,
            "extra": self.extra,
            "verdict": self.verdict,
        }

    def text(self) -> str:
        doc = self.document()
        lines = [
            f"Soak {self.profile}: {doc['verdict']}",
            f"commit {doc['commit']} (checkout clean: {doc['checkout_clean']})",
            f"{doc['start_utc']} to {doc['end_utc']}",
            "machine: " + "; ".join(f"{k}={v}" for k, v in doc["machine"].items()),
            "config: " + json.dumps(self.config, default=str, sort_keys=True),
            "",
            "criteria (number, figure, limit, measured, status):",
        ]
        for c in self.criteria:
            # `name = value limit verdict` (what scripts/pc_tests.py copies into its report)
            lines.append(
                f"criterion {c.number} {c.figure} = {c.measured} limit {c.limit} {c.status}"
            )
        lines.append("")
        lines.append(f"disturbances: {len(self.disturbances)}")
        for d in self.disturbances:
            lines.append(
                f"  {d.get('t_utc', '?')} {d.get('robot', '?')} {d.get('name', '?')}: "
                f"state {d.get('state_reached', '?')}, recovered in {d.get('recover_s', '?')} s"
            )
        lines.append(f"unexpected: {len(self.unexpected)}")
        for u in self.unexpected:
            lines.append(f"  {u['t_utc']} {u['what']} ({len(u['log_before'])} log lines kept)")
        lines.append(f"samples: {len(self.samples)}")
        for note in self.notes:
            lines.append(f"note: {note}")
        return "\n".join(lines) + "\n"

    def write(self) -> Path:
        self.end_utc = datetime.now(UTC)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        stem = f"soak-{self.profile}-{self.start_utc.strftime('%Y%m%dT%H%M%SZ')}"
        path = self.out_dir / f"{stem}.json"
        path.write_text(json.dumps(self.document(), indent=1, default=str), encoding="utf-8")
        path.with_suffix(".txt").write_text(self.text(), encoding="utf-8")
        return path


# -- the sampler's figures --------------------------------------------------------------------


def proc_figures(pid: int) -> dict[str, Any]:
    """Resident memory, threads (names), file descriptors and sockets of a process, from outside.

    Linux: ``/proc/<pid>``. Windows: the working set and the handle count through `ctypes`
    (threads are counted, not named: the toolhelp snapshot gives ids only). A figure that cannot
    be read is None.
    """
    if LINUX:
        return _proc_linux(pid)
    if WINDOWS:
        return _proc_windows(pid)
    return {"rss_mb": None, "threads": None, "thread_names": None, "fds": None, "sockets": None}


def _proc_linux(pid: int) -> dict[str, Any]:
    base = Path(f"/proc/{pid}")
    out: dict[str, Any] = {}
    try:
        for line in (base / "status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                out["rss_mb"] = int(line.split()[1]) / 1024.0
            elif line.startswith("Threads:"):
                out["threads"] = int(line.split()[1])
        names: list[str] = []
        for task in (base / "task").iterdir():
            try:
                names.append((task / "comm").read_text(encoding="utf-8").strip())
            except OSError:
                continue
        out["thread_names"] = sorted(names)
        fds = sockets = 0
        for fd in (base / "fd").iterdir():
            try:
                target = str(fd.readlink())
            except OSError:
                continue
            fds += 1
            sockets += target.startswith("socket:")
        out["fds"] = fds
        out["sockets"] = sockets
    except OSError:
        pass
    for key in ("rss_mb", "threads", "thread_names", "fds", "sockets"):
        out.setdefault(key, None)
    return out


def _proc_windows(pid: int) -> dict[str, Any]:  # pragma: no cover - not run on this machine
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000 | 0x0400, False, pid)  # QUERY_LIMITED | QUERY_INFO
    out: dict[str, Any] = {
        "rss_mb": None,
        "threads": None,
        "thread_names": None,
        "fds": None,
        "sockets": None,
    }
    if not handle:
        return out
    try:

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            out["rss_mb"] = counters.WorkingSetSize / (1024.0 * 1024.0)
        count = wintypes.DWORD()
        if kernel32.GetProcessHandleCount(handle, ctypes.byref(count)):
            out["fds"] = int(count.value)
    finally:
        kernel32.CloseHandle(handle)
    return out


_TCP_STATES = {
    "01": "ESTABLISHED",
    "06": "TIME_WAIT",
    "07": "CLOSE",
    "08": "CLOSE_WAIT",
    "0A": "LISTEN",
}


def socket_table(pid: int, child_pids: list[int]) -> list[dict[str, Any]]:
    """The process's TCP sockets by peer (Linux): state, local and remote port, and who is at the
    other end: a listening socket of one of the child processes (a fake robot, by the child's
    order), the process's own listener, or a client (anything else). Used to say which sockets a
    later idle point lacks (criterion 5)."""
    if not LINUX:
        return []

    def inodes(of: int) -> set[str]:
        found = set()
        try:
            for fd in Path(f"/proc/{of}/fd").iterdir():
                try:
                    target = str(fd.readlink())
                except OSError:
                    continue
                if target.startswith("socket:["):
                    found.add(target[8:-1])
        except OSError:
            pass
        return found

    def table() -> list[tuple[str, int, int, str]]:
        rows = []
        try:
            lines = Path(f"/proc/{pid}/net/tcp").read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            return rows
        for line in lines:
            f = line.split()
            rows.append((f[9], int(f[1].split(":")[1], 16), int(f[2].split(":")[1], 16), f[3]))
        return rows

    all_rows = table()
    own = inodes(pid)
    listeners: dict[int, str] = {}
    for index, child in enumerate(sorted(child_pids)):
        mine = inodes(child)
        for inode, local, _remote, state in all_rows:
            if inode in mine and state == "0A":
                listeners[local] = f"fake#{index}"
    for inode, local, _remote, state in all_rows:
        if inode in own and state == "0A":
            listeners.setdefault(local, "server")
    # who owns the other end of a client's socket: the process that holds the matching row
    ends = {(local, remote): inode for inode, local, remote, _state in all_rows}
    owner_of: dict[str, str] = {}

    def owner(inode: str) -> str:
        if not owner_of:
            for entry in Path("/proc").iterdir():
                if not entry.name.isdigit():
                    continue
                try:
                    comm = (entry / "comm").read_text(encoding="utf-8").strip()
                    fds = list((entry / "fd").iterdir())
                except OSError:
                    continue
                for fd in fds:
                    try:
                        target = str(fd.readlink())
                    except OSError:
                        continue
                    if target.startswith("socket:["):
                        owner_of.setdefault(target[8:-1], f"{comm}[{entry.name}]")
        return owner_of.get(inode, "?")

    out = []
    for inode, local, remote, state in all_rows:
        if inode not in own:
            continue
        other = ends.get((remote, local))
        out.append(
            {
                "state": _TCP_STATES.get(state, state),
                "local_port": local,
                "peer_port": remote,
                "peer": listeners.get(remote, "listen" if state == "0A" else "client"),
                "local_is": listeners.get(local, "ephemeral"),
                "owner": owner(other) if other is not None and local in listeners else "",
            }
        )
    return sorted(out, key=lambda r: (r["peer"], r["local_port"]))


def dir_stats(root: Path) -> dict[str, dict[str, int]]:
    """Size and file count of every directory under `root` (recursively, root included as ``.``)."""
    stats: dict[str, dict[str, int]] = {}
    if not root.is_dir():
        return stats
    for folder in [root, *[p for p in root.rglob("*") if p.is_dir()]]:
        size = files = 0
        for child in folder.iterdir():
            try:
                if child.is_file():
                    size += child.stat().st_size
                    files += 1
            except OSError:
                continue
        stats[str(folder.relative_to(root)) or "."] = {"bytes": size, "files": files}
    return stats


def tree_bytes(root: Path) -> int:
    total = 0
    for child in root.rglob("*") if root.is_dir() else []:
        try:
            if child.is_file():
                total += child.stat().st_size
        except OSError:
            continue
    return total


# -- the server as a child process ------------------------------------------------------------

INJECT_SITE = Path(__file__).resolve().parent / "soak" / "inject_site"
NETGUARD_SITE = Path(__file__).resolve().parent / "netguard_site"


def write_config(path: Path, port: int, *, robots: tuple[str, ...] = ("cr3", "cr3b")) -> Path:
    """The run's configuration (M7 8.2): `cr3` reserves the Stop connection, `cr3b` does not, a
    gripper on both, fake robots at real time (`time_scale` 1.0, the default)."""
    lines = [
        "config_version: 1",
        "server:",
        "  host: 127.0.0.1",
        f"  port: {port}",
        "  idle_disable_s: 600",
        "limits:",
        "  joint_speed_cap_deg_s: 18.0",
        "  tool_speed_cap_mm_s: 250.0",
        "robots:",
    ]
    for index, robot_id in enumerate(robots):
        lines += [
            f"  - id: {robot_id}",
            f"    name: {robot_id}",
            "    driver: dobot_cr_v3",
            "    model: CR3",
            f"    reserve_stop_connection: {'true' if index == 0 else 'false'}",
            "    address:",
            "      host: 127.0.0.1",
        ]
        if index:  # the two robots need distinct controller ports even when simulated
            lines += [
                f"      dashboard_port: {30009 + 10 * index}",
                f"      motion_port: {30008 + 10 * index}",
                f"      feedback_port: {30010 + 10 * index}",
            ]
        lines += [
            "    joint_limits_deg: [[-170, 170], [-170, 170], [-150, 150], [-170, 170], [-170, 170], [-170, 170]]",
            "    payload:",
            "      mass_kg: 1.3",
            "      center_mm: [0.0, 0.0, 60.0]",
            "    end_effector:",
            "      driver: dh_ag145",
        ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def child_env(inject: str = "", inject_dir: Path | None = None) -> dict[str, str]:
    """The environment of the server child: the network guard (localhost only) and, when asked,
    the harness's own injector. The injector's folder comes first and chains to the guard's."""
    env = dict(os.environ)
    paths = [str(INJECT_SITE), str(NETGUARD_SITE)]
    env["PYTHONPATH"] = os.pathsep.join(
        [*paths, *[p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]]
    )
    env["CR3_NET_GUARD"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    if inject:
        env["SOAK_INJECT"] = inject
    if inject_dir is not None:
        env["SOAK_INJECT_DIR"] = str(inject_dir)
    return env


def default_ui_dir() -> Path | None:
    """A built UI: ``CR3_SOAK_UI_DIR`` (and no other when it is set), else ``frontend/dist`` of this checkout or of the shared
    one (the first with an ``index.html``). Only a run that drives the page needs it: see
    `ui_dir_for`."""
    if os.environ.get("CR3_SOAK_UI_DIR"):  # named explicitly: this folder or none
        named = Path(os.environ["CR3_SOAK_UI_DIR"])
        return named if (named / "index.html").is_file() else None
    candidates = [REPO_ROOT / "frontend" / "dist"]
    for parent in REPO_ROOT.parents:
        candidates.append(parent / "frontend" / "dist")
    for folder in candidates:
        if (folder / "index.html").is_file():
            return folder
    return None


def ui_dir_for(*, page: bool, scratch: Path) -> Path:
    """The user-interface folder a soak run starts its server with.

    A run that does not drive the page (``page`` false; every S3 cycle) gets a stub build in its
    own folder under ``scratch``, stamped with this checkout's schema: it depends on nothing git
    ignores. A run that drives the page needs a real build (`default_ui_dir`), and raises before
    anything is started, naming the folder and saying to build it, when there is none or it is
    for another schema."""
    if not page:
        return write_stub_build(scratch / "ui-stub")
    found = default_ui_dir()
    if found is None:
        named = os.environ.get("CR3_SOAK_UI_DIR") or str(REPO_ROOT / "frontend" / "dist")
        found = Path(named)  # the check below fails on it and says why
    return require_real_build(found)


FAILED_START_END_S = 4.0


def kill_pid(pid: int) -> None:
    """Kill one process by its pid (the fake robots of a server that was killed); never raises."""
    try:
        if WINDOWS:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False
            )
        else:
            os.kill(pid, 9)
    except OSError:
        pass


class ServerProcess:
    """``python -m backend.api --sim`` (the entry point ``scripts/start`` runs) as a child."""

    def __init__(
        self,
        work_dir: Path,
        *,
        port: int | None = None,
        inject: str = "",
        ui_dir: Path | None = None,
        robots: tuple[str, ...] = ("cr3", "cr3b"),
    ) -> None:
        self.work_dir = work_dir
        work_dir.mkdir(parents=True, exist_ok=True)
        self.port = port or free_port()
        self.data_dir = work_dir / "data"
        self.config_path = write_config(work_dir / "config.yaml", self.port, robots=robots)
        self.ui_dir = ui_dir
        self.inject = inject
        self.robots = robots
        self.err_path = work_dir / "server.err"
        self.proc: subprocess.Popen[bytes] | None = None
        self.token = ""
        self._err_file: Any = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def pid(self) -> int:
        assert self.proc is not None
        return self.proc.pid

    def argv(self) -> list[str]:
        argv = [
            PYTHON,
            "-m",
            "backend.api",
            "--sim",
            "--config",
            str(self.config_path),
            "--data-dir",
            str(self.data_dir),
            "--port",
            str(self.port),
        ]
        if self.ui_dir is not None:
            argv += ["--ui-dir", str(self.ui_dir)]
        return argv

    def start(self, listen_timeout_s: float = 15.0) -> float:
        """Start the child; return the seconds until it answers `GET /health`. A start that
        fails after the child exists (no listen in time, ended at start, no token, anything
        else) ends the child and its children and closes the log file before the error leaves."""
        self._err_file = self.err_path.open("ab")
        began = time.perf_counter()
        try:
            self.proc = subprocess.Popen(
                self.argv(),
                cwd=REPO_ROOT,
                env=child_env(self.inject, self.work_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self._err_file,
            )
        except BaseException:
            self._close_err()
            raise
        try:
            return self._wait_listening(began, listen_timeout_s)
        except BaseException:
            self.abort()
            raise

    def _close_err(self) -> None:
        if self._err_file is not None:
            self._err_file.close()
            self._err_file = None

    def abort(self) -> None:
        """Ask the child to end (the termination signal) and, after `FAILED_START_END_S`, kill it
        and whatever of its children is left, by pid; then close the log file."""
        try:
            leftovers = self.children()  # taken first: a killed parent leaves them to init
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(FAILED_START_END_S)
                except subprocess.TimeoutExpired:
                    kill_pid(self.proc.pid)  # on Windows the whole tree
                    self.proc.wait(5.0)
            for pid in leftovers + self.children():
                kill_pid(pid)
        finally:
            self._close_err()

    def _wait_listening(self, began: float, listen_timeout_s: float) -> float:
        assert self.proc is not None
        deadline = began + listen_timeout_s
        with httpx.Client(timeout=2.0) as client:
            while time.perf_counter() < deadline:
                if self.proc.poll() is not None:
                    raise RuntimeError(f"the server ended at start (exit {self.proc.returncode})")
                try:
                    if client.get(f"{self.base}/api/v1/health").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.05)
            else:
                raise RuntimeError(f"the server did not listen within {listen_timeout_s} s")
            listened_s = time.perf_counter() - began
            self.token = self._fetch_token(client)
        return listened_s

    def _fetch_token(self, client: httpx.Client) -> str:
        import re

        page = client.get(f"{self.base}/").text
        found = re.search(r'name="cr3-token" content="([^"]+)"', page)
        if not found:
            raise RuntimeError("the page carries no token (is the UI built and given?)")
        return found.group(1)

    def children(self) -> list[int]:
        """Pids of the server's child processes (the fake robots)."""
        if not LINUX or self.proc is None:
            return []
        out = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                stat = (entry / "stat").read_text(encoding="utf-8")
            except OSError:
                continue
            fields = stat.rsplit(")", 1)[1].split()
            if int(fields[1]) == self.proc.pid:
                out.append(int(entry.name))
        return out

    def stderr_text(self) -> str:
        try:
            return self.err_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def stop(self, wait_s: float = 8.0) -> int | None:
        """End the child the orderly way (the termination signal); kill it if it stays."""
        if self.proc is None:
            return None
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(wait_s)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5.0)
        if self._err_file is not None:
            self._err_file.close()
            self._err_file = None
        return self.proc.returncode


class Sim:
    """The fake robots' control line through ``POST /api/v1/sim/<id>/control`` (api.md 11)."""

    def __init__(self, server: ServerProcess) -> None:
        self._http = httpx.Client(
            base_url=f"{server.base}/api/v1",
            headers={"X-CR3-Token": server.token, "Host": f"127.0.0.1:{server.port}"},
            timeout=10.0,
            limits=NO_KEEPALIVE,
        )
        self._lock = threading.Lock()

    def call(self, robot: str, op: str, **args: Any) -> Any:
        with self._lock:
            reply = self._http.post(f"/sim/{robot}/control", json={"op": op, "args": args})
        body = reply.json()
        if reply.status_code != 200 or not body.get("ok"):
            raise RuntimeError(f"sim {robot} {op}: {reply.status_code} {body}")
        return body.get("result")

    def snapshot(self, robot: str) -> dict[str, Any]:
        result = self.call(robot, "snapshot")
        assert isinstance(result, dict)
        return result

    def close(self) -> None:
        self._http.close()


# -- the criteria of S1 -----------------------------------------------------------------------


def _fmt(value: float | None, unit: str = "", digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}{unit}"


def _window(samples: list[dict[str, Any]], key: str, lo_s: float, hi_s: float) -> list[tuple]:
    out = []
    for s in samples:
        value = s.get(key)
        if value is not None and lo_s <= s["t_s"] <= hi_s:
            out.append((s["t_s"], value))
    return out


def _idle(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [s for s in samples if s.get("idle")]


def _slope_per_hour(points: list[tuple]) -> float | None:
    result = slope([p[0] for p in points], [float(p[1]) for p in points])
    return None if result is None else result * 3600.0


def judge_s1(
    samples: list[dict[str, Any]],
    arrivals: dict[str, list[dict[str, Any]]],
    jogs: list[dict[str, Any]],
    disturbances: list[dict[str, Any]],
    selftests: list[dict[str, Any]],
    log: dict[str, Any],
    params: SoakParams,
    run: dict[str, Any],
) -> list[Criterion]:
    """The 25 criteria of M7 8.2, from what the run collected. Pure: the unit self-tests feed it
    synthetic data.

    `samples`: one dict per sample with ``t_s``, ``idle`` (True at an idle point), and the
    figures of `Sampler.take`. `arrivals[robot]`: ``{"t_s", "interval_ms", "disturbed"}`` per
    ServoJ interval. `jogs`: ``{"robot", "n", "duration_ms", "disturbed"}``. `disturbances`:
    ``{"robot", "name", "t_s", "end_t_s", "drops_link", "recovered", "recover_s", "state_reached"}``.
    `selftests`: ``{"verdict", "tick_late_fraction"}`` in order. `log`: ``{"bad_error_lines",
    "tracebacks"}``. `run`: ``{"reached_s", "harness_error", "unasked_stop_events"...}``.
    """
    warm = params.warmup_s
    end_s = max([s["t_s"] for s in samples], default=0.0)
    hour = params.hour_s
    out: list[Criterion] = []
    lim = S1_LIMITS

    # 1 and 2: server memory
    pts = _window(samples, "rss_mb", warm, end_s)
    s1 = _slope_per_hour(pts)
    out.append(
        ok(
            1,
            "server memory slope after warm-up",
            f"<= {lim['memory_slope_mb_h']} MB/h",
            _fmt(s1, " MB/h") + f" over {len(pts)} samples",
            None if s1 is None else s1 <= lim["memory_slope_mb_h"],
        )
    )
    last_win = [v for t, v in pts if t >= end_s - 1800.0 * (params.hour_s / 3600.0)]
    first_win = [
        v
        for t, v in pts
        if warm <= t < warm + 1800.0 * (params.hour_s / 3600.0)
        and t < end_s - 1800.0 * (params.hour_s / 3600.0)
    ]
    m_last, m_first = median(last_win), median(first_win)
    step = None if m_last is None or m_first is None else m_last - m_first
    out.append(
        ok(
            2,
            "server memory: median(last half-hour) - median(first half-hour after warm-up)",
            f"<= {lim['memory_step_mb']} MB",
            _fmt(step, " MB") + f" ({len(first_win)} and {len(last_win)} samples)",
            None if step is None else step <= lim["memory_step_mb"],
        )
    )

    # 3: thread names at idle points equal to the first cycle's
    idle = _idle(samples)
    names_first = idle[0].get("thread_names") if idle else None
    if names_first is None or len(idle) < 2:
        out.append(ok(3, "thread names at idle points", "equal to the first cycle's", "n/a", None))
    else:
        # The rule: threads are compared as a multiset (a leak of threads that all have the same
        # name is a growing count), except the pool threads of the asyncio default executor
        # (``asyncio_<n>``): the pool starts threads on demand up to a bound of
        # ``min(32, cpu_count + 4)`` and keeps them, so the first cycle cannot have seen them
        # all. Those are judged by their count: at most the bound.
        base = Counter(n for n in names_first if not POOL_NAME.match(n))
        diffs = []
        for s in idle[1:]:
            names = s.get("thread_names")
            if names is None:
                continue
            others = Counter(n for n in names if not POOL_NAME.match(n))
            pool = sum(1 for n in names if POOL_NAME.match(n))
            bound = int(run.get("pool_bound", pool_bound())) + ANYIO_BOUND
            if others != base or pool > bound:
                diffs.append(
                    (
                        s["t_s"],
                        dict(others - base),
                        dict(base - others),
                        f"pool {pool} of at most {bound}" if pool > bound else "",
                    )
                )
        out.append(
            ok(
                3,
                "thread names at idle points (multiset; asyncio pool threads up to the pool's bound)",
                "equal to the first cycle's",
                "all equal" if not diffs else f"{len(diffs)} idle points differ, first {diffs[0]}",
                not diffs,
            )
        )

    # 4: file descriptors (handles)
    fd_idle = [(s["t_s"], s["fds"]) for s in idle if s.get("fds") is not None]
    limit4 = lim["fd_growth_windows"] if WINDOWS else lim["fd_growth"]
    span = end_s / 2.0 if len(fd_idle) < 2 or end_s < 2 * hour else hour
    first_h = [v for t, v in fd_idle if t <= span] or [v for _, v in fd_idle[:1]]
    last_h = [v for t, v in fd_idle if t >= end_s - span] or [v for _, v in fd_idle[-1:]]
    growth = None if not first_h or not last_h else max(last_h) - max(first_h)
    out.append(
        ok(
            4,
            "open file descriptors at idle points: max(last hour) - max(first hour)",
            f"<= {limit4:g}",
            "n/a" if growth is None else f"{growth:+d} (windows of {span:.0f} s)",
            None if growth is None else growth <= limit4,
        )
    )

    # 5: sockets: the server's count and each fake's open connections per port
    sock_idle = [s for s in idle if s.get("sockets") is not None]
    problems: list[str] = []
    if len(sock_idle) < 2:
        out.append(ok(5, "sockets at idle points", "equal to the first cycle's", "n/a", None))
    else:
        first = sock_idle[0]

        # The rule: the sockets to each fake robot, and the listener, must equal the first
        # cycle's exactly (a socket left at a reconnect is a leak there); the sockets of clients
        # (the harness's keep-alive HTTP connections, which the server closes after its keep-alive
        # time, and the page's and clients' WebSockets) may not exceed the first cycle's count.
        # Measured: the first cycle had two more client sockets than every later idle point.
        # Without the table of sockets by peer, the server's whole count is compared.
        def groups(sample: dict[str, Any]) -> dict[str, int] | None:
            rows = sample.get("socket_table")
            if not rows:
                return None
            return dict(Counter(r["peer"] for r in rows))

        base_groups = groups(first)
        for s in sock_idle[1:]:
            now_groups = groups(s)
            if base_groups is None or now_groups is None:
                if s["sockets"] != first["sockets"]:
                    problems.append(
                        f"server {first['sockets']} -> {s['sockets']} at {s['t_s']:.0f} s"
                    )
                    break
                continue
            bad = {
                k: (base_groups.get(k, 0), now_groups.get(k, 0))
                for k in set(base_groups) | set(now_groups)
                if (k != "client" and base_groups.get(k, 0) != now_groups.get(k, 0))
                or (k == "client" and now_groups.get(k, 0) > base_groups.get(k, 0))
            }
            if bad:
                problems.append(f"sockets by peer (first, now) {bad} at {s['t_s']:.0f} s")
                break
        for robot in first.get("fake", {}):
            for s in sock_idle[1:]:
                a = first["fake"][robot].get("connections_open")
                b = s.get("fake", {}).get(robot, {}).get("connections_open")
                if a is not None and b is not None and a != b:
                    problems.append(f"{robot} connections {a} -> {b} at {s['t_s']:.0f} s")
                    break
        out.append(
            ok(
                5,
                "sockets at idle points by peer (fake robots, listener equal; clients not more), "
                "and each fake robot's open connections per port",
                "equal to the first cycle's",
                "all equal" if not problems else "; ".join(problems),
                not problems,
            )
        )

    # 6 and 7: the page
    page = [s for s in samples if s.get("heap_mb") is not None]
    if not params.page or len(page) < 3:
        out.append(ok(6, "page JavaScript heap", "slope and step", "no page measured", None))
        out.append(ok(7, "page DOM nodes", "<= 1.10 x the first cycle's", "no page measured", None))
    else:
        heap_pts = [(s["t_s"], s["heap_mb"]) for s in page if s["t_s"] >= warm]
        hs = _slope_per_hour(heap_pts)
        hstep = None if len(heap_pts) < 2 else heap_pts[-1][1] - heap_pts[0][1]
        good6 = (
            None
            if hs is None or hstep is None
            else (hs <= lim["heap_slope_mb_h"] and hstep <= lim["heap_step_mb"])
        )
        out.append(
            ok(
                6,
                "page heap after a forced collection: slope after warm-up; last - first",
                f"<= {lim['heap_slope_mb_h']} MB/h and <= {lim['heap_step_mb']} MB",
                f"{_fmt(hs, ' MB/h')}; {_fmt(hstep, ' MB')}",
                good6,
            )
        )

        # Ruling 176(a): the whole document, in three parts (see `judge_dom`).
        out.append(judge_dom(page, lim["dom_ratio"]))

    # 8: console errors, reloads nobody asked for
    if not params.page:
        out.append(ok(8, "page console errors; unasked reloads", "0; 0", "no page measured", None))
    else:
        errs = run.get("console_errors")
        unasked = run.get("unasked_reloads")
        out.append(
            ok(
                8,
                "page console errors; unasked reloads",
                "0; 0",
                f"{errs}; {unasked}",
                None if errs is None or unasked is None else (errs == 0 and unasked == 0),
            )
        )

    # 9, 10, 11: ServoJ arrival intervals per bin ("hour")
    bins: dict[int, list[float]] = {}
    all_iv: list[float] = []
    for robot_arrivals in arrivals.values():
        for a in robot_arrivals:
            if a.get("disturbed"):
                continue
            bins.setdefault(int(a["t_s"] // hour), []).append(a["interval_ms"])
            all_iv.append(a["interval_ms"])
    if not all_iv:
        for n, fig in ((9, "ServoJ interval median"), (10, "ServoJ late share; largest")):
            out.append(ok(n, fig, "see 8.2", "no ServoJ intervals measured", None))
        out.append(ok(11, "drift of the loop's timing", "see 8.2", "no ServoJ intervals", None))
    else:
        meds = {b: statistics.median(v) for b, v in bins.items()}
        worst = max(abs(m - lim["servoj_median_ms"]) for m in meds.values())
        out.append(
            ok(
                9,
                "ServoJ arrival interval: median per bin",
                f"{lim['servoj_median_ms']} ms within {lim['servoj_median_tol_ms']} ms",
                "; ".join(f"bin {b}: {m:.3f} ms" for b, m in sorted(meds.items())),
                worst <= lim["servoj_median_tol_ms"],
            )
        )
        share = sum(1 for v in all_iv if v > lim["servoj_late_ms"]) / len(all_iv)
        top = max(all_iv)
        out.append(
            ok(
                10,
                f"ServoJ intervals: share above {lim['servoj_late_ms']:g} ms; largest",
                f"<= {lim['servoj_late_share']}; <= {lim['servoj_max_ms']} ms",
                f"{share:.5f}; {top:.2f} ms over {len(all_iv)} intervals",
                share <= lim["servoj_late_share"] and top <= lim["servoj_max_ms"],
            )
        )
        first_bin, last_bin = min(bins), max(bins)
        if first_bin == last_bin:
            out.append(
                ok(
                    11,
                    "drift of the loop's timing",
                    "bin medians within 0.1 ms",
                    "one bin only",
                    None,
                )
            )
        else:
            med_drift = max(abs(m - meds[first_bin]) for m in meds.values())
            p_last = percentile(bins[last_bin], 0.999)
            p_first = percentile(bins[first_bin], 0.999)
            assert p_last is not None
            assert p_first is not None
            p_drift = p_last - p_first
            out.append(
                ok(
                    11,
                    "drift: median of each bin - median of bin 1; 99.9th percentile of the last - first",
                    f"within {lim['median_drift_ms']} ms; <= {lim['p999_drift_ms']} ms",
                    f"{med_drift:.3f} ms; {p_drift:+.3f} ms",
                    med_drift <= lim["median_drift_ms"] and p_drift <= lim["p999_drift_ms"],
                )
            )

    # 12: every jog of n sends
    usable = [j for j in jogs if not j.get("disturbed") and j.get("n", 0) >= 2]
    if not usable:
        out.append(ok(12, "jog duration against (n - 1) x 30 ms", "within 5 ms", "no jogs", None))
    else:
        errors = [j["duration_ms"] - (j["n"] - 1) * lim["servoj_period_ms"] for j in usable]
        worst_error = max(errors, key=abs)
        out.append(
            ok(
                12,
                "every jog's first-to-last ServoJ time - (n - 1) x 30 ms",
                f"within {lim['jog_duration_tol_ms']} ms",
                f"worst {worst_error:+.2f} ms over {len(usable)} jogs",
                abs(worst_error) <= lim["jog_duration_tol_ms"],
            )
        )

    # 13: timing self-tests
    if not selftests:
        out.append(
            ok(
                13,
                "timing self-tests",
                "PASS; late fraction last <= first + 0.001",
                "none run",
                None,
            )
        )
    else:
        verdicts = [t.get("verdict") for t in selftests]
        late_first = selftests[0].get("tick_late_fraction")
        late_last = selftests[-1].get("tick_late_fraction")
        good: bool | None = all(v == "pass" for v in verdicts)
        if "fail" not in verdicts and not good:
            good = None  # `incomplete`: its conditions were not met, so it cannot be judged
        if good and late_first is not None and late_last is not None and len(selftests) > 1:
            good = late_last <= late_first + lim["late_fraction_slack"]
        out.append(
            ok(
                13,
                "every timing self-test; tick_late_fraction of the last vs the first",
                "pass; last <= first + 0.001",
                f"{verdicts}; first {late_first}, last {late_last}",
                good,
            )
        )

    # 14: packet rate outside disturbances; regressions; dropped rows
    def disturbed_at(t: float, robot: str | None = None) -> bool:
        return any(
            d["t_s"] - 1.0 <= t <= d.get("end_t_s", d["t_s"]) + 5.0
            and (robot is None or d.get("robot") == robot)
            for d in disturbances
        )

    rates = []
    regress = dropped = 0
    for s in samples:
        for robot, h in (s.get("health") or {}).items():
            if h is None:
                continue
            if not disturbed_at(s["t_s"], robot):
                rates.append((s["t_s"], robot, h["packet_rate_hz"]))
            regress = max(regress, h["timestamp_regressions"])
            dropped = max(dropped, h["recorder_dropped_rows"])
    if not rates:
        out.append(
            ok(
                14,
                "feedback packet rate; regressions; dropped rows",
                "125 +-2; 0; 0",
                "no samples",
                None,
            )
        )
    else:
        worst_rate = max(rates, key=lambda r: abs(r[2] - lim["packet_rate_hz"]))
        out.append(
            ok(
                14,
                "feedback packet rate outside disturbances; timestamp_regressions; recorder_dropped_rows",
                "125 within 2 per second; 0; 0",
                f"worst {worst_rate[2]:.1f} Hz ({worst_rate[1]} at {worst_rate[0]:.0f} s); {regress}; {dropped}",
                abs(worst_rate[2] - lim["packet_rate_hz"]) <= lim["packet_rate_tol_hz"]
                and regress == 0
                and dropped == 0,
            )
        )

    # 15: backlog and resync increases only within 2 s of a disturbance that drops or silences a link
    bad15: list[str] = []
    for robot in {r for s in samples for r in (s.get("health") or {})}:
        prev = None
        for s in samples:
            h = (s.get("health") or {}).get(robot)
            if h is None:
                continue
            if prev is not None:
                for key in ("backlog_events", "resync_events"):
                    if h[key] > prev[1][key]:
                        lo, hi = prev[0], s["t_s"]
                        covered = any(
                            d.get("drops_link")
                            and d.get("robot") == robot
                            and lo - lim["backlog_window_s"]
                            <= d.get("end_t_s", d["t_s"]) + lim["backlog_window_s"]
                            and d["t_s"] - lim["backlog_window_s"] <= hi
                            for d in disturbances
                        )
                        if not covered:
                            bad15.append(f"{robot} {key} +{h[key] - prev[1][key]} at {hi:.0f} s")
            prev = (s["t_s"], h)
    out.append(
        ok(
            15,
            "backlog_events and resync_events increases",
            "only within 2 s of a disturbance that drops or silences a link",
            "none outside" if not bad15 else "; ".join(bad15[:4]),
            None if not any(s.get("health") for s in samples) else not bad15,
        )
    )

    # 16: every disturbance
    if not disturbances:
        out.append(
            ok(
                16,
                "every disturbance",
                "ends as specified; enabled_idle within 30 s",
                "none ran",
                None,
            )
        )
    else:
        bad = [d for d in disturbances if not d.get("recovered") or d.get("recover_s", 1e9) > 30.0]
        out.append(
            ok(
                16,
                "every disturbance: recovered to enabled_idle within 30 s (state reached recorded)",
                "enabled_idle within 30 s",
                f"{len(disturbances) - len(bad)} of {len(disturbances)} recovered"
                + (
                    ""
                    if not bad
                    else "; failed: " + ", ".join(f"{d['robot']}/{d['name']}" for d in bad[:5])
                ),
                not bad,
            )
        )

    # 17: latches, faults, error notices nobody asked for
    unasked = run.get("unasked_latches")
    out.append(
        ok(
            17,
            "Stop latches, faults and error notices no step asked for",
            "0",
            str(unasked),
            None if unasked is None else unasked == 0,
        )
    )

    # 18: the other robot during a disturbance of one
    gaps = run.get("other_robot_problems")
    out.append(
        ok(
            18,
            "the other robot during a disturbance: fault, latch, own event, ServoJ gap > 45 ms",
            "none",
            "none" if gaps == [] else str(gaps),
            None if gaps is None else gaps == [],
        )
    )

    # 19: fake counters
    unmodelled = run.get("unmodelled_commands")
    forbidden = run.get("gripper_forbidden_writes")
    masters = run.get("max_masters_at_idle")
    servo_drag = run.get("servoj_while_dragging")
    vals = (unmodelled, forbidden, masters, servo_drag)
    out.append(
        ok(
            19,
            "each fake robot: unmodelled_commands; gripper_forbidden_writes; Modbus masters at idle; ServoJ while dragging",
            "empty; 0; <= 1; 0",
            f"{unmodelled}; {forbidden}; {masters}; {servo_drag}",
            None
            if any(v is None for v in vals)
            else (
                not unmodelled
                and forbidden == 0
                and masters <= lim["masters_at_idle"]
                and servo_drag == 0
            ),
        )
    )

    # 20: the server's log
    out.append(
        ok(
            20,
            "server log: ERROR lines not on the expected list; tracebacks on the error output",
            "0; 0",
            f"{log.get('bad_error_lines')}; {log.get('tracebacks')}",
            None
            if log.get("bad_error_lines") is None
            else (log["bad_error_lines"] == 0 and log["tracebacks"] == 0),
        )
    )

    # 21, 22, 23: files
    sizes = [s["dirs"]["logs"]["bytes"] / 1e6 for s in samples if s.get("dirs", {}).get("logs")]
    out.append(
        ok(
            21,
            "data/logs: total size at every sample",
            f"<= {lim['log_total_mb']} MB",
            _fmt(max(sizes, default=None), " MB (max)"),
            None if not sizes else max(sizes) <= lim["log_total_mb"],
        )
    )
    rec_files = run.get("record_file_max_bytes")
    limit22 = lim["records_file_bytes"] + RECORD_SLACK_BYTES
    out.append(
        ok(
            22,
            "each motion-records file",
            f"<= 4 MiB + one record ({limit22} bytes)",
            "n/a" if rec_files is None else f"largest {rec_files} bytes",
            None if rec_files is None else rec_files <= limit22,
        )
    )
    most = run.get("backups_max_files")
    out.append(
        ok(
            23,
            "data/backups/<kind>/ files",
            f"<= {lim['backups_per_kind']:g} per kind",
            "n/a" if most is None else f"most {most}",
            None if most is None else most <= lim["backups_per_kind"],
        )
    )

    # 24: reported per hour, not judged
    last = samples[-1] if samples else {}
    folders = {
        k: v
        for k, v in (last.get("dirs") or {}).items()
        if k in ("recordings", "diagnostics", "selftest") or k.startswith("recordings")
    }
    out.append(
        Criterion(
            24,
            "data/recordings, data/diagnostics, data/selftest (reported, not judged)",
            "none",
            json.dumps(folders, sort_keys=True) if folders else "no such folders yet",
            "REPORTED",
        )
    )

    # 25: the run reaches its length; the harness raised nothing
    reached = run.get("reached_s", 0.0)
    wanted = params.minutes * 60.0
    herr = run.get("harness_error")
    out.append(
        ok(
            25,
            "the run reaches its length; the harness raised nothing",
            f">= {wanted:.0f} s; no exception",
            f"{reached:.0f} s; {herr or 'no exception'}",
            reached >= wanted - 1.0 and herr is None,
        )
    )
    return too_short(out, samples, arrivals, params)


@dataclass
class Collector:
    """What the session's threads add to while it runs (one lock)."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    arrivals: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    jogs: list[dict[str, Any]] = field(default_factory=list)
    disturbances: list[dict[str, Any]] = field(default_factory=list)
    selftests: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

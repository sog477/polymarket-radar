"""Stdlib HTTP workbench for the radar store.

Read-only by default. The mutating routes (``POST /api/scan``,
``POST /api/investigate`` and ``POST /api/monitor``) are disabled unless
``allow_scan=True``; when enabled they run one detector pass (and, for new
alerts, a case report), one wallet investigation, or start/stop the same
background loop as the CLI ``monitor`` command exactly as the CLI would
(public GETs only, nothing is ever traded or posted to Polymarket).

Run it with::

    python -m polymarket_radar serve --db data/radar.db

and open the printed URL in your own browser. Bind defaults to 127.0.0.1.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
from decimal import InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from . import investigate, monitor, render, webui
from .client import PolymarketClient, DataSourceError
from .detector import DisputedConfig, RadarConfig
from .store import Store
from .echo import app as echo

CASE_ID_RE = webui.CASE_ID_RE


class RadarHTTPServer(ThreadingHTTPServer):
    """Threaded server that refuses to share its port on Windows.

    ``HTTPServer`` sets ``SO_REUSEADDR``; on Windows that lets a second
    process bind a port that is already listening, and the OS then hands
    connections to whichever socket it likes. Disabling it makes a busy port
    fail fast with OSError instead of silently shadowing another app.
    """

    daemon_threads = True
    allow_reuse_address = os.name != "nt"


def _port_in_use(host: str, port: int) -> bool:
    """True when something is already accepting connections on host:port."""
    if port <= 0:
        return False
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    try:
        with socket.create_connection((probe_host, port), timeout=0.3):
            return True
    except OSError:
        return False


def pick_port(host: str, port: int, *, attempts: int = 20) -> int:
    """Return ``port`` if free, else the next free port in ``port+1..``.

    Returns 0 when nothing suitable is found (caller reports the failure).
    """
    for candidate in range(port, port + max(1, attempts) + 1):
        if not _port_in_use(host, candidate):
            return candidate
    return 0


def _pid_alive(pid: Any) -> bool:
    """Best-effort check whether a local process id still exists."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = wintypes.DWORD(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:  # STILL_ACTIVE
                    return False
            finally:
                kernel32.CloseHandle(handle)
            return True
        except Exception:  # noqa: BLE001 - a probe must never break a request
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


# Optional ``POST /api/scan`` options → (min, max, label shown in errors).
SCAN_INT_OPTIONS: dict[str, tuple[int, int, str]] = {
    "pages": (1, 50, "每请求页数"),
    "max_candidates": (1, 100, "最多候选钱包"),
    "max_markets": (1, 50, "最多争议市场"),
    "history_pages": (1, 100, "钱包历史页数"),
}
SCAN_INT_OPTIONS_KEYS: dict[str, list[int]] = {k: [low, high] for k, (low, high, _) in SCAN_INT_OPTIONS.items()}


def clean_scan_options(raw: Any) -> dict[str, Any]:
    """Validate optional scan settings coming from the local web page / API."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("扫描选项格式有误")
    opts: dict[str, Any] = {}
    for key, (low, high, label) in SCAN_INT_OPTIONS.items():
        value = raw.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            raise ValueError(f"{label}须为 {low}–{high} 的整数")
        if isinstance(value, str):
            try:
                value = int(value.strip())
            except ValueError:
                raise ValueError(f"{label}须为 {low}–{high} 的整数") from None
        if not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"{label}须为 {low}–{high} 的整数")
        opts[key] = value
    condition = raw.get("condition")
    if condition not in (None, ""):
        if not isinstance(condition, str) or len(condition.strip()) > 120:
            raise ValueError("市场 condition/slug 格式有误")
        condition = condition.strip()
        if condition:
            opts["condition"] = condition
    if raw.get("auto_report") is not None:
        value = raw["auto_report"]
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                value = True
            elif lowered in ("false", "0", "no", "off"):
                value = False
        if not isinstance(value, bool):
            raise ValueError("auto_report 须为 true/false")
        opts["auto_report"] = value
    return opts


class ScanRunner:
    """Runs one ``run_scan_once`` call at a time in a daemon thread."""

    def __init__(self, store: Store, *, client_factory: Callable[[], Any] | None = None,
                 kinds: tuple[str, ...] = ("disputed", "accumulation"),
                 auto_report: bool = True) -> None:
        self.store = store
        self.client_factory = client_factory
        self.kinds = kinds
        self.auto_report = auto_report
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.last_error = ""
        self.last_request: dict[str, Any] = {}
        self.report_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def trigger(self, kinds: list[str] | None = None, options: dict[str, Any] | None = None) -> bool:
        """Start a scan if idle. Returns False when one is already running.

        ``options`` may carry ``pages``, ``max_candidates``, ``max_markets``,
        ``history_pages``, ``condition`` and ``auto_report`` (new alerts get a
        case report automatically unless disabled).
        """
        wanted = tuple(kinds) if kinds else self.kinds
        bad = [k for k in wanted if k not in monitor.SCAN_KINDS]
        if bad:
            raise ValueError(f"未知扫描类型: {', '.join(bad)}")
        opts = clean_scan_options(options)
        opts.setdefault("auto_report", self.auto_report)
        with self._lock:
            if self.running:
                return False
            self.last_request = {"kinds": list(wanted), **opts}
            self._thread = threading.Thread(
                target=self._run, args=(wanted, opts), daemon=True, name="radar-scan",
            )
            self._thread.start()
            return True

    def _run(self, kinds: tuple[str, ...], options: dict[str, Any] | None = None) -> None:
        opts = dict(options or {})
        auto_report = bool(opts.pop("auto_report", self.auto_report))
        self.last_error = ""
        try:
            client = self.client_factory() if self.client_factory else None
            # One heavy public-data job at a time: an interactive
            # /api/investigate request answers 409 while a scan is running.
            with self.report_lock:
                monitor.run_scan_once(
                    self.store, kinds=kinds, client=client, auto_report=auto_report, **opts,
                )
        except Exception as exc:  # noqa: BLE001 - surfaced through /api/scans
            self.last_error = f"{type(exc).__name__}: {exc}"[:500]

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


# Optional ``POST /api/monitor`` settings on top of the scan options.
MONITOR_INT_OPTIONS: dict[str, tuple[int, int, str]] = {
    "interval": (1, 86400, "自动监控间隔（秒）"),
}
MONITOR_DEFAULT_INTERVAL = 120


def clean_monitor_options(raw: Any) -> dict[str, Any]:
    """Validate the option block of ``POST /api/monitor`` (scan options + interval)."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("监控选项格式有误")
    opts = clean_scan_options(raw)
    for key, (low, high, label) in MONITOR_INT_OPTIONS.items():
        value = raw.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            raise ValueError(f"{label}须为 {low}–{high} 的整数")
        if isinstance(value, str):
            try:
                value = int(value.strip())
            except ValueError:
                raise ValueError(f"{label}须为 {low}–{high} 的整数") from None
        if not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"{label}须为 {low}–{high} 的整数")
        opts[key] = value
    return opts


class MonitorRunner:
    """Runs ``monitor.watch_loop`` in a daemon thread that the web page can start/stop.

    The loop shares ``ScanRunner.report_lock`` with one-shot scans and
    ``POST /api/investigate``: the lock is held only while one pass is running,
    so interactive jobs can still run between passes. The monitor's heartbeat
    (``meta["monitor"]``) is written by ``watch_loop`` exactly like the CLI.
    """

    def __init__(self, store: Store, *, scanner: ScanRunner,
                 client_factory: Callable[[], Any] | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self.store = store
        self.scanner = scanner
        self.client_factory = client_factory
        self.logger = log
        self.auto_report = scanner.auto_report
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop: threading.Event | None = None
        self.last_error = ""
        self.last_request: dict[str, Any] = {}

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def stopping(self) -> bool:
        return self.running and self._stop is not None and self._stop.is_set()

    def _log(self, line: str) -> None:
        if self.logger is not None:
            self.logger(line)

    def _notify(self, alerts: list[dict[str, Any]]) -> None:
        if self.logger is None:
            return
        brief = ", ".join(str(a.get("kind") or "") for a in alerts[:6])
        self.logger(f"[monitor] 新告警 {len(alerts)} 条: {brief}")

    def start(self, kinds: list[str] | None = None,
              options: dict[str, Any] | None = None) -> tuple[bool, str]:
        """Start the loop if idle. Returns ``(started, reason)``.

        ``reason`` is empty on success, else one of ``running``,
        ``scan_running``, ``busy`` or ``foreign`` (another live process owns
        the heartbeat in this database).
        """
        wanted = tuple(kinds) if kinds else tuple(self.scanner.kinds)
        bad = [k for k in wanted if k not in monitor.SCAN_KINDS]
        if bad:
            raise ValueError(f"未知扫描类型: {', '.join(bad)}")
        opts = clean_monitor_options(options)
        opts.setdefault("auto_report", self.scanner.auto_report)
        opts.setdefault("interval", MONITOR_DEFAULT_INTERVAL)
        with self._lock:
            if self.running:
                return False, "running"
            if self.scanner.running:
                return False, "scan_running"
            meta = self.store.get_meta("monitor", {}) or {}
            pid = meta.get("pid")
            if meta.get("running") and pid not in (None, os.getpid()) and _pid_alive(pid):
                return False, "foreign"
            if not self.scanner.report_lock.acquire(blocking=False):
                return False, "busy"
            self.scanner.report_lock.release()
            self.last_error = ""
            self.last_request = {"kinds": list(wanted), **opts}
            self._stop = threading.Event()
            self._thread = threading.Thread(
                target=self._run, args=(wanted, dict(opts), self._stop),
                daemon=True, name="radar-monitor",
            )
            self._thread.start()
            return True, ""

    def _run(self, kinds: tuple[str, ...], options: dict[str, Any], stop_event: threading.Event) -> None:
        opts = dict(options)
        interval = int(opts.pop("interval", MONITOR_DEFAULT_INTERVAL))
        auto_report = bool(opts.pop("auto_report", self.scanner.auto_report))
        self.last_error = ""
        try:
            client = self.client_factory() if self.client_factory else None
            monitor.watch_loop(
                self.store, kinds=kinds, interval=interval, once=False, client=client,
                auto_report=auto_report, notify=self._notify, log=self._log,
                stop_event=stop_event, pass_lock=self.scanner.report_lock, **opts,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced through /api/monitor
            self.last_error = f"{type(exc).__name__}: {exc}"[:500]
            try:
                meta = self.store.get_meta("monitor", {}) or {}
                self.store.set_meta("monitor", {
                    **meta, "running": False, "error": self.last_error,
                    "stopped_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                })
            except Exception:  # noqa: BLE001 - the store may already be closed on shutdown
                pass

    def stop(self, timeout: float | None = None) -> bool:
        """Ask the loop to exit; returns False when it was not running."""
        thread, event = self._thread, self._stop
        if thread is None or not thread.is_alive():
            return False
        if event is not None:
            event.set()
        if timeout is not None:
            thread.join(timeout)
        return True

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


def _int_param(query: dict[str, list[str]], name: str) -> int | None:
    raw = (query.get(name) or [""])[0].strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _str_param(query: dict[str, list[str]], name: str, allowed: tuple[str, ...] | None = None) -> str | None:
    raw = (query.get(name) or [""])[0].strip()
    if not raw:
        return None
    if allowed is not None and raw not in allowed:
        return None
    return raw


class RadarHandler(BaseHTTPRequestHandler):
    server_version = "PolymarketRadarWorkbench/0.2"
    protocol_version = "HTTP/1.1"

    # -- set on the subclass created by make_server -------------------------
    store: Store
    allow_scan: bool = False
    scanner: ScanRunner | None = None
    monitor_runner: MonitorRunner | None = None

    # ------------------------------------------------------------------ utils
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - quieter default
        if getattr(self.server, "quiet", True):
            return
        super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, content_type: str, *, head_only: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _html(self, status: int, text: str, *, head_only: bool = False) -> None:
        self._send(status, text.encode("utf-8"), "text/html; charset=utf-8", head_only=head_only)

    def _json(self, status: int, payload: Any, *, head_only: bool = False) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", head_only=head_only)

    def _text(self, status: int, text: str, content_type: str = "text/plain; charset=utf-8",
              *, head_only: bool = False) -> None:
        self._send(status, text.encode("utf-8"), content_type, head_only=head_only)

    def _not_found(self, path: str) -> None:
        if path.startswith("/api/"):
            self._json(HTTPStatus.NOT_FOUND, {"error": "not_found", "path": path})
        else:
            self._html(HTTPStatus.NOT_FOUND, webui.message_page(
                "404", f"没有这个页面：{path}", hint="可用页面：/ · /alerts · /echo · /case/<case_id> · /api/health",
            ))

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        try:
            self._route_get(path, query)
        except Exception as exc:  # noqa: BLE001 - never leak a traceback page
            if path.startswith("/api/"):
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal", "message": f"{type(exc).__name__}: {exc}"})
            else:
                self._html(HTTPStatus.INTERNAL_SERVER_ERROR, webui.message_page(
                    "500", "渲染失败", hint=f"{type(exc).__name__}: {exc}",
                ))

    def do_HEAD(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        self._head_only = True
        try:
            self._route_get(path, query, head_only=True)
        except Exception as exc:  # noqa: BLE001 - mirror do_GET, never drop the connection
            if path.startswith("/api/"):
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, b"", "application/json; charset=utf-8",
                           head_only=True)
            else:
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, b"", "text/html; charset=utf-8", head_only=True)
        finally:
            self._head_only = False

    def _route_get(self, path: str, query: dict[str, list[str]], *, head_only: bool = False) -> None:
        store = self.store
        if path in ("/", "/index.html"):
            self._html(HTTPStatus.OK, webui.dashboard_page(
                store,
                kind=_str_param(query, "kind", monitor.ALERT_KINDS),
                min_score=_int_param(query, "min_score"),
                scan_running=self.scanner.running if self.scanner else False,
                can_scan=self.allow_scan,
                monitor_live=self._monitor_active(),
                monitor_in_process=self.monitor_runner.running if self.monitor_runner else False,
            ), head_only=head_only)
            return
        if path == "/echo":
            self._html(HTTPStatus.OK, echo.dashboard(self.allow_scan), head_only=head_only)
            return
        if path == "/alerts":
            kind = _str_param(query, "kind", monitor.ALERT_KINDS)
            min_score = _int_param(query, "min_score")
            self._html(HTTPStatus.OK, webui.dashboard_page(
                store, kind=kind, min_score=min_score,
                scan_running=self.scanner.running if self.scanner else False,
                can_scan=self.allow_scan,
                monitor_live=self._monitor_active(),
                monitor_in_process=self.monitor_runner.running if self.monitor_runner else False,
            ), head_only=head_only)
            return
        if path.startswith("/case/"):
            rest = path[len("/case/"):].strip("/")
            fmt = "html"
            if rest.endswith(".json"):
                rest, fmt = rest[:-5], "json"
            elif rest.endswith(".md"):
                rest, fmt = rest[:-3], "md"
            elif rest.endswith(".txt"):
                rest, fmt = rest[:-4], "txt"
            if not CASE_ID_RE.match(rest):
                self._not_found(path)
                return
            report = store.get_report(rest)
            if report is None:
                self._not_found(path)
                return
            if fmt == "json":
                self._json(HTTPStatus.OK, report, head_only=head_only)
            elif fmt == "md":
                self._text(HTTPStatus.OK, render.report_markdown(report), "text/markdown; charset=utf-8", head_only=head_only)
            elif fmt == "txt":
                self._text(HTTPStatus.OK, render.report_text(report), head_only=head_only)
            else:
                self._html(HTTPStatus.OK, webui.case_page(report), head_only=head_only)
            return
        if path == "/api/health":
            self._json(HTTPStatus.OK, self._health())
            return
        if path == "/api/alerts":
            kind = _str_param(query, "kind", monitor.ALERT_KINDS)
            min_score = _int_param(query, "min_score")
            limit = _int_param(query, "limit") or 100
            offset = _int_param(query, "offset") or 0
            case_id = _str_param(query, "case_id")
            rows = store.list_alerts(kind=kind, min_score=min_score, case_id=case_id, limit=limit, offset=offset)
            self._json(HTTPStatus.OK, {
                "count": len(rows),
                "total": store.count_alerts(kind=kind),
                "filters": {"kind": kind, "min_score": min_score, "case_id": case_id, "limit": limit, "offset": offset},
                "alerts": rows,
            })
            return
        if path == "/api/scans":
            self._json(HTTPStatus.OK, {
                "scan_running": self.scanner.running if self.scanner else False,
                "scan_error": self.scanner.last_error if self.scanner else "",
                "last_request": self.scanner.last_request if self.scanner else {},
                "monitor": store.get_meta("monitor", {}),
                "monitor_running": self.monitor_runner.running if self.monitor_runner else False,
                "scans": store.latest_scans(_int_param(query, "limit") or 20),
            })
            return
        if path == "/api/monitor":
            self._json(HTTPStatus.OK, self._monitor_status(), head_only=head_only)
            return
        if path == "/api/links":
            reports = (store.get_report(m["case_id"]) for m in store.list_reports())
            self._json(HTTPStatus.OK, investigate.correlate(reports), head_only=head_only)
            return
        if path == "/api/reports":
            self._json(HTTPStatus.OK, {"reports": store.list_reports()})
            return
        if path.startswith("/api/cases/"):
            case_id = path[len("/api/cases/"):].strip("/")
            if not CASE_ID_RE.match(case_id):
                self._not_found(path)
                return
            report = store.get_report(case_id)
            if report is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "case_not_found", "case_id": case_id,
                                                  "available": [m["case_id"] for m in store.list_reports()]})
                return
            self._json(HTTPStatus.OK, report)
            return
        if path == "/api/summary":
            self._json(HTTPStatus.OK, store.summary())
            return
        if path == "/favicon.ico":
            self._send(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
            return
        self._not_found(path)

    def _health(self) -> dict[str, Any]:
        store = self.store
        scans = store.latest_scans(1)
        meta = store.get_meta("monitor", {}) or {}
        return {
            "ok": True,
            "service": "polymarket-radar-workbench",
            "version": "0.2.0",
            "time": int(time.time()),
            "db_path": store.path,
            "alerts": store.count_alerts(),
            "kinds": store.alert_kinds(),
            "reports": [m["case_id"] for m in store.list_reports()],
            "last_scan": scans[0] if scans else None,
            "monitor_running": self._monitor_active(),
            "monitor_in_process": self.monitor_runner.running if self.monitor_runner else False,
            "monitor_api_enabled": self.monitor_runner is not None,
            "scan_api_enabled": self.allow_scan,
            "scan_running": self.scanner.running if self.scanner else False,
        }

    def _monitor_active(self) -> bool:
        """True when a monitor loop is believed to be alive (this process or a CLI one)."""
        if self.monitor_runner is not None and self.monitor_runner.running:
            return True
        meta = self.store.get_meta("monitor", {}) or {}
        if not meta.get("running"):
            return False
        pid = meta.get("pid")
        return isinstance(pid, int) and not isinstance(pid, bool) and pid != os.getpid() and _pid_alive(pid)

    def _monitor_status(self) -> dict[str, Any]:
        """Heartbeat from SQLite plus what this process is actually running."""
        meta = self.store.get_meta("monitor", {}) or {}
        runner = self.monitor_runner
        in_process = bool(runner and runner.running)
        foreign = (not in_process) and self._monitor_active()
        return {
            "monitor_running": bool(meta.get("running")),
            "in_process": in_process,
            "foreign": foreign,
            "active": in_process or foreign,
            "stopping": bool(runner and runner.stopping),
            "scan_running": self.scanner.running if self.scanner else False,
            "error": (runner.last_error if runner else ""),
            "last_request": runner.last_request if runner else {},
            "default_interval": MONITOR_DEFAULT_INTERVAL,
            "interval_range": list(MONITOR_INT_OPTIONS["interval"][:2]),
            "scan_ranges": SCAN_INT_OPTIONS_KEYS,
            "monitor": meta,
        }

    def _post_monitor(self, raw: bytes) -> None:
        runner = self.monitor_runner
        if not self.allow_scan or runner is None:
            self._json(HTTPStatus.FORBIDDEN, {
                "started": False, "error": "monitor_disabled",
                "hint": "服务以只读模式启动；加 --allow-scan 才会启用 POST /api/monitor",
            })
            return
        payload: dict[str, Any] = {}
        if raw.strip():
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "invalid_json"})
                return
        action = str(payload.get("action") or "start").strip().lower()
        if action == "status":
            self._json(HTTPStatus.OK, {"ok": True, **self._monitor_status()})
            return
        if action == "stop":
            was_running = runner.stop()
            self._json(HTTPStatus.OK, {
                "stopped": was_running, "running": runner.running,
                "stopping": runner.stopping, "monitor": self.store.get_meta("monitor", {}),
                "note": "正在停止自动监控（当前这一轮结束后线程退出）。" if runner.running
                        else ("自动监控已停止。" if was_running else "自动监控当前未在本进程运行。"),
            })
            return
        if action != "start":
            self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "未知 action（可选 start / stop / status）"})
            return
        kinds = payload.get("kinds") or []
        if not isinstance(kinds, list):
            self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "kinds_must_be_list"})
            return
        try:
            started, reason = runner.start([str(k) for k in kinds],
                                           {k: v for k, v in payload.items() if k not in ("action", "kinds")})
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": str(exc)})
            return
        if not started:
            messages = {
                "running": "自动监控已在运行",
                "scan_running": "已有一次性扫描在运行，请等它结束后再开始自动监控",
                "busy": "已有取证或扫描任务正在占用数据源，请稍后再开始自动监控",
                "foreign": "同一数据库里已有另一个监控进程在运行（命令行 monitor）；请先停掉它，或改用其终端 Ctrl+C 停止",
            }
            self._json(HTTPStatus.CONFLICT, {
                "started": False, "error": reason, "hint": messages.get(reason, reason),
                "monitor_running": bool((self.store.get_meta("monitor", {}) or {}).get("running")),
            })
            return
        effective = dict(runner.last_request)
        auto_report = bool(effective.get("auto_report", runner.auto_report))
        interval = effective.get("interval", MONITOR_DEFAULT_INTERVAL)
        self._json(HTTPStatus.ACCEPTED, {
            "started": True,
            "kinds": effective.get("kinds", []),
            "interval": interval,
            "auto_report": auto_report,
            "options": {k: v for k, v in effective.items() if k not in ("kinds", "auto_report", "interval")},
            "running": runner.running,
            "note": (f"自动监控已启动：每 {interval} 秒扫一轮（" + ("新告警会自动生成取证案卷" if auto_report else "本次不自动生成案卷")
                     + "）；在网页点“停止自动监控”或直接关闭本服务即可停止。"),
        })

    # ------------------------------------------------------------------ POST
    MAX_POST_BYTES = 4096

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        # Always drain (or refuse) the request body up front. Leaving unread
        # bytes in the socket makes the OS send a TCP RST when the connection
        # closes, which can abort the client's read of an otherwise valid reply.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > (16 * 1024 * 1024 if path == "/api/echo" else self.MAX_POST_BYTES):
            self.close_connection = True
            if path.startswith("/api/"):
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"started": False, "error": "body_too_large"})
            else:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body_too_large"})
            return
        raw = self.rfile.read(length) if length else b""
        if path == "/api/echo":
            origin = self.headers.get("Origin")
            if origin and origin != "http://" + self.headers.get("Host", ""):
                self._json(403, {"error": "只接受同源请求"})
                return
            if self.headers.get_content_type() != "application/json":
                self._json(415, {"error": "请使用 JSON"})
                return
            try:
                def reject_constant(value):
                    raise ValueError("非有限数值")
                body = json.loads(raw.decode("utf8"), parse_constant=reject_constant)
                result = echo.request(body, self.allow_scan)
            except PermissionError as exc:
                self._json(403, {"error": str(exc)})
            except (DataSourceError, OSError) as exc:
                self._json(502, {"error": str(exc)[:250]})
            except (ValueError, TypeError, KeyError, AttributeError, InvalidOperation, OverflowError, RecursionError) as exc:
                self._json(400, {"error": "数据格式有误 " + str(exc)[:160]})
            else:
                self._json(200, result)
            return
        if path == "/api/investigate":
            scanner = self.scanner
            if not self.allow_scan or scanner is None:
                self._json(HTTPStatus.FORBIDDEN, {"error": "取证未开启"})
                return
            if self.headers.get_content_type() != "application/json":
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "请使用 JSON"})
                return
            if not scanner.report_lock.acquire(blocking=False):
                self._json(HTTPStatus.CONFLICT, {"error": "已有扫描或取证任务运行中，请等它结束后再试"})
                return
            try:
                data = json.loads(raw.decode("utf8"))
                if not isinstance(data, dict):
                    raise ValueError("请输入钱包地址")
                client = scanner.client_factory() if scanner.client_factory else PolymarketClient()
                trigger = None
                if data.get("alert_id"):
                    saved = self.store.get_alert(str(data["alert_id"]))
                    if not saved:
                        raise ValueError("找不到告警")
                    trigger = investigate.saved_alert(saved)
                chain = True
                if data.get("chain") is False or data.get("no_chain") is True:
                    chain = False
                pages = 12
                if data.get("pages") not in (None, ""):
                    raw_pages = data["pages"]
                    if isinstance(raw_pages, bool) or not isinstance(raw_pages, (int, str)):
                        raise ValueError("历史页数须为 1–50 的整数")
                    try:
                        pages = int(str(raw_pages).strip())
                    except ValueError:
                        raise ValueError("历史页数须为 1–50 的整数") from None
                    if not 1 <= pages <= 50:
                        raise ValueError("历史页数须为 1–50 的整数")
                report = investigate.investigate(
                    client, trigger.wallet if trigger else str(data.get("wallet", "")),
                    condition=trigger.condition_id if trigger else str(data.get("condition") or ""),
                    trigger=trigger, states=investigate.observed_states(self.store),
                    chain=chain, pages=pages)
                self.store.save_report(report, source="investigate")
                self._json(HTTPStatus.OK, {"case_id": report.case_id})
            except (ValueError, KeyError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)[:200]})
            except (OSError, DataSourceError) as exc:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)[:200]})
            except Exception:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "取证未完成，请检查数据源"})
            finally:
                scanner.report_lock.release()
            return
        if path == "/api/monitor":
            self._post_monitor(raw)
            return
        if path == "/api/scan":
            if not self.allow_scan or self.scanner is None:
                self._json(HTTPStatus.FORBIDDEN, {
                    "started": False, "error": "scan_disabled",
                    "hint": "服务以只读模式启动；加 --allow-scan 才会启用 POST /api/scan",
                })
                return
            kinds: list[str] = []
            options: dict[str, Any] = {}
            if raw.strip():
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "invalid_json"})
                    return
                if not isinstance(payload, dict):
                    self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "invalid_json"})
                    return
                if payload.get("kinds"):
                    if not isinstance(payload["kinds"], list):
                        self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "kinds_must_be_list"})
                        return
                    kinds = [str(k) for k in payload["kinds"]]
                try:
                    options = clean_scan_options({k: v for k, v in payload.items() if k != "kinds"})
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": str(exc)})
                    return
            if self.monitor_runner is not None and self.monitor_runner.running:
                self._json(HTTPStatus.CONFLICT, {
                    "started": False, "error": "monitor_running", "running": False,
                    "note": "自动监控正在运行；如需手动扫一轮，请先点“停止自动监控”。",
                })
                return
            try:
                started = self.scanner.trigger(kinds, options)
            except ValueError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": str(exc)})
                return
            effective = dict(self.scanner.last_request) if started else {
                "kinds": kinds or list(self.scanner.kinds), **options,
            }
            auto_report = effective.get("auto_report", self.scanner.auto_report)
            self._json(HTTPStatus.ACCEPTED if started else HTTPStatus.CONFLICT, {
                "started": started,
                "kinds": effective.get("kinds", kinds or list(self.scanner.kinds)),
                "auto_report": auto_report,
                "options": {k: v for k, v in effective.items() if k not in ("kinds", "auto_report")},
                "running": self.scanner.running,
                "note": ("扫描在后台线程运行（新告警会自动生成取证案卷），进度见 GET /api/scans" if auto_report
                         else "扫描在后台线程运行（本次不自动生成案卷），进度见 GET /api/scans")
                        if started else "已有扫描在运行",
            })
            return
        if path.startswith("/api/"):
            self._json(HTTPStatus.NOT_FOUND, {"error": "not_found", "path": path})
            return
        self._html(HTTPStatus.METHOD_NOT_ALLOWED, webui.message_page(
            "405", "该地址只接受 GET。", hint=f"{path}",
        ))


def make_server(
    store: Store,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    allow_scan: bool = False,
    client_factory: Callable[[], Any] | None = None,
    quiet: bool = True,
) -> ThreadingHTTPServer:
    """Create (not start) a threaded HTTP server bound to ``host:port``.

    Pass ``port=0`` in tests to get an ephemeral port from ``server.server_address``.
    """
    scanner = ScanRunner(store, client_factory=client_factory) if allow_scan else None
    monitor_runner = (MonitorRunner(store, scanner=scanner, client_factory=client_factory)
                      if scanner is not None else None)
    handler = type(
        "BoundRadarHandler",
        (RadarHandler,),
        {
            "store": store,
            "allow_scan": allow_scan,
            "scanner": scanner,
            "monitor_runner": monitor_runner,
        },
    )
    server = RadarHTTPServer((host, port), handler)
    server.quiet = quiet
    server.monitor_runner = monitor_runner
    return server


def stop_background(server: Any, *, timeout: float = 3.0) -> None:
    """Stop the monitor loop (if any) and wait briefly for a running scan."""
    runner = getattr(server, "monitor_runner", None)
    if runner is not None:
        runner.stop(timeout=timeout)
    handler = getattr(server, "RequestHandlerClass", None)
    scanner = getattr(handler, "scanner", None)
    if scanner is not None and scanner.running:
        scanner.join(timeout=min(timeout, 1.0))


def serve(
    store: Store,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    allow_scan: bool = False,
    quiet: bool = False,
) -> int:
    """Blocking server loop; prints the URL for the user to open themselves."""
    wanted = port
    if port > 0 and _port_in_use(host, port):
        alternative = pick_port(host, port + 1)
        if not alternative:
            print(f"端口 {port} 已被其他程序占用，且 {port + 1}–{port + 20} 也不可用；"
                  f"请用 --port 指定空闲端口。", file=sys.stderr)
            return 1
        print(f"端口 {port} 已被其他程序占用，自动改用 {alternative}。", file=sys.stderr, flush=True)
        port = alternative
    try:
        server = make_server(store, host, port, allow_scan=allow_scan, quiet=quiet)
    except OSError as exc:
        print(f"无法监听 {host}:{port}：{exc}。请用 --port 换一个端口。", file=sys.stderr)
        return 1
    actual_host, actual_port = server.server_address[0], server.server_address[1]
    shown_host = "127.0.0.1" if actual_host in ("0.0.0.0", "") else actual_host
    print(f"Polymarket Radar 工作台已启动: http://{shown_host}:{actual_port}/", flush=True)
    if port != wanted:
        print(f"（默认端口 {wanted} 被占用，已自动换到 {actual_port}；也可用 --port 指定。）")
    print("请在您自己的浏览器打开上面的地址（服务只读、仅监听本机时不对公网开放）。Ctrl+C 停止。")
    if not allow_scan:
        print(f"EchoMarket 页面: http://{shown_host}:{actual_port}/echo （只读浏览已归档案例；在线调查需加 --allow-scan）")
    if allow_scan:
        print("已启用 POST /api/scan、POST /api/investigate 与 POST /api/monitor（网页上可触发一次扫描、"
              "启动/停止自动监控；只读公开数据，不下单）。")
        print(f"EchoMarket 页面: http://{shown_host}:{actual_port}/echo （粘贴 Polymarket 链接、中文主题搜索、发现 24h 异动、AI 判读）")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n正在停止服务…")
    finally:
        stop_background(server)
        server.shutdown()
        server.server_close()
    return 0


__all__ = ["MonitorRunner", "RadarHandler", "ScanRunner", "clean_monitor_options", "make_server",
           "stop_background", "serve"]

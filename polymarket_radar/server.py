"""Stdlib HTTP workbench for the radar store.

Read-only by default. The only mutating route is ``POST /api/scan`` and it is
disabled unless ``allow_scan=True``; when enabled it runs one detector pass in
a background thread exactly as the CLI ``monitor --once`` would (public GETs
only, nothing is ever traded or posted to Polymarket).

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
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from . import investigate, monitor, render, webui
from .client import PolymarketClient, DataSourceError
from .detector import DisputedConfig, RadarConfig
from .store import Store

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


class ScanRunner:
    """Runs one ``run_scan_once`` call at a time in a daemon thread."""

    def __init__(self, store: Store, *, client_factory: Callable[[], Any] | None = None,
                 kinds: tuple[str, ...] = ("disputed", "accumulation")) -> None:
        self.store = store
        self.client_factory = client_factory
        self.kinds = kinds
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.last_error = ""
        self.report_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def trigger(self, kinds: list[str] | None = None) -> bool:
        """Start a scan if idle. Returns False when one is already running."""
        wanted = tuple(kinds) if kinds else self.kinds
        bad = [k for k in wanted if k not in monitor.SCAN_KINDS]
        if bad:
            raise ValueError(f"未知扫描类型: {', '.join(bad)}")
        with self._lock:
            if self.running:
                return False
            self._thread = threading.Thread(
                target=self._run, args=(wanted,), daemon=True, name="radar-scan",
            )
            self._thread.start()
            return True

    def _run(self, kinds: tuple[str, ...]) -> None:
        try:
            client = self.client_factory() if self.client_factory else None
            monitor.run_scan_once(self.store, kinds=kinds, client=client)
        except Exception as exc:  # noqa: BLE001 - surfaced through /api/scans
            self.last_error = f"{type(exc).__name__}: {exc}"[:500]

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
                "404", f"没有这个页面：{path}", hint="可用页面：/ · /alerts · /case/<case_id> · /api/health",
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
            ), head_only=head_only)
            return
        if path == "/alerts":
            kind = _str_param(query, "kind", monitor.ALERT_KINDS)
            min_score = _int_param(query, "min_score")
            self._html(HTTPStatus.OK, webui.dashboard_page(
                store, kind=kind, min_score=min_score,
                scan_running=self.scanner.running if self.scanner else False,
                can_scan=self.allow_scan,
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
                "monitor": store.get_meta("monitor", {}),
                "scans": store.latest_scans(_int_param(query, "limit") or 20),
            })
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
            "monitor_running": bool((store.get_meta("monitor", {}) or {}).get("running")),
            "scan_api_enabled": self.allow_scan,
            "scan_running": self.scanner.running if self.scanner else False,
        }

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
        if length < 0 or length > self.MAX_POST_BYTES:
            self.close_connection = True
            if path.startswith("/api/"):
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"started": False, "error": "body_too_large"})
            else:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body_too_large"})
            return
        raw = self.rfile.read(length) if length else b""
        if path == "/api/investigate":
            scanner = self.scanner
            if not self.allow_scan or scanner is None:
                self._json(HTTPStatus.FORBIDDEN, {"error": "取证未开启"})
                return
            if self.headers.get_content_type() != "application/json":
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "请使用 JSON"})
                return
            if not scanner.report_lock.acquire(blocking=False):
                self._json(HTTPStatus.CONFLICT, {"error": "已有取证任务运行中"})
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
                report = investigate.investigate(
                    client, trigger.wallet if trigger else str(data.get("wallet", "")),
                    condition=trigger.condition_id if trigger else str(data.get("condition") or ""),
                    trigger=trigger, states=investigate.observed_states(self.store))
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
        if path == "/api/scan":
            if not self.allow_scan or self.scanner is None:
                self._json(HTTPStatus.FORBIDDEN, {
                    "started": False, "error": "scan_disabled",
                    "hint": "服务以只读模式启动；加 --allow-scan 才会启用 POST /api/scan",
                })
                return
            kinds: list[str] = []
            if raw.strip():
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "invalid_json"})
                    return
                if isinstance(payload, dict) and payload.get("kinds"):
                    if not isinstance(payload["kinds"], list):
                        self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": "kinds_must_be_list"})
                        return
                    kinds = [str(k) for k in payload["kinds"]]
            try:
                started = self.scanner.trigger(kinds)
            except ValueError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"started": False, "error": str(exc)})
                return
            self._json(HTTPStatus.ACCEPTED if started else HTTPStatus.CONFLICT, {
                "started": started,
                "kinds": kinds or list(self.scanner.kinds),
                "running": self.scanner.running,
                "note": "扫描在后台线程运行，进度见 GET /api/scans" if started else "已有扫描在运行",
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
    handler = type(
        "BoundRadarHandler",
        (RadarHandler,),
        {
            "store": store,
            "allow_scan": allow_scan,
            "scanner": ScanRunner(store, client_factory=client_factory) if allow_scan else None,
        },
    )
    server = RadarHTTPServer((host, port), handler)
    server.quiet = quiet
    return server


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
    if allow_scan:
        print("已启用 POST /api/scan（后台线程实时扫一次公开接口，不下单）。")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n正在停止服务…")
    finally:
        server.shutdown()
        server.server_close()
    return 0


__all__ = ["RadarHandler", "ScanRunner", "make_server", "serve"]

from __future__ import annotations

import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .collector import collect, load_config
from .exporter import build_dataset, export_all, poster_csv
from .store import Store


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_handler(root: Path, collect_lock: threading.Lock) -> type[SimpleHTTPRequestHandler]:
    public_dir = root / "public"
    config_path = root / "sources.json"

    class Handler(SimpleHTTPRequestHandler):
        server_version = "PosterRadar/1.0"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(public_dir), **kwargs)

        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep the terminal readable; collection progress is printed explicitly.
            if str(args and args[0]).startswith(("4", "5")):
                super().log_message(fmt, *args)

        def end_headers(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/") or parsed.path.endswith((".json", ".js", "index.html")) or parsed.path == "/":
                self.send_header("Cache-Control", "no-store, max-age=0")
            else:
                self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            super().end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/status":
                self._send_json(self._status_payload())
                return
            if parsed.path == "/api/export.csv":
                with Store(root / "data" / "posters.sqlite3") as store:
                    dataset = build_dataset(store)
                payload = poster_csv(dataset)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="poster-radar.csv"')
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if parsed.path == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()
                return
            super().do_GET()

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/api/collect":
                self._send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            if not collect_lock.acquire(blocking=False):
                self._send_json(
                    {"ok": False, "error": "已有采集任务正在运行，请稍后再试"},
                    HTTPStatus.CONFLICT,
                )
                return
            try:
                config = load_config(config_path)

                def progress(message: str) -> None:
                    print(message, flush=True)

                result = collect(root, config, progress=progress)
                dataset = export_all(root)
                self._send_json(
                    {
                        "ok": result["status"] in ("success", "partial"),
                        "result": result,
                        "summary": dataset["summary"],
                        "generated_at": dataset["generated_at"],
                    }
                )
            except Exception as exc:
                self._send_json(
                    {"ok": False, "error": str(exc)[:300]},
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                )
            finally:
                collect_lock.release()

        def _status_payload(self) -> dict[str, Any]:
            data_path = public_dir / "data.json"
            if not data_path.exists():
                return {"ok": True, "generated_at": None, "summary": {"total": 0}}
            try:
                payload = json.loads(data_path.read_text(encoding="utf-8"))
                return {
                    "ok": True,
                    "generated_at": payload.get("generated_at"),
                    "summary": payload.get("summary", {}),
                    "latest_run": (payload.get("runs") or [None])[0],
                }
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def serve(
    root: str | Path,
    *,
    port: int = 8765,
    open_browser: bool = True,
    strict_port: bool = False,
) -> tuple[ReusableThreadingHTTPServer, str]:
    root = Path(root)
    public_dir = root / "public"
    if not (public_dir / "index.html").exists():
        raise RuntimeError("尚未生成工作台，请先运行 python3 app.py build")
    collect_lock = threading.Lock()
    handler = make_handler(root, collect_lock)
    candidates = [port] if strict_port else list(range(port, port + 20))
    last_error: OSError | None = None
    server: ReusableThreadingHTTPServer | None = None
    selected_port = port
    for candidate in candidates:
        try:
            server = ReusableThreadingHTTPServer(("127.0.0.1", candidate), handler)
            selected_port = candidate
            break
        except OSError as exc:
            last_error = exc
    if server is None:
        raise RuntimeError(f"无法启动本地服务：{last_error}")
    url = f"http://127.0.0.1:{selected_port}/"
    print(f"Poster Radar 工作台已启动：{url}", flush=True)
    if open_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()
    return server, url

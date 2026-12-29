"""
HTTP server for the campaign dashboard (standard library only).

Routes (all GET, all read-only):

  /                     the dashboard page
  /static/<file>        its stylesheet and script
  /api/state            `CampaignReader.snapshot()` as JSON
  /api/summary?run=ID   a run's summary.txt as text/plain
  /api/trial?run=ID&trial=TID
                        a trial's row and console.log tail as JSON
  /api/prompts?run=ID&trial=TID
                        the trial's recorded system and user prompts
  /api/files?run=ID&trial=TID&path=DIR
                        one directory level of the trial's workspace, each
                        entry marked against its initial snapshot
  /api/file?run=ID&trial=TID&path=FILE
                        one workspace file's text (capped)
  /api/feedback?run=ID&trial=TID
                        the agent's post-task feedback, once the trial ends
  /api/events?run=ID&trial=TID&since=OFFSET
                        the trial's tool calls, agent messages and recovery
                        turns after byte OFFSET of its events.jsonl

The workspace routes are only called while the page's sandbox tab is open.

Binds to 127.0.0.1 by default; on a remote host, reach it through an SSH
port forward rather than binding a public interface.

`serve` runs in the foreground (`toolbench dashboard`); `background` serves
from a daemon thread for the duration of a `with` block (`run --dashboard`).
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from toolbench.dashboard.state import CampaignReader

STATIC_DIR = Path(__file__).parent / "static"
_CONTENT_TYPES = {".html": "text/html; charset=utf-8",
                  ".css": "text/css; charset=utf-8",
                  ".js": "text/javascript; charset=utf-8"}


def _int(value: str | None) -> int:
    try:
        return max(0, int(value or 0))
    except ValueError:
        return 0


def assets() -> dict:
    """What a host page needs to show the dashboard in one of its own views:
    the folder of the page's files, the two to load, and the name the script
    gives itself (`window.ToolbenchDashboard`, whose `mount` draws it). The
    host serves the files and answers the script's requests with `answer`."""
    return {"dir": str(STATIC_DIR), "files": ["dashboard.css", "dashboard.js"],
            "global": "ToolbenchDashboard"}


def answer(reader: CampaignReader, route: str, query: dict[str, str],
           poll_s: float = 3.0) -> dict | str | None:
    """The reply to one of the page's requests: JSON as a dict, a run's
    summary as text, None for what is not there. `route` is the path after
    `/api/`; this server and a host page's both answer through here."""
    if route == "state":
        return {**reader.snapshot(), "poll_s": poll_s}
    if route == "summary":
        return reader.run_summary(query.get("run", ""))
    run, trial = query.get("run", ""), query.get("trial", "")
    routes = {
        "trial": lambda: reader.trial_detail(run, trial),
        "prompts": lambda: reader.trial_prompts(run, trial),
        "files": lambda: reader.list_files(run, trial, query.get("path", "")),
        "file": lambda: reader.read_file(run, trial, query.get("path", "")),
        "feedback": lambda: reader.trial_feedback(run, trial),
        "events": lambda: reader.trial_events(run, trial, _int(query.get("since"))),
    }
    return routes[route]() if route in routes else None


def make_handler(reader: CampaignReader, poll_s: float) -> type[BaseHTTPRequestHandler]:
    """Build a request handler bound to one campaign reader."""

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "toolbench-dashboard"

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path in ("/", "/index.html"):
                    self._send_static("index.html")
                elif url.path.startswith("/static/"):
                    self._send_static(url.path.removeprefix("/static/"))
                elif url.path.startswith("/api/"):
                    result = answer(reader, url.path.removeprefix("/api/"), query, poll_s)
                    if result is None:
                        self.send_error(HTTPStatus.NOT_FOUND)
                    elif isinstance(result, str):
                        self._send(result.encode(), "text/plain; charset=utf-8")
                    else:
                        self._send_json(result)
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the browser navigated away mid-response

        def _send_static(self, name: str) -> None:
            path = (STATIC_DIR / name).resolve()
            if not path.is_relative_to(STATIC_DIR.resolve()) or not path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self._send(path.read_bytes(),
                       _CONTENT_TYPES.get(path.suffix, "application/octet-stream"))

        def _send_json(self, obj: object) -> None:
            self._send(json.dumps(obj, default=str).encode(), "application/json")

        def _send(self, body: bytes, content_type: str) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:
            pass  # polling would flood the terminal

    return DashboardHandler


def serve(root: str | Path, *, host: str = "127.0.0.1", port: int = 8765,
          poll_s: float = 3.0) -> None:
    """Serve the dashboard for the campaign at `root` until interrupted."""
    reader = CampaignReader(root)
    httpd = ThreadingHTTPServer((host, port), make_handler(reader, poll_s))
    print(f"toolbench dashboard: {reader.root}")
    print(f"  http://{host}:{httpd.server_address[1]}/   (Ctrl-C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


@contextlib.contextmanager
def background(root: str | Path, *, host: str = "127.0.0.1", port: int = 8765,
               poll_s: float = 3.0) -> Iterator[str]:
    """Serve the dashboard from a daemon thread while the block runs; yields
    its URL. If `port` is taken, a free port is used instead, so a busy port
    never stops the caller (a benchmark run) from starting."""
    handler = make_handler(CampaignReader(root), poll_s)
    try:
        httpd = ThreadingHTTPServer((host, port), handler)
    except OSError:
        httpd = ThreadingHTTPServer((host, 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, name="toolbench-dashboard",
                              daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{httpd.server_address[1]}/"
    finally:
        httpd.shutdown()
        httpd.server_close()

"""song-timeline: All-In-One song timelines for Music Mode, over HTTP.

GET  /healthz                  liveness
GET  /status                   queue and store counts
GET  /timeline?path=<library>  200 timeline, 202 queued (first in line), 404
                               not in the library, 400 bad path
GET  /events?path=<library>[&rich=1]
                               200 event streams (eventstreams.py), else as
                               /timeline; rich=1 asks for the rich tier and
                               answers 202 until rich events exist
POST /queue {"paths": [...], "rich": false}
                               batch songs for the nightly window
POST /claim                    (server role) 200 {"path", "timeline", "rich"}
                               for a worker (the stored timeline when only
                               events are missing, else null), or 204
POST /result {"path", "timeline", "events" | "error"}
                               (server role) a worker's finished song

SONG_TIMELINE_ROLE picks the shape:
- all (default): one pod; a worker thread analyses one song at a time on
  the GPU.
- server: no GPU. Owns the store and queue (the only writer) and starts a
  GPU worker Job from WORKER_JOB_TEMPLATE whenever there is work and none
  runs, so the GPU is held only while songs are analysed.
- worker: the Job. Claims songs from SERVER_URL, analyses each in a fresh
  child process, posts the result and exits after WORKER_IDLE_SECONDS with
  nothing to do (kept warm for the next-song lookahead of a listening
  session).
"""

from __future__ import annotations

import hmac
import json
import logging
import multiprocessing
import os
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import jobs

# demucs and allin1 draw progress bars that filled the pod log in minutes.
os.environ.setdefault("TQDM_DISABLE", "1")

LOGGER = logging.getLogger("song_timeline")
LIBRARY = Path(os.environ.get("LIBRARY_ROOT", "/media/music"))
STORE = Path(os.environ.get("STORE", "/data/timelines"))
WORK = Path(os.environ.get("WORK", "/tmp/work"))
BATCH_WINDOW = jobs.parse_window(os.environ.get("BATCH_HOURS", "2-10"))
PORT = int(os.environ.get("PORT", "8890"))
ROLE = os.environ.get("SONG_TIMELINE_ROLE", "all")
SERVER_URL = os.environ.get("SERVER_URL", "http://song-timeline:8890")
WORKER_JOB_TEMPLATE = Path(
    os.environ.get("WORKER_JOB_TEMPLATE", "/config/worker-job.json")
)
WORKER_IDLE_SECONDS = int(os.environ.get("WORKER_IDLE_SECONDS", "600"))
# Paths in one POST /queue.
MAX_BATCH = 20000
MAX_BODY = 4 * 1024 * 1024
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def make_handler(
    store: jobs.Store,
    wake: threading.Event,
    worker: threading.Thread | None,
    token: str | None = None,
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            LOGGER.debug(format, *args)

        def _send(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            if url.path == "/healthz":
                # A worker that died (no GPU, a failed import) must restart
                # the pod rather than leave a server that never analyses.
                # The server role has no worker thread; its Jobs fail alone.
                if worker is None or worker.is_alive():
                    self._send(HTTPStatus.OK, {"ok": True})
                else:
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False})
            elif url.path == "/status":
                self._send(HTTPStatus.OK, asdict(store.status()))
            elif url.path == "/timeline":
                self._serve(parse_qs(url.query).get("path", [""])[0], store.timeline)
            elif url.path == "/events":
                query = parse_qs(url.query)
                self._serve(
                    query.get("path", [""])[0],
                    store.events,
                    rich=query.get("rich", ["0"])[0] in ("1", "true"),
                )
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": "unknown endpoint"})

        def _serve(self, raw: str, read: Any, rich: bool = False) -> None:
            """A stored file (timeline or events) for a library path, or 202
            with the song queued first in line (rich: until its events are
            rich)."""
            path = jobs.library_path(LIBRARY, raw)
            if path is None:
                self._send(
                    HTTPStatus.BAD_REQUEST, {"error": "path outside the library"}
                )
                return
            if not path.is_file():
                self._send(HTTPStatus.NOT_FOUND, {"error": "not in the library"})
                return
            relative = jobs.relative_key(LIBRARY, path)
            found = read(relative)
            if found is not None and (not rich or store.done(relative)):
                self._send(HTTPStatus.OK, found)
                return
            store.ask_now(relative, rich=rich)
            wake.set()
            self._send(HTTPStatus.ACCEPTED, {"status": "queued"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/claim", "/result") and not authorized(
                token, self.headers.get("Authorization")
            ):
                # The LAN reaches this port too; only this server's worker Job
                # may claim songs or write timelines.
                self._send(HTTPStatus.FORBIDDEN, {"error": "worker token required"})
                return
            if worker is None and path == "/claim":
                relative = store.claim(
                    jobs.in_window(datetime.now().hour, BATCH_WINDOW), time.time()
                )
                if relative is None:
                    self.send_response(HTTPStatus.NO_CONTENT)
                    self.end_headers()
                else:
                    # A song with a timeline only needs its events: the
                    # worker skips All-In-One and keys events to this one.
                    self._send(
                        HTTPStatus.OK,
                        {
                            "path": relative,
                            "timeline": store.timeline(relative),
                            "rich": store.rich(relative),
                        },
                    )
                return
            if worker is None and path == "/result":
                self._result()
                return
            if path != "/queue":
                self._send(HTTPStatus.NOT_FOUND, {"error": "unknown endpoint"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._send(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"}
                )
                return
            try:
                body = json.loads(self.rfile.read(length))
                paths = body["paths"]
                rich = body.get("rich") is True
            except (ValueError, KeyError, TypeError, AttributeError):
                self._send(
                    HTTPStatus.BAD_REQUEST, {"error": 'expected {"paths": [...]}'}
                )
                return
            if not isinstance(paths, list) or len(paths) > MAX_BATCH:
                self._send(
                    HTTPStatus.BAD_REQUEST, {"error": "paths must be a short list"}
                )
                return
            accepted = []
            for raw in paths:
                path = jobs.library_path(LIBRARY, raw) if isinstance(raw, str) else None
                if path is not None and path.is_file():
                    accepted.append(jobs.relative_key(LIBRARY, path))
            self._send(HTTPStatus.OK, {"queued": store.ask_batch(accepted, rich=rich)})
            wake.set()

        def _result(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._send(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"}
                )
                return
            try:
                body = json.loads(self.rfile.read(length))
                relative = body["path"]
            except (ValueError, KeyError, TypeError):
                self._send(HTTPStatus.BAD_REQUEST, {"error": 'expected {"path": ...}'})
                return
            if relative != store.current:
                # A late result for a claim that already expired.
                self._send(HTTPStatus.CONFLICT, {"error": "not the claimed song"})
                return
            timeline = body.get("timeline")
            events = body.get("events")
            if isinstance(timeline, dict) or isinstance(events, dict):
                store.save(
                    relative,
                    timeline if isinstance(timeline, dict) else None,
                    events if isinstance(events, dict) else None,
                )
                LOGGER.info(
                    "Analysed %s (%s) in %s s",
                    relative,
                    "timeline and events" if isinstance(timeline, dict) else "events",
                    body.get("seconds", "?"),
                )
            else:
                LOGGER.error("Analysis failed for %s: %s", relative, body.get("error"))
                store.fail(relative)
            self._send(HTTPStatus.OK, {"ok": True})
            wake.set()

    return Handler


def _device() -> str:
    """Import the analyzer (allin1, NATTEN: a missing GPU fails here) and
    name the device it will use."""
    import analyzer  # noqa: F401
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def _analyze(
    relative: str,
    device: str,
    known: dict[str, Any] | None = None,
    rich: bool = False,
) -> dict[str, Any]:
    import analyzer

    return analyzer.analyze(LIBRARY / relative, relative, WORK, device, known, rich)


def _in_child(function: Any, *args: Any) -> Any:
    """Run function in a fresh process: PyTorch's caching allocator keeps
    every model's GPU memory in a long-lived process, and after about 130
    songs the T600 (3.6 GiB) had none left for demucs. A child per song
    hands all of it back when it exits."""
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=1, mp_context=context) as pool:
        return pool.submit(function, *args).result()


def work_loop(store: jobs.Store, wake: threading.Event) -> None:
    # An analyzer that cannot load ends this thread, so /healthz fails.
    device = _in_child(_device)
    LOGGER.info("Analyser ready on %s", device)
    while True:
        relative = store.next(jobs.in_window(datetime.now().hour, BATCH_WINDOW))
        if relative is None:
            wake.wait(timeout=300)
            wake.clear()
            continue
        started = time.monotonic()
        try:
            result = _in_child(
                _analyze,
                relative,
                device,
                store.timeline(relative),
                store.rich(relative),
            )
            store.save(relative, result["timeline"], result["events"])
            LOGGER.info("Analysed %s in %.0f s", relative, time.monotonic() - started)
        except Exception:  # noqa: BLE001 - one bad file must not stop the queue
            LOGGER.exception("Analysis failed for %s", relative)
            store.fail(relative)


def _kubernetes(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    """Call the API server with the pod's service account (Jobs in its own
    namespace only; see the Role in the workload manifest)."""
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    request = urllib.request.Request(
        f"https://{host}:{port}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer "
            + (SERVICE_ACCOUNT / "token").read_text().strip(),
            "Content-Type": "application/json",
        },
    )
    context = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
    with urllib.request.urlopen(request, timeout=30, context=context) as response:
        return json.loads(response.read() or b"null")


def authorized(token: str | None, header: str | None) -> bool:
    """Whether a /claim or /result call carries this server's worker token.
    Without a token (the all role) nothing is authorised."""
    if not token or not header:
        return False
    return hmac.compare_digest(header.encode(), f"Bearer {token}".encode())


def worker_job_blocks(items: list[dict[str, Any]]) -> bool:
    """Whether to hold off starting a worker Job. A Job counts until it
    succeeds, including while its pod waits for a free GPU, so the server
    never stacks workers. A failed Job also counts until its TTL removes it
    (ttlSecondsAfterFinished in the template), so a worker that cannot
    start (no GPU, a broken image) is retried every ten minutes, not every
    thirty seconds."""
    return any(not (item.get("status") or {}).get("succeeded") for item in items)


def worker_job(template: dict[str, Any], image: str, token: str) -> dict[str, Any]:
    """The worker Job: the server's own image, so every publish moves both
    (a release rewrites exactly one pinned digest in the manifest), and this
    server process's token, which /claim and /result require."""
    job = json.loads(json.dumps(template))
    container = job["spec"]["template"]["spec"]["containers"][0]
    container["image"] = image
    container.setdefault("env", []).append(
        {"name": "SONG_TIMELINE_TOKEN", "value": token}
    )
    return job


def launch_loop(store: jobs.Store, wake: threading.Event, token: str) -> None:
    namespace = (SERVICE_ACCOUNT / "namespace").read_text().strip()
    jobs_path = f"/apis/batch/v1/namespaces/{namespace}/jobs"
    pod_path = f"/api/v1/namespaces/{namespace}/pods/{os.environ['POD_NAME']}"
    image = None
    while True:
        try:
            if image is None:
                pod = _kubernetes("GET", pod_path)
                image = pod["spec"]["containers"][0]["image"]
            if store.pending(jobs.in_window(datetime.now().hour, BATCH_WINDOW)):
                listed = _kubernetes(
                    "GET", jobs_path + "?labelSelector=app%3Dsong-timeline-worker"
                )
                if not worker_job_blocks(listed.get("items") or []):
                    template = json.loads(WORKER_JOB_TEMPLATE.read_text())
                    created = _kubernetes(
                        "POST", jobs_path, worker_job(template, image, token)
                    )
                    LOGGER.info("Started worker Job %s", created["metadata"]["name"])
        except (OSError, ValueError, KeyError, urllib.error.URLError):
            LOGGER.exception("Could not start a worker Job")
        wake.wait(timeout=30)
        wake.clear()


def _post(path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    request = urllib.request.Request(
        SERVER_URL + path,
        method="POST",
        data=json.dumps(body or {}).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ.get("SONG_TIMELINE_TOKEN", ""),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = response.read()
            return response.status, json.loads(payload) if payload else None
    except urllib.error.HTTPError as error:
        return error.code, None


def worker_main() -> None:
    """The GPU Job: claim, analyse in a child, report; exit when idle."""
    device = _in_child(_device)
    LOGGER.info("Worker ready on %s", device)
    idle_since = time.monotonic()
    while time.monotonic() - idle_since < WORKER_IDLE_SECONDS:
        try:
            status, claimed = _post("/claim")
        except (OSError, urllib.error.URLError):
            LOGGER.exception("Server unreachable")
            time.sleep(15)
            continue
        if status == HTTPStatus.FORBIDDEN:
            # The server restarted with a new token; it starts its own worker.
            LOGGER.info("Token refused by a restarted server; worker exiting")
            return
        if status != HTTPStatus.OK or not claimed:
            time.sleep(15)
            continue
        relative = claimed["path"]
        started = time.monotonic()
        try:
            analysed = _in_child(
                _analyze,
                relative,
                device,
                claimed.get("timeline"),
                bool(claimed.get("rich")),
            )
            result: dict[str, Any] = {
                "path": relative,
                "timeline": analysed["timeline"],
                "events": analysed["events"],
                "seconds": round(time.monotonic() - started),
            }
        except Exception as error:  # noqa: BLE001 - report it, keep working
            LOGGER.exception("Analysis failed for %s", relative)
            result = {"path": relative, "error": f"{type(error).__name__}: {error}"}
        _post("/result", result)
        idle_since = time.monotonic()
    LOGGER.info("Idle for %s s; worker exiting", WORKER_IDLE_SECONDS)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    LOGGER.info("song-timeline %s, batch window %s", ROLE, BATCH_WINDOW)
    if ROLE == "worker":
        worker_main()
        return
    store = jobs.Store(STORE)
    wake = threading.Event()
    worker: threading.Thread | None = None
    token: str | None = None
    if ROLE == "server":
        # Per process: a restart invalidates the old worker, which then exits.
        token = secrets.token_urlsafe(32)
        threading.Thread(
            target=launch_loop, args=(store, wake, token), daemon=True
        ).start()
    else:
        worker = threading.Thread(target=work_loop, args=(store, wake), daemon=True)
        worker.start()
    ThreadingHTTPServer(
        ("0.0.0.0", PORT), make_handler(store, wake, worker, token)
    ).serve_forever()


if __name__ == "__main__":
    main()

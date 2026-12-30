"""GPU Pool Python client. See docs/runbooks/gpu-sdk.md."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import snapshot

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gitops/gpu-hub/app"))
import gpu_pool_cli as pool  # noqa: E402  # pyright: ignore[reportMissingImports]

Error = pool.Failure
LAB_NODES = ("homelab-04", "homelab-05")
DEFAULT_IMAGE = "docker.io/library/python:3.13-slim"
LIMIT = 1024**2
OPTIONS = {
    "gpu_name",
    "gpu_gib",
    "min_compute",
    "min_driver",
    "memory_gib",
    "cpus",
    "max_hours",
    "machine",
    "priority",
    "prefer_idle",
    "fastest",
    "after",
    "inputs",
}


def _name(value: str) -> str:
    if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", value):
        raise ValueError("use 1-64 letters, digits, dashes or underscores")
    return value


def _json(value: Any) -> bytes:
    data = json.dumps(value, allow_nan=False, sort_keys=True).encode()
    if len(data) > LIMIT:
        raise ValueError("SDK JSON exceeds 1 MiB")
    return data


class Job:
    def __init__(self, client: Client, job_id: str):
        if not re.fullmatch("[a-z]{8}", job_id):
            raise ValueError("invalid GPU job ID")
        self.client = client
        self.id = job_id
        self.path = "jobs/" + job_id

    def status(self) -> dict[str, Any]:
        return self.client.api.call("GET", self.path)

    def cancel(self) -> None:
        self.client.api.call("DELETE", self.path)

    def logs(self, offset: int = 0) -> dict[str, Any]:
        return self.client.api.call("GET", self.path + "/log", query={"offset": offset})

    def attempts(self) -> list[dict[str, Any]]:
        return self.client.api.call("GET", self.path + "/attempts")

    def wait(self, timeout: float | None = None) -> Job:
        started = time.monotonic()
        while True:
            info = self.status()
            if info["state"] == "done" and info.get("delivery") == "verified":
                return self
            if info["state"] in ("done", "failed", "canceled"):
                raise Error(
                    f"{self.id} {info['state']}: {info.get('reason') or 'results unverified'}"
                )
            if timeout is not None:
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    raise TimeoutError(f"{self.id} still pending")
                time.sleep(min(remaining, 2))
            else:
                time.sleep(2)

    def read(self, filename: str) -> Any:
        return self.client.read_json(self.path + "/" + snapshot.checked(filename))

    def result(self, timeout: float | None = None) -> Any:
        return self.wait(timeout).read("result.json")

    def download(self, destination: Path) -> int:
        self.wait(0)
        destination.mkdir(parents=True, exist_ok=False)
        return pool.download_tree(self.client.api, self.path, destination, self.path)


class Client:
    def __init__(self, api: pool.Api | None = None):
        self.api = api or pool.saved_api()
        self._root: str | None = None

    @property
    def root(self) -> str:
        if self._root is None:
            prefix = self.api.call("GET", "status")["me"]["prefix"]
            self._root = f"{prefix}/sdk" if prefix else "sdk"
        return self._root

    def job(self, job_id: str) -> Job:
        return Job(self, job_id)

    def plan(self, **resources: Any) -> dict[str, Any]:
        trusted = {
            node["name"]
            for node in self.api.call("GET", "status")["machines"]
            if node["name"] in LAB_NODES and node["kind"] == "cluster"
        }
        target = resources.get("machine")
        if target is not None and target not in trusted:
            raise ValueError("choose an enrolled homelab-04 or homelab-05 cluster GPU")
        report = self.api.call("POST", "plan", resources)
        report["machines"] = [
            node
            for node in report["machines"]
            if node["name"] in trusted and (not target or node["name"] == target)
        ]
        return report

    def submit(self, image: str, command: list[str], **options: Any) -> Job:
        if set(options) - OPTIONS:
            raise ValueError(
                f"unsupported job options {sorted(set(options) - OPTIONS)}"
            )
        candidates = self.plan(**options)["machines"]
        if not options.get("machine"):
            eligible = [node for node in candidates if node["eligible"]]
            if not eligible:
                raise Error(
                    "no immediately eligible lab GPU; specify a lab machine to queue"
                )
            options["machine"] = min(
                eligible,
                key=lambda node: (
                    node["interrupts"],
                    -(node.get("gflops") or 0) if options.get("fastest") else 0,
                    node["gpu_gib"],
                    node["name"],
                ),
            )["name"]
        body = {"image": image, "command": command, **options}
        return self.job(self.api.call("POST", "jobs", body)["id"])

    def files(self, path: str) -> list[dict[str, Any]]:
        return self.api.call("GET", "files", query={"path": path})

    def read_json(self, path: str) -> Any:
        items = self.files(path)
        if len(items) != 1 or items[0]["path"] != path or items[0]["size"] > LIMIT:
            raise Error(f"missing or oversized JSON artifact {path}")
        with self.api.open("GET", "files/content", query={"path": path}) as response:
            data = response.read(LIMIT + 1)
        if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != items[0]["sha256"]:
            raise Error(f"checksum mismatch for {path}")
        return json.loads(data)

    def _record(self, path: str, record: dict[str, Any]) -> None:
        data = _json(record)
        self.api.call(
            "PUT",
            "files/content",
            query={
                "path": path,
                "total": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            },
            data=data,
            attempts=3,
        )

    def project(
        self,
        root: Path,
        entry: str,
        *,
        files: Iterable[str] = (),
        revision: str | None = "HEAD",
        argv: Iterable[str] = (),
        image: str = DEFAULT_IMAGE,
        requirements: Iterable[str] = (),
        experiment: str = "default",
        **options: Any,
    ) -> Job:
        """Submit a reviewed subset of a local Git revision or working directory."""
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder)
            commit = snapshot.copy_project(
                Path(root), bundle / "project", [entry, *files], revision
            )
            return self._launch(
                bundle,
                entry,
                commit,
                image,
                requirements,
                experiment,
                options,
                argv=list(argv),
            )

    def _launch(
        self,
        bundle: Path,
        entry: str,
        commit: str | None,
        image: str,
        requirements: Iterable[str],
        experiment: str,
        options: dict[str, Any],
        *,
        argv: list[str] | None = None,
        function: str | None = None,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
    ) -> Job:
        _name(experiment)
        source = bundle / "project"
        hashes = {
            str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in source.rglob("*")
            if p.is_file()
        }
        settings = {
            "revision": commit,
            "entry": entry,
            "requirements": snapshot.pins(requirements),
            "source_sha256": hashlib.sha256(_json(hashes)).hexdigest(),
            "function": function,
        }
        request = _json(
            {**settings, "argv": argv or [], "args": args, "kwargs": kwargs or {}}
        )
        (bundle / "request.json").write_bytes(request)
        (bundle / "launch.py").write_text(snapshot.BOOTSTRAP)
        remote = f"{self.root}/inputs/{secrets.token_hex(12)}"
        pool.upload_tree(self.api, bundle, remote)
        options = {**options, "inputs": [remote, *options.get("inputs", [])]}
        job = self.submit(
            image, ["python", "-u", f"/work/{remote}/launch.py"], **options
        )
        try:
            self._record(
                f"{self.root}/runs/{experiment}/{job.id}.json",
                {
                    **settings,
                    "job": job.id,
                    "image": image,
                    "options": options,
                    "request_sha256": hashlib.sha256(request).hexdigest(),
                    "submitted": time.time(),
                },
            )
        except (Error, OSError, ValueError) as error:
            raise Error(
                f"job {job.id} already submitted, tracking failed: {error}"
            ) from error
        return job

    def runs(self, experiment: str = "default") -> list[dict[str, Any]]:
        return [
            self.read_json(item["path"])
            for item in self.files(f"{self.root}/runs/{_name(experiment)}")
            if item["path"].endswith(".json")
        ]

    def compare(self, experiment: str = "default") -> list[dict[str, Any]]:
        """Join run metadata to user-written metrics for verified jobs."""
        result = []
        for run in self.runs(experiment):
            job = self.job(run["job"])
            try:
                info = job.status()
            except pool.HubError as error:
                if error.status != 404:
                    raise
                info = {"state": "expired"}
            record = {**run, "state": info["state"], "machine": info.get("machine")}
            if (
                info.get("delivery") == "verified"
                and info["state"] == "done"
                and self.files(job.path + "/metrics.json")
            ):
                record["metrics"] = job.read("metrics.json")
            result.append(record)
        return sorted(result, key=lambda run: run["submitted"])

    def register_model(self, name: str, job_id: str, filename: str) -> dict[str, Any]:
        """Record a verified output by content digest without duplicating model weights."""
        job = self.job(job_id).wait(0)
        path = job.path + "/" + snapshot.checked(filename)
        items = self.files(path)
        if len(items) != 1 or items[0]["path"] != path:
            raise Error("select one model file")
        item = items[0]
        version = item["sha256"]
        record = {
            "job": job_id,
            "path": path,
            "size": item["size"],
            "version": version,
            "name": _name(name),
        }
        self._record(f"{self.root}/models/{name}/{version}-{job.id}.json", record)
        return record

    def models(self, name: str) -> list[dict[str, Any]]:
        return [
            self.read_json(item["path"])
            for item in self.files(f"{self.root}/models/{_name(name)}")
            if item["path"].endswith(".json")
        ]

    def fetch_model(self, name: str, version: str, destination: Path) -> None:
        for model in self.models(name):
            if model["version"] != version:
                continue
            path = model["path"]
            if not path.startswith(self.job(model["job"]).path + "/"):
                raise Error("invalid model path")
            items = self.files(path)
            if (
                len(items) != 1
                or items[0]["path"] != path
                or items[0]["sha256"] != version
            ):
                continue
            if destination.is_symlink():
                raise FileExistsError("refusing a model cache symlink")
            if destination.exists():
                if (
                    destination.is_file()
                    and destination.stat().st_size == items[0]["size"]
                ):
                    with destination.open("rb") as cached:
                        if hashlib.file_digest(cached, "sha256").hexdigest() == version:
                            return
                raise FileExistsError("model cache conflicts with requested version")
            with (
                self.api.open("GET", "files/content", query={"path": path}) as response,
                destination.open("xb") as target,
            ):
                try:
                    digest = hashlib.sha256()
                    while chunk := response.read(1024**2):
                        digest.update(chunk)
                        target.write(chunk)
                    if digest.hexdigest() != version:
                        raise Error("model checksum mismatch")
                except BaseException:
                    destination.unlink(missing_ok=True)
                    raise
            return
        raise Error("model version missing or source changed")


class Remote:
    def __init__(
        self,
        function: Callable[..., Any],
        client: Client | None,
        image: str,
        requirements: Iterable[str],
        experiment: str,
        options: dict[str, Any],
    ):
        self.function = function
        self.client = client
        self.image = image
        self.requirements = snapshot.pins(requirements)
        self.experiment = experiment
        self.options = options

    def submit(self, *args: Any, **kwargs: Any) -> Job:
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder)
            (bundle / "project").mkdir()
            (bundle / "project/main.py").write_text(snapshot.source(self.function))
            return (self.client or Client())._launch(
                bundle,
                "main.py",
                None,
                self.image,
                self.requirements,
                self.experiment,
                self.options,
                function=self.function.__name__,
                args=args,
                kwargs=kwargs,
            )

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.submit(*args, **kwargs).result()


def remote(
    function: Callable[..., Any] | None = None,
    *,
    client: Client | None = None,
    image: str = DEFAULT_IMAGE,
    requirements: Iterable[str] = (),
    experiment: str = "default",
    **options: Any,
) -> Any:
    """Decorate a synchronous source function whose arguments and return value are JSON."""

    def decorate(fn: Callable[..., Any]) -> Remote:
        return Remote(fn, client, image, requirements, experiment, options)

    return decorate(function) if function is not None else decorate

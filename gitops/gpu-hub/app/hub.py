"""GPU hub: one job queue over the lab's GPU nodes and friends' PCs.

People submit container Jobs with a personal key. scheduler.py picks who runs
where. A Job runs either as a Kubernetes Job (cluster.py) or on a friend's PC,
whose helper (gpu_pool_cli.py) polls this server and needs no open port.

  hub.py serve
  hub.py invite NAME [--admin]     print a join link (first admin, lost keys)

State is one SQLite file and a directory per person under $DATA. Standard
library only. See docs/runbooks/gpu-hub.md.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, urlsplit

import capacity
import monitor
import performance
import projects
import scheduler
import stats
import timed_jobs
from gpu_artifacts import MANIFEST_LIMIT, Artifacts, Refused, bad, clean_path

DATA = Path(os.environ.get("DATA", "/data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "https://gpu.rupan.dev")
APP = Path(__file__).resolve().parent
PORT = 8080

GIB = 1024**3
PERSON_QUOTA = 50 * GIB
TOTAL_QUOTA = 200 * GIB
CHUNK_LIMIT = 32 * 1024**2
JSON_LIMIT = 256 * 1024
LOG_LIMIT = 20 * 1024**2
MAX_WAITING = 100
MAX_KEYS = 20
MAX_HOURS = 24
# A helper polls at least every 20 seconds.
OFFLINE_AFTER = 90
# Workers stop locally after 90 seconds without a renewal. Reassignment
# allows ample time for termination and the last checkpoint.
LOST_AFTER = 300
WORKER_VERSION = "2"
RUN_TIMEOUT = "ran longer than its max hours"
# For a helper to take a Job it was given.
TAKE_SECONDS = 120
INVITE_SECONDS = 7 * 86400
KEEP_JOBS_SECONDS = 30 * 86400
START_ATTEMPTS = 3
AVOID_SECONDS = 3600

NAME = re.compile(r"[a-z][a-z0-9-]{1,23}")
JOB_ID = re.compile(r"[a-z]{8}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
# Only public registries: the lab's own nodes can pull private images.
REGISTRIES = {"docker.io", "ghcr.io", "quay.io", "nvcr.io"}
IMAGE = re.compile(
    r"[a-z0-9]+(?:[._/-]+[a-z0-9]+)*(?::[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?"
    r"(?:@sha256:[0-9a-f]{64})?"
)
ACTIVE = ("starting", "running")

SCHEMA = """
create table if not exists meta (key text primary key, value text not null);
create table if not exists people (
  name text primary key, admin integer not null default 0,
  weight real not null default 1, guaranteed integer not null default 2,
  can_high integer not null default 0, disabled integer not null default 0,
  created real not null);
create table if not exists keys (
  key_hash text primary key, person text not null, label text not null,
  agent integer not null, created real not null);
create table if not exists invites (
  code_hash text primary key, person text not null, expires real not null);
create table if not exists machines (
  name text primary key, owner text not null, kind text not null,
  key_hash text unique, gpu text not null default '', gpu_gib integer not null,
  memory_gib real not null default 0, last_seen real not null default 0,
  paused text not null default '', accepts text, outside integer,
  version text not null default '', created real not null);
create table if not exists jobs (
  id text primary key, owner text not null, image text not null,
  command text not null, env text not null, inputs text not null,
  gpu_gib integer not null, memory_gib real not null, cpus real not null,
  priority text not null, max_hours real not null, created real not null,
  state text not null, attempt integer not null default 1, machine text,
  level integer not null default 1,
  assigned real, running_at real, stopping text not null default '',
  interruptions integer not null default 0, start_failures integer not null default 0,
  avoid text not null default '{}', finished real, exit_code integer,
  reason text not null default '');
create index if not exists jobs_state on jobs (state);
create table if not exists key_policy (
  key_hash text primary key, scope text not null, expires real, last_used real);
create trigger if not exists expire_policy after delete on keys
begin delete from key_policy where key_hash=old.key_hash; end;
create table if not exists job_options (
  job text primary key, submitted_by text, prefer_idle integer, depends text, target text);
create table if not exists attempts (
  job text, attempt integer, machine text, assigned real, started real,
  ended real, outcome text, exit_code integer, reason text, primary key(job,attempt));
create trigger if not exists clean_attempts after delete on jobs
begin delete from attempts where job=old.id; delete from job_options where job=old.id; end;
create table if not exists device_requirements (
  job text primary key, gpu_name text, min_compute text, min_driver text);
create table if not exists attempt_devices (
  job text, attempt integer, backend text, gpu text, gpu_gib integer,
  compute_capability text, driver text, helper_version text,
  image_id text, image_digest text, primary key(job,attempt));
create trigger if not exists forget_devices after delete on jobs begin
  delete from device_requirements where job=old.id;
  delete from attempt_devices where job=old.id;
end;
create table if not exists telemetry(machine text primary key, readings text);
create trigger if not exists forget_telemetry after delete on machines begin
delete from telemetry where machine=old.name; end;
create table if not exists usage (
  person text not null, lender text not null, job text not null,
  gb_hours real not null, ended real not null);
"""


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def public_image(value: str) -> str:
    """The image with its registry spelled out, or a refusal."""
    if not IMAGE.fullmatch(value) or len(value) > 400:
        raise bad("image must look like docker.io/library/python:3.13@sha256:...")
    first, slash, _ = value.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        if first not in REGISTRIES:
            raise bad(f"images come from {', '.join(sorted(REGISTRIES))} only")
        return value
    return f"docker.io/{value}" if slash else f"docker.io/library/{value}"


def number(body: dict[str, Any], key: str, default: float, low: float, high: float):
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise bad(f"{key} must be a number")
    if not low <= value <= high:
        raise bad(f"{key} must be between {low:g} and {high:g}")
    return value


def device_requirements(body: dict[str, Any]) -> dict[str, str]:
    requirements = {}
    for key in ("gpu_name", "min_compute", "min_driver"):
        value = body.get(key)
        if value is None:
            continue
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 80
            or not value.isprintable()
        ):
            raise bad(f"invalid {key}")
        value = value.strip()
        if key == "min_compute" and not re.fullmatch(r"[1-9][0-9]?[.][0-9]+", value):
            raise bad("min_compute must be a version such as 7.5")
        if key != "gpu_name" and (
            not scheduler.version(value) or scheduler.version(value)[0] == 0
        ):
            raise bad(f"invalid numeric version for {key}")
        requirements[key] = value
    return requirements


def device_versions(readings: dict[str, Any]) -> dict[str, str]:
    return {
        key: value
        for key in ("driver", "compute_capability")
        if isinstance((value := readings.get(key)), str) and scheduler.version(value)
    }


class Hub:
    def __init__(self, data: Path, clock: Callable[[], float] = time.time) -> None:
        self.data = data
        self.clock = clock
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        data.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(
            data / "hub.db", check_same_thread=False, isolation_level=None
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(SCHEMA)
        if "profile" not in {
            r[1] for r in self.db.execute("pragma table_info(machines)")
        }:
            self.db.execute(
                "alter table machines add column profile text not null default 'desktop'"
            )
        self.db.executescript(projects.SCHEMA)
        self.db.executescript(capacity.SCHEMA)
        self.db.executescript(performance.SCHEMA)
        self.db.executescript(timed_jobs.SCHEMA)
        self.db.execute(
            "insert or ignore into meta values ('secret', ?)", (secrets.token_hex(32),)
        )
        self.secret = self.one("select value from meta where key='secret'")["value"]
        self.last_schedule = time.monotonic()
        self.last_reconcile: float | None = None
        self.artifacts = Artifacts(self)
        self.transfers = threading.BoundedSemaphore(4)

    # --- database

    def all(self, sql: str, *values: Any) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, values).fetchall()

    def one(self, sql: str, *values: Any) -> Any:
        with self.lock:
            return self.db.execute(sql, values).fetchone()

    @contextlib.contextmanager
    def change(self) -> Iterator[sqlite3.Connection]:
        """One transaction; wakes the scheduler and waiting helpers after."""
        with self.lock:
            self.db.execute("begin immediate")
            try:
                yield self.db
            except BaseException:
                self.db.execute("rollback")
                raise
            self.db.execute("commit")
            self.wake.notify_all()

    # --- people and machines

    def invite(self, name: str, **settings: Any) -> str:
        """Create a person if needed. Using the link replaces all their keys."""
        if name == performance.PROBE:
            raise bad("reserved diagnostic account")
        if not NAME.fullmatch(name):
            raise bad("names are 2-24 lowercase letters, digits and dashes")
        code = secrets.token_urlsafe(24)
        with self.change() as db:
            db.execute(
                "insert or ignore into people (name, created) values (?, ?)",
                (name, self.clock()),
            )
            self._settings(db, name, settings)
            db.execute("update people set disabled=0 where name=?", (name,))
            db.execute("delete from invites where person=?", (name,))
            db.execute(
                "insert into invites values (?, ?, ?)",
                (digest(code), name, self.clock() + INVITE_SECONDS),
            )
        return f"{PUBLIC_URL}/#join={code}"

    def _settings(
        self, db: sqlite3.Connection, name: str, settings: dict[str, Any]
    ) -> None:
        for key, low, high in (("weight", 0.1, 10), ("guaranteed", 0, 20)):
            if key in settings:
                value = number(settings, key, 1, low, high)
                db.execute(f"update people set {key}=? where name=?", (value, name))
        for key in ("admin", "can_high"):
            if key in settings:
                db.execute(
                    f"update people set {key}=? where name=?",
                    (int(settings[key] is True), name),
                )

    def update_person(self, name: str, settings: dict[str, Any]) -> None:
        with self.change() as db:
            if not self.one("select 1 from people where name=?", name):
                raise Refused(HTTPStatus.NOT_FOUND, "no such person")
            self._settings(db, name, settings)

    def remove_person(self, name: str) -> None:
        """Revoke every key at once. History stays, so balances still add up."""
        with self.change() as db:
            projects.remove_person(db, name)
            db.execute("update people set disabled=1, admin=0 where name=?", (name,))
            db.execute("delete from keys where person=?", (name,))
            db.execute("delete from invites where person=?", (name,))
            for job in self.all(
                "select id from jobs where owner=? and state in "
                "('queued', 'starting', 'running')",
                name,
            ):
                self._cancel(db, job["id"])
            for machine in self.all(
                "select name from machines where owner=? and kind='helper'", name
            ):
                self._remove_machine(db, machine["name"])

    def join(self, code: str) -> dict[str, str]:
        with self.change() as db:
            row = self.one(
                "select person from invites where code_hash=? and expires>?",
                digest(code),
                self.clock(),
            )
            if not row:
                raise Refused(HTTPStatus.FORBIDDEN, "this invite was used or expired")
            db.execute("delete from invites where code_hash=?", (digest(code),))
            db.execute("delete from keys where person=?", (row["person"],))
            key = self._add_key(db, row["person"], "main", agent=False)
        return {"name": row["person"], "key": key}

    def _add_key(
        self, db: sqlite3.Connection, person: str, label: str, agent: bool
    ) -> str:
        key = "gp_" + secrets.token_urlsafe(32)
        db.execute(
            "insert into keys values (?, ?, ?, ?, ?)",
            (digest(key), person, label, int(agent), self.clock()),
        )
        return key

    def add_agent_key(
        self, person: Any, label: Any, scope: str = "personal", days: int = 90
    ) -> str:
        """Personal agents share files. Isolated agents see their own work only."""
        if (
            scope not in ("isolated", "personal")
            or type(days) is not int
            or not 1 <= days <= 365
        ):
            raise bad("choose personal or isolated access and 1–365 days")
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 40:
            raise bad("name the key, in up to 40 characters")
        with self.change() as db:
            count = self.one(
                "select count(*) as n from keys where person=?", person["name"]
            )["n"]
            if count >= MAX_KEYS:
                raise bad(f"at most {MAX_KEYS} keys; revoke one first")
            key = self._add_key(db, person["name"], label.strip(), agent=True)
            db.execute(
                "insert into key_policy values(?,?,?,null)",
                (digest(key), scope, self.clock() + days * 86400),
            )
            return key

    def revoke_key(self, person: Any, key: str) -> None:
        with self.change() as db:
            gone = db.execute(
                "delete from keys where person=? and agent=1 and "
                "substr(key_hash, 1, 12)=?",
                (person["name"], key),
            )
            if not gone.rowcount:
                raise Refused(HTTPStatus.NOT_FOUND, "no such key")

    def person(self, key: str) -> Any:
        row = self.one(
            "select people.*,agent,keys.key_hash,coalesce(scope,'personal') scope,expires,last_used from keys join people on name=person left join key_policy using(key_hash) "
            "where keys.key_hash=? and disabled=0 and (expires is null or expires>?)",
            digest(key),
            self.clock(),
        )
        if row is None:
            return None
        if row["agent"] and (
            row["last_used"] is None or row["last_used"] < self.clock() - 60
        ):
            with self.change() as db:
                db.execute(
                    "update key_policy set last_used=? where key_hash=?",
                    (self.clock(), row["key_hash"]),
                )
        return {**dict(row), "admin": row["admin"] and not row["agent"]}

    def allowed_job(self, person: Any, job: str) -> bool:
        return person["scope"] != "isolated" or bool(
            self.one(
                "select 1 from job_options where job=? and submitted_by=?",
                job,
                person["key_hash"],
            )
        )

    def authorize_path(self, person: Any, path: str) -> None:
        if person["scope"] != "isolated":
            return
        parts = clean_path(path).parts
        if len(parts) >= 2:
            if parts[:2] == ("agents", person["key_hash"][:12]):
                return
            if parts[0] == "jobs" and self.allowed_job(person, parts[1]):
                return
        raise Refused(
            HTTPStatus.FORBIDDEN,
            "use agents/" + person["key_hash"][:12] + "/ or your own job folder",
        )

    def machine(self, key: str) -> Any:
        return self.one("select * from machines where key_hash=?", digest(key))

    def add_machine(self, owner: str, body: dict[str, Any]) -> dict[str, str]:
        name = body.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise bad("machine names are 2-24 lowercase letters, digits and dashes")
        if name in ("homelab-04", "homelab-05"):
            raise Refused(HTTPStatus.CONFLICT, "reserved cluster machine name")
        gib = int(number(body, "gpu_gib", 0, 1, 1024))
        key = "gm_" + secrets.token_urlsafe(32)
        with self.change() as db:
            row = self.one("select owner, kind from machines where name=?", name)
            if row and (row["owner"] != owner or row["kind"] != "helper"):
                raise Refused(HTTPStatus.CONFLICT, "that machine name is taken")
            if row and self.one(
                "select 1 from jobs where machine=? and state in ('starting','running')",
                name,
            ):
                raise Refused(
                    HTTPStatus.CONFLICT, "drain this machine before replacing it"
                )
            db.execute(
                "insert into machines (name, owner, kind, key_hash, gpu, gpu_gib, "
                "created) values (?, ?, 'helper', ?, ?, ?, ?) on conflict (name) do "
                "update set key_hash=excluded.key_hash, gpu=excluded.gpu, last_seen=0, "
                "gpu_gib=excluded.gpu_gib",
                (
                    name,
                    owner,
                    digest(key),
                    str(body.get("gpu", ""))[:80],
                    gib,
                    self.clock(),
                ),
            )
        return {"name": name, "key": key}

    def set_cluster_machines(self, machines: list[dict[str, Any]]) -> None:
        """The lab's own nodes come from configuration, not registration."""
        with self.change() as db:
            for item in machines:
                profile = item.get("profile", "server")
                if profile not in scheduler.PROFILES:
                    raise ValueError("invalid cluster machine profile")
                db.execute(
                    "insert or replace into telemetry values (?,?)",
                    (item["name"], json.dumps(device_versions(item))),
                )
                db.execute(
                    "insert into machines (name, owner, kind, gpu, gpu_gib, created) "
                    "values (:name, :owner, 'cluster', :gpu, :gpu_gib, :now) "
                    "on conflict (name) do update set owner=excluded.owner, "
                    "kind='cluster', key_hash=null, gpu=excluded.gpu, "
                    "gpu_gib=excluded.gpu_gib",
                    {**item, "now": self.clock()},
                )
                db.execute(
                    "update machines set profile=? where name=?",
                    (profile, item["name"]),
                )
            names = {item["name"] for item in machines}
            for row in self.all("select name from machines where kind='cluster'"):
                if row["name"] not in names:
                    self._remove_machine(db, row["name"])

    def remove_machine(self, person: Any, name: str) -> None:
        with self.change() as db:
            row = self.one("select owner, kind from machines where name=?", name)
            if not row or row["kind"] != "helper":
                raise Refused(HTTPStatus.NOT_FOUND, "no such machine")
            if row["owner"] != person["name"] and not person["admin"]:
                raise Refused(HTTPStatus.FORBIDDEN, "not your machine")
            self._remove_machine(db, name)

    def _remove_machine(self, db: sqlite3.Connection, name: str) -> None:
        # Revoke credentials immediately, but keep the old heartbeat and
        # holder until its local watchdog has had time to stop the workload.
        if self.one(
            "select 1 from jobs where machine=? and state in ('starting','running')",
            name,
        ):
            db.execute(
                "update machines set kind='retiring',key_hash=null,paused='removed' "
                "where name=?",
                (name,),
            )
        else:
            db.execute("delete from machines where name=?", (name,))

    # --- jobs

    def array(self, person: Any, body: dict[str, Any]) -> list[str]:
        start, end = body.get("start"), body.get("end")
        env = body.get("env", {})
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start <= end <= 2**31
            or end - start >= MAX_WAITING
            or not isinstance(env, dict)
        ):
            raise bad("use an increasing array of at most 100 non-negative indices")
        with self.change() as db:
            return [
                self.submit(
                    person, {**body, "env": {**env, "GPU_POOL_INDEX": str(index)}}, db
                )
                for index in range(start, end + 1)
            ]

    def submit(
        self,
        person: Any,
        body: dict[str, Any],
        transaction: sqlite3.Connection | None = None,
    ) -> str:
        needs = device_requirements(body)
        image = public_image(str(body.get("image", "")))
        command = body.get("command", [])
        env = body.get("env", {})
        inputs = body.get("inputs", [])
        if not isinstance(command, list) or not all(
            isinstance(word, str) and "\0" not in word for word in command
        ):
            raise bad("command must be a list of strings")
        if not isinstance(env, dict) or not all(
            ENV_NAME.fullmatch(key) and isinstance(value, str) and "\0" not in value
            for key, value in env.items()
        ):
            raise bad("env must map variable names to strings")
        if not isinstance(inputs, list) or len(inputs) > 50:
            raise bad("inputs must be a list of up to 50 paths")
        paths = [str(clean_path(str(path))) for path in inputs]
        for folder in paths:
            self.authorize_path(person, folder)
        depends = body.get("after")
        if depends is not None:
            if not isinstance(depends, str):
                raise bad("after must be a job ID")
            self.job(person, depends)
        target = body.get("machine")
        if target is not None and (
            not isinstance(target, str)
            or not self.one("select 1 from machines where name=?", target)
        ):
            raise bad("unknown machine")
        priority = body.get("priority", "normal")
        if not isinstance(priority, str) or priority not in scheduler.PRIORITIES:
            raise bad("priority must be low, normal or high")
        if priority == "high" and not person["can_high"]:
            raise Refused(HTTPStatus.FORBIDDEN, "your account cannot use high")
        job = "".join(secrets.choice("bcdfghjklmnpqrstvwxz") for _ in range(8))
        limit = 7 * 24 if person["admin"] else MAX_HOURS
        values = (
            job,
            person["name"],
            image,
            json.dumps(command),
            json.dumps(env),
            json.dumps(paths),
            int(number(body, "gpu_gib", 0, 0, 1024)),
            number(body, "memory_gib", 2, 0.25, 512),
            number(body, "cpus", 2, 0.25, 128),
            priority,
            number(body, "max_hours", 6, 0.01, limit),
            self.clock(),
            "queued",
        )
        with (
            contextlib.nullcontext(transaction)
            if transaction is not None
            else self.change()
        ) as db:
            immediate = [
                path
                for path in paths
                if not depends
                or not PurePosixPath(path).is_relative_to("jobs/" + depends)
            ]
            self.artifacts.check_inputs(person["name"], job, immediate, submit=True)
            waiting = self.one(
                "select count(*) as n from jobs where owner=? and state='queued'",
                person["name"],
            )["n"]
            if waiting >= MAX_WAITING:
                raise Refused(
                    HTTPStatus.TOO_MANY_REQUESTS, f"{MAX_WAITING} Jobs already wait"
                )
            db.execute(
                "insert into jobs (id, owner, image, command, env, inputs, gpu_gib, "
                "memory_gib, cpus, priority, max_hours, created, state) values "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            db.execute(
                "insert into job_options values(?,?,?,?,?)",
                (
                    job,
                    person["key_hash"],
                    body.get("prefer_idle") is True,
                    depends,
                    target,
                ),
            )
            if body.get("fastest") is True:
                db.execute("insert into fastest values(?)", (job,))
            if needs:
                db.execute(
                    "insert into device_requirements values(?,?,?,?)",
                    (
                        job,
                        needs.get("gpu_name"),
                        needs.get("min_compute"),
                        needs.get("min_driver"),
                    ),
                )
        return job

    def requirements(self, job: str) -> dict[str, str]:
        row = self.one(
            "select gpu_name,min_compute,min_driver from device_requirements where job=?",
            job,
        )
        return {key: value for key, value in dict(row).items() if value} if row else {}

    def sender(self, job: str) -> dict[str, str] | None:
        """The agent key a job came from. None when a person sent it themselves."""
        row = self.one(
            "select o.submitted_by key, k.label, k.agent from job_options o "
            "left join keys k on k.key_hash=o.submitted_by where o.job=?",
            job,
        )
        if not row or not row["key"] or row["agent"] == 0:
            return None
        if row["agent"] is None:
            return {"id": "revoked", "label": "an old key"}
        return {"id": row["key"][:12], "label": row["label"]}

    def job(self, person: Any, job: str) -> Any:
        row = self.one("select * from jobs where id=? and owner=?", job, person["name"])
        if not row or not self.allowed_job(person, job):
            raise Refused(HTTPStatus.NOT_FOUND, "no such Job of yours")
        return row

    def machines(self, now: float) -> list[scheduler.Machine]:
        booked = capacity.current(self, now)
        return [
            scheduler.Machine(
                name=row["name"],
                owner=row["owner"],
                gpu_gib=row["gpu_gib"],
                profile=row["profile"],
                server_probe=row["kind"] == "cluster" and row["profile"] == "server",
                gflops=row["gflops"] or 0,
                memory_gib=row["memory_gib"],
                online=row["last_seen"] > now - OFFLINE_AFTER,
                paused=bool(row["paused"]),
                accepts=(
                    frozenset(json.loads(row["accepts"])) if row["accepts"] else None
                ),
                outside_rank=row["outside"],
                reserved_for=booked.get(row["name"]),
                gpu=row["gpu"],
                **device_versions(json.loads(row["readings"] or "{}")),
            )
            for row in self.all(
                "select m.*,t.readings,b.gflops from machines m left join telemetry t on t.machine=m.name left join benchmarks b on b.machine=m.name and b.measured>?",
                now - 30 * 86400,
            )
        ]

    def preflight(self, person: Any, body: dict[str, Any]) -> dict[str, Any]:
        priority = body.get("priority", "normal")
        if (
            not isinstance(priority, str)
            or priority not in scheduler.PRIORITIES
            or (priority == "high" and not person["can_high"])
        ):
            raise bad("unsupported priority")
        needs = device_requirements(body)
        candidate = scheduler.Job(
            "preview",
            person["name"],
            priority,
            self.clock(),
            int(number(body, "gpu_gib", 0, 0, 1024)),
            number(body, "memory_gib", 2, 0.25, 512),
            gpu_name=needs.get("gpu_name", ""),
            min_compute=needs.get("min_compute", ""),
            min_driver=needs.get("min_driver", ""),
        )
        machines = self.fit_report(candidate, body.get("machine"))
        queued = self.one("select count(*) n from jobs where state='queued'")["n"]
        return {
            "machines": machines,
            "queued": queued,
            "estimated_wait_seconds": performance.estimate(self, machines, queued),
        }

    def fit_report(
        self, candidate: scheduler.Job, target: str | None
    ) -> list[dict[str, Any]]:
        now = self.clock()
        machines = self.machines(now)
        active = [
            scheduler.Job(
                r["id"],
                r["owner"],
                r["priority"],
                r["created"],
                machine=r["machine"],
                started=r["assigned"],
                stopping=bool(r["stopping"]),
            )
            for r in self.all(
                "select * from jobs where state in ('starting','running')"
            )
        ]
        ranks = scheduler.Ranks(
            {p.name: p for p in self.people()}, {m.name: m for m in machines}, active
        )
        holders = {j.machine: j for j in active}
        report = []
        for m in machines:
            why = (
                "different machine requested"
                if target and target != m.name
                else scheduler.blocker(candidate, m)
            )
            rank = ranks.rank(candidate, m)
            holder = holders.get(m.name)
            if (
                not why
                and m.outside_rank is not None
                and min(rank, scheduler.PRIORITIES[candidate.priority])
                <= m.outside_rank
            ):
                why = "occupied outside the pool"
            if (
                not why
                and holder
                and (holder.stopping or rank <= ranks.running[holder.id])
            ):
                why = (
                    "finishing previous job"
                    if holder.stopping
                    else "busy with equal or higher priority"
                )
            report.append(
                {
                    "name": m.name,
                    "gpu_gib": m.gpu_gib,
                    "profile": m.profile,
                    "gflops": m.gflops or None,
                    "credits_per_hour": performance.rate(m.gpu_gib, m.gflops),
                    "gpu": m.gpu,
                    "driver": m.driver,
                    "compute_capability": m.compute_capability,
                    "memory_gib": m.memory_gib,
                    "eligible": not why,
                    "reason": why,
                    "interrupts": not why
                    and (holder is not None or m.outside_rank is not None),
                }
            )
        return report

    def candidate(self, row: Any) -> scheduler.Job:
        avoid = {
            m: until
            for m, until in json.loads(row["avoid"]).items()
            if until > self.clock()
        }
        needs = self.requirements(row["id"])
        return scheduler.Job(
            row["id"],
            row["owner"],
            row["priority"],
            row["created"],
            row["gpu_gib"],
            row["memory_gib"],
            avoid=frozenset(avoid),
            gpu_name=needs.get("gpu_name", ""),
            min_compute=needs.get("min_compute", ""),
            min_driver=needs.get("min_driver", ""),
        )

    def waiting_note(self, row: Any) -> str:
        if row["state"] != "queued":
            return row["reason"] or row["stopping"]
        opt = self.one("select depends,target from job_options where job=?", row["id"])
        if opt and opt["depends"]:
            return "waiting for " + opt["depends"]
        candidate = self.candidate(row)
        report = self.fit_report(candidate, opt and opt["target"])
        if any(m["eligible"] for m in report):
            return row["reason"]
        notes = []
        for m in report:
            why = m["reason"]
            if why == "different machine requested":
                continue
            if why == "retry cooldown":
                until = json.loads(row["avoid"])[m["name"]]
                why += f" ({int(until - self.clock())}s)"
            notes.append(f"{m['name']}: {why}")
        return (
            "; ".join(filter(None, [row["reason"], *notes])) or "no machines registered"
        )

    def cancel(self, person: Any, job: str) -> None:
        with self.change() as db:
            row = self.one("select * from jobs where id=?", job)
            if not row:
                raise Refused(HTTPStatus.NOT_FOUND, "no such Job")
            if (
                row["owner"] != person["name"] and not person["admin"]
            ) or not self.allowed_job(person, job):
                raise Refused(HTTPStatus.FORBIDDEN, "not your Job")
            self._cancel(db, job)

    def _cancel(self, db: sqlite3.Connection, job: str) -> None:
        db.execute(
            "update jobs set state='canceled', finished=? where id=? and state='queued'",
            (self.clock(), job),
        )
        db.execute(
            "update jobs set stopping='canceled' where id=? and state in "
            "('starting', 'running')",
            (job,),
        )

    def running(
        self, job: str, attempt: int, image_id: Any = None, image_digest: Any = None
    ) -> None:
        with self.change() as db:
            db.execute(
                "update jobs set state='running', running_at=? "
                "where id=? and attempt=? and state='starting'",
                (self.clock(), job, attempt),
            )

            # Kubernetes can report a repository digest or a runtime ID.
            # Docker sends a separate registry digest only when available.
            if isinstance(image_id, str) and re.fullmatch(
                r"[A-Za-z0-9_:/@.+-]{1,512}", image_id
            ):
                if "@" in image_id:
                    image_digest = image_id.rsplit("@", 1)[1]
                if not isinstance(image_digest, str) or not re.fullmatch(
                    "sha256:[0-9a-f]{64}", image_digest
                ):
                    image_digest = None
                db.execute(
                    "update attempt_devices set image_id=coalesce(image_id,?), image_digest=coalesce(image_digest,?) "
                    "where job=? and attempt=? and (image_id is null or image_id=?) "
                    "and exists (select 1 from jobs where id=? and attempt=? and state='running')",
                    (image_id, image_digest, job, attempt, image_id, job, attempt),
                )

    def finish(
        self,
        job: str,
        attempt: int,
        exit_code: int | None,
        interrupted: bool = False,
        reason: str = "",
        start_failed: bool = False,
    ) -> None:
        """End an attempt. Late reports about an earlier attempt are ignored."""
        with self.change() as db:
            row = self.one(
                "select * from jobs where id=? and attempt=? and state in "
                "('starting', 'running')",
                job,
                attempt,
            )
            if not row:
                return
            if (
                exit_code == 0
                and not interrupted
                and not row["stopping"]
                and not self.artifacts.final(row)
            ):
                exit_code = 1
                reason = "results incomplete: final upload was not verified"
            if start_failed and row["start_failures"] + 1 < START_ATTEMPTS:
                avoid = json.loads(row["avoid"])
                avoid[row["machine"]] = self.clock() + AVOID_SECONDS
                db.execute(
                    "update jobs set start_failures=start_failures+1, avoid=? "
                    "where id=?",
                    (json.dumps(avoid), job),
                )
                interrupted = True
            self._end(db, row, exit_code, interrupted, reason)

    def _end(
        self,
        db: sqlite3.Connection,
        row: Any,
        exit_code: int | None,
        interrupted: bool,
        reason: str,
    ) -> None:
        now = self.clock()
        outcome = (
            "canceled"
            if row["stopping"] == "canceled"
            else "interrupted"
            if interrupted or row["stopping"]
            else "done"
            if exit_code == 0
            else "failed"
        )
        db.execute(
            "insert or replace into attempts values(?,?,?,?,?,?,?,?,?)",
            (
                row["id"],
                row["attempt"],
                row["machine"],
                row["assigned"],
                row["running_at"],
                now,
                outcome,
                exit_code,
                (reason or row["stopping"])[:300],
            ),
        )
        if row["running_at"]:
            card = self.one(
                "select owner, gpu_gib from machines where name=?", row["machine"]
            )
            if card:
                transfer = self.one(
                    "select started from deliveries where job=? and attempt=?",
                    row["id"],
                    row["attempt"],
                )
                stopped = min(now, transfer["started"]) if transfer else now
                hours = max(0, stopped - row["running_at"]) / 3600
                price = self.one(
                    "select rate from pricing where job=? and attempt=?",
                    row["id"],
                    row["attempt"],
                )
                db.execute(
                    "insert into usage values (?, ?, ?, ?, ?)",
                    (
                        row["owner"],
                        card["owner"],
                        row["id"],
                        hours * (price["rate"] if price else card["gpu_gib"]),
                        now,
                    ),
                )
        if row["stopping"] == "canceled":
            state = "canceled"
        elif row["stopping"] or interrupted:
            db.execute(
                "update jobs set state='queued', attempt=attempt+1, machine=null, "
                "assigned=null, running_at=null, stopping='', reason=?, "
                "interruptions=interruptions+? where id=?",
                (
                    (reason or row["stopping"])[:300],
                    int(bool(row["running_at"])),
                    row["id"],
                ),
            )
            return
        else:
            state = "done" if exit_code == 0 else "failed"
        db.execute(
            "update jobs set state=?, finished=?, exit_code=?, reason=?, stopping='' "
            "where id=?",
            (state, now, exit_code, reason[:300], row["id"]),
        )

    # --- scheduling

    def schedule(self) -> None:
        now = self.clock()
        with self.change() as db:
            for row in self.all(
                "select jobs.* from jobs left join machines on machines.name="
                "jobs.machine where state in ('starting', 'running') and "
                "coalesce(last_seen, 0) < ?",
                now - LOST_AFTER,
            ):
                self._end(db, row, None, True, f"lost contact with {row['machine']}")
            db.execute(
                "update jobs set state='failed',finished=?,reason='dependency failed or missing' where state='queued' and id in (select o.job from job_options o left join jobs d on d.id=o.depends where o.depends is not null and (d.state in ('failed','canceled') or d.id is null))",
                (now,),
            )
            for dependent in self.all(
                "select j.id,j.owner,j.inputs,o.depends from job_options o join jobs j on j.id=o.job join jobs d on d.id=o.depends where j.state='queued' and d.state='done'"
            ):
                deferred = [
                    p
                    for p in json.loads(dependent["inputs"])
                    if PurePosixPath(p).is_relative_to("jobs/" + dependent["depends"])
                ]
                try:
                    self.artifacts.check_inputs(
                        dependent["owner"], dependent["id"], deferred, submit=True
                    )
                except Refused as exc:
                    db.execute(
                        "update jobs set state='failed',finished=?,reason=? where id=?",
                        (now, str(exc)[:300], dependent["id"]),
                    )
                db.execute(
                    "update job_options set depends=null where job=?",
                    (dependent["id"],),
                )
            db.execute(
                "delete from machines where kind='retiring' and not exists "
                "(select 1 from jobs where jobs.machine=machines.name "
                "and state in ('starting','running'))"
            )
            machines = self.machines(now)
            for machine in machines:
                if machine.reserved_for:
                    db.execute(
                        "update jobs set stopping='reserved by lender' where machine=? and owner!=? and stopping='' and state in ('starting','running') and not exists(select 1 from deliveries where job=jobs.id and attempt=jobs.attempt)",
                        (machine.name, machine.reserved_for),
                    )
            people = self.people()
            jobs = [
                scheduler.Job(
                    id=row["id"],
                    owner=row["owner"],
                    priority=row["priority"],
                    created=row["created"],
                    gpu_gib=row["gpu_gib"],
                    memory_gib=row["memory_gib"],
                    machine=row["machine"],
                    started=row["assigned"] or 0,
                    stopping=bool(row["stopping"]),
                    prefer_idle=bool(row["prefer_idle"]),
                    fastest=bool(row["fastest"]),
                    target=row["target"],
                    gpu_name=row["gpu_name"] or "",
                    min_compute=row["min_compute"] or "",
                    min_driver=row["min_driver"] or "",
                    avoid=frozenset(
                        name
                        for name, until in json.loads(row["avoid"]).items()
                        if until > now
                    ),
                )
                for row in self.all(
                    "select j.*,exists(select 1 from fastest f where f.job=j.id) fastest,o.prefer_idle,o.target,d.gpu_name,d.min_compute,d.min_driver "
                    "from jobs j left join job_options o on j.id=o.job "
                    "left join device_requirements d on d.job=j.id where o.depends is null and state in "
                    "('queued', 'starting', 'running')"
                )
            ]
            plan = scheduler.plan(people, machines, jobs, self.balances(), now=now)
            for job, machine, level in plan.start:
                db.execute(
                    "update jobs set state='starting', machine=?, assigned=?, "
                    "level=?, reason='' where id=? and state='queued'",
                    (machine, now, level, job),
                )
                card = next(item for item in machines if item.name == machine)
                db.execute(
                    "insert or replace into pricing select id,attempt,?,? from jobs where id=?",
                    (machine, performance.rate(card.gpu_gib, card.gflops), job),
                )
                db.execute(
                    "insert into attempt_devices(job,attempt,backend,gpu,gpu_gib,compute_capability,driver,helper_version) "
                    "select j.id,j.attempt,m.kind,m.gpu,m.gpu_gib,?,?,m.version from jobs j "
                    "join machines m on m.name=j.machine where j.id=?",
                    (card.compute_capability, card.driver, job),
                )
            for job in plan.stop:
                db.execute(
                    "update jobs set stopping='made room for another Job' "
                    "where id=? and stopping=''",
                    (job,),
                )

    def people(self) -> list[scheduler.Person]:
        return [
            scheduler.Person(row["name"], row["weight"], row["guaranteed"])
            for row in self.all("select * from people where disabled=0")
        ]

    def usage(self, now: float) -> list[scheduler.Usage]:
        usage = [
            scheduler.Usage(row["person"], row["lender"], row["gb_hours"], row["ended"])
            for row in self.all(
                "select * from usage where ended>?",
                now - 8 * scheduler.HALF_LIFE_SECONDS,
            )
        ]
        usage += [
            scheduler.Usage(
                row["owner"],
                row["lender"],
                max(0, min(now, row["started"] or now) - row["running_at"])
                / 3600
                * row["card"],
                now,
            )
            for row in self.all(
                "select jobs.owner, machines.owner as lender, running_at, deliveries.started, "
                "coalesce(pricing.rate,machines.gpu_gib) as card from jobs join machines on "
                "machines.name=jobs.machine left join pricing on pricing.job=jobs.id and pricing.attempt=jobs.attempt left join deliveries on deliveries.job=jobs.id and deliveries.attempt=jobs.attempt where state='running'"
            )
        ]
        # Diagnostics retain raw attempts and usage for auditing. They must
        # never earn lender credit or change anyone's scheduling priority.
        return [
            item
            for item in usage
            if not item.person.startswith("probe-")
            and not item.lender.startswith("probe-")
        ]

    def balances(self) -> dict[str, float]:
        now = self.clock()
        return scheduler.balances(self.people(), self.usage(now), now)

    def tidy(self) -> None:
        old = self.clock() - KEEP_JOBS_SECONDS
        with self.change() as db:
            for row in self.all("select id from jobs where finished<?", old):
                (self.data / "logs" / row["id"]).unlink(missing_ok=True)
                db.execute("delete from jobs where id=?", (row["id"],))
            db.execute(
                "delete from usage where ended<?",
                (self.clock() - 10 * scheduler.HALF_LIFE_SECONDS,),
            )
            db.execute("delete from invites where expires<?", (self.clock(),))
            db.execute(
                "delete from meta where key like 'log:gpu-run-hub-%' and not exists "
                "(select 1 from jobs where key='log:gpu-run-hub-'||id||'-'||attempt "
                "and state in ('starting','running'))"
            )
        self.artifacts.collect()
        # Legacy uploads that were never finished.
        for part in (self.data / "parts").glob("*"):
            with contextlib.suppress(FileNotFoundError):
                if part.stat().st_mtime < time.time() - 86400:
                    part.unlink()

    # --- a helper's side

    def job_token(self, job: str, attempt: int) -> str:
        """Good for one attempt's files, and only while that attempt runs."""
        text = f"{job}.{attempt}"
        mac = hmac.new(self.secret.encode(), text.encode(), hashlib.sha256)
        return f"gj_{text}.{mac.hexdigest()}"

    def token_job(self, token: str) -> Any:
        job, _, rest = token.removeprefix("gj_").partition(".")
        attempt = rest.partition(".")[0]
        if not JOB_ID.fullmatch(job) or not attempt.isdecimal():
            return None
        if not hmac.compare_digest(token, self.job_token(job, int(attempt))):
            return None
        return self.one(
            "select jobs.* from jobs join machines on machines.name=jobs.machine "
            "where id=? and attempt=? and state in ('starting', 'running') "
            "and kind!='retiring' and last_seen>?",
            job,
            int(attempt),
            self.clock() - LOST_AFTER,
        )

    def lease(self, token: str) -> dict[str, Any]:
        """Kubelet's local probe checks this permission via the pod watchdog."""
        with self.change() as db:
            row = self.token_job(token)
            if not row or row["stopping"]:
                return {"seconds": 0}
            # A reachable hub could still have lost contact with Kubernetes.
            # Never grant a full lease near the assignment's expiry.
            node = self.one(
                "select last_seen from machines where name=?", row["machine"]
            )
            seconds = min(
                OFFLINE_AFTER, max(0, node["last_seen"] + OFFLINE_AFTER - self.clock())
            )
            if not seconds:
                return {"seconds": 0}
            if row["running_at"] is not None:
                seconds = min(
                    seconds,
                    max(0, row["running_at"] + row["max_hours"] * 3600 - self.clock()),
                )
                if seconds == 0:
                    db.execute(
                        "update jobs set reason=? where id=?", (RUN_TIMEOUT, row["id"])
                    )
            return {"seconds": seconds}

    def spec(self, row: Any) -> dict[str, Any]:
        return {
            **{
                key: row[key]
                for key in (
                    "id",
                    "attempt",
                    "owner",
                    "image",
                    "gpu_gib",
                    "memory_gib",
                    "cpus",
                    "max_hours",
                )
            },
            **self.requirements(row["id"]),
            "command": json.loads(row["command"]),
            "env": json.loads(row["env"]),
            "inputs": json.loads(row["inputs"]),
            "token": self.job_token(row["id"], row["attempt"]),
        }

    def settings(self, row: Any) -> dict[str, Any]:
        """What was asked for, in the form submit() takes."""
        private = {"id", "attempt", "owner", "token"}
        found = {k: v for k, v in self.spec(row).items() if k not in private}
        found["priority"] = row["priority"]
        options = self.one(
            "select target,prefer_idle,depends from job_options where job=?", row["id"]
        )
        if options:
            found.update(
                machine=options["target"],
                prefer_idle=bool(options["prefer_idle"]),
                after=options["depends"],
                fastest=bool(self.one("select 1 from fastest where job=?", row["id"])),
            )
        return found

    def poll(
        self, machine: str, body: dict[str, Any], wait: float, key_hash: str
    ) -> dict[str, Any]:
        if body.get("version") != WORKER_VERSION:
            raise Refused(
                HTTPStatus.UPGRADE_REQUIRED, "download the new gpu-pool and rerun lend"
            )
        reported = {
            (str(item.get("id")), item.get("attempt"))
            for item in body.get("jobs", [])
            if isinstance(item, dict)
        }
        accepts = body.get("accepts")
        profile = body.get("profile", "desktop")
        if profile not in scheduler.PROFILES:
            raise bad("invalid machine profile")
        with self.change() as db:
            old = self.one(
                "select last_seen from machines where name=? and key_hash=?",
                machine,
                key_hash,
            )
            if old is None:
                raise Refused(HTTPStatus.GONE, "machine removed")
            db.execute(
                "update machines set last_seen=?, paused=?, memory_gib=?, accepts=?, "
                "version=?, profile=? where name=?",
                (
                    self.clock(),
                    str(body.get("paused", ""))[:80],
                    number(body, "memory_gib", 0, 0, 4096),
                    json.dumps([str(name) for name in accepts][:100])
                    if isinstance(accepts, list)
                    else None,
                    str(body.get("version", ""))[:20],
                    profile,
                    machine,
                ),
            )
            readings = monitor.sanitize(body.get("telemetry"))
            performance.score(db, machine, body.get("benchmark"), self.clock())
            db.execute(
                "insert or replace into telemetry values(?,?)",
                (machine, json.dumps(readings)),
            )
            capacity.record(db, machine, readings, self.clock())
            paused = str(body.get("paused", ""))[:80]
            for row in self.all(
                "select * from jobs where machine=? and state in "
                "('starting', 'running')",
                machine,
            ):
                if old["last_seen"] <= self.clock() - LOST_AFTER:
                    self._end(db, row, None, True, f"lost contact with {machine}")
                    continue
                if (row["id"], row["attempt"]) in reported:
                    continue
                if row["state"] == "running":
                    # The PC restarted or its helper crashed.
                    self._end(db, row, None, True, f"{machine} restarted")
                elif paused:
                    # Paused between the hub's decision and this poll.
                    self._end(db, row, None, True, paused)
                elif row["assigned"] < self.clock() - TAKE_SECONDS:
                    self._end(db, row, None, True, f"{machine} did not take it")
        deadline = time.monotonic() + wait
        with self.wake:
            while True:
                if not self.one(
                    "select 1 from machines where name=? and key_hash=?",
                    machine,
                    key_hash,
                ):
                    raise Refused(HTTPStatus.GONE, "machine removed")
                answer = self._orders(machine, reported)
                answer["lease_seconds"] = OFFLINE_AFTER
                left = deadline - time.monotonic()
                if answer["start"] or answer["stop"] or left <= 0:
                    return answer
                self.wake.wait(left)

    def _orders(self, machine: str, reported: set[tuple[str, Any]]) -> dict[str, Any]:
        rows = self.all(
            "select * from jobs where machine=? and state in ('starting', 'running')",
            machine,
        )
        current = {(row["id"], row["attempt"]): row for row in rows}
        stop = [
            {"id": job, "reason": "no longer assigned here"}
            for job, attempt in reported
            if (job, attempt) not in current
        ]
        start = []
        for key, row in current.items():
            if row["stopping"]:
                if key in reported:
                    stop.append({"id": row["id"], "reason": row["stopping"]})
                else:
                    # Never started there, so there is nothing to stop.
                    self.finish(row["id"], row["attempt"], None, interrupted=True)
            elif key not in reported:
                start.append(self.spec(row))
        return {"start": start, "stop": stop}

    # --- logs and files

    def log_path(self, job: str) -> Path:
        return self.data / "logs" / job

    def write_log(self, job: str, offset: int | None, data: bytes) -> int:
        """Append at `offset`; a repeated chunk is written once. Returns the
        size, from which a helper that lost an answer continues."""
        path = self.log_path(job)
        path.parent.mkdir(exist_ok=True)
        with self.lock:
            size = path.stat().st_size if path.exists() else 0
            if offset is not None and offset != size:
                return size
            if size < LOG_LIMIT:
                with path.open("ab") as file:
                    file.write(data[: LOG_LIMIT - size])
                    if size + len(data) >= LOG_LIMIT:
                        file.write(b"\n[log limit reached]\n")
            return size + len(data)

    def used(self, person: str) -> int:
        return self.artifacts.usage(person)[0]

    def list_files(self, person: str, path: str) -> list[dict[str, Any]]:
        return self.artifacts.listing(person, path)

    def write_file(
        self,
        person: str,
        path: str,
        query: dict[str, str],
        data: bytes,
        token: str = "",
    ) -> None:
        self.artifacts.write(
            person, path, query, data, token, PERSON_QUOTA, TOTAL_QUOTA
        )

    def delete_files(self, person: str, path: str) -> None:
        self.artifacts.remove(person, path)

    # --- what the website and `status` show

    def status(self, person: Any) -> dict[str, Any]:
        now = self.clock()
        usage = self.usage(now)
        balance = scheduler.balances(self.people(), usage, now)
        used: dict[str, float] = {}
        contributed: dict[str, float] = {}
        members = {p.name for p in self.people()}
        for item in usage:
            if item.person not in members or item.lender not in members:
                continue
            if item.ended <= now - 7 * 86400:
                continue
            used[item.person] = used.get(item.person, 0) + item.gb_hours
            if item.person != item.lender:
                contributed[item.lender] = (
                    contributed.get(item.lender, 0) + item.gb_hours
                )
        lent = {
            row["name"]
            for row in self.all(
                "select name from machines where owner=?", person["name"]
            )
        }
        jobs = []
        for row in self.all(
            "select * from jobs where state in ('queued', 'starting', 'running') "
            "or (owner=? and finished>?) order by created desc",
            person["name"],
            now - 7 * 86400,
        ):
            job = {
                key: row[key]
                for key in (
                    "id",
                    "owner",
                    "state",
                    "priority",
                    "machine",
                    "created",
                    "running_at",
                    "finished",
                    "exit_code",
                    "interruptions",
                    "gpu_gib",
                )
            }
            job["mine"] = row["owner"] == person["name"] and self.allowed_job(
                person, row["id"]
            )
            if not job["mine"] and row["finished"]:
                continue
            job["delivery"] = self.artifacts.delivery(row)
            # A lender may know what runs on their PC; others only that it does.
            if job["mine"] or (row["machine"] in lent and not person["agent"]):
                job["image"] = row["image"]
                job["command"] = json.loads(row["command"])
                job["reason"] = self.waiting_note(row)
            if job["mine"]:
                job["agent"] = self.sender(row["id"])
            jobs.append(job)
        holders = {job["machine"]: job for job in jobs if job["state"] in ACTIVE}
        machines = []
        booked = capacity.current(self, now)
        readings = {
            r["machine"]: json.loads(r["readings"])
            for r in self.all("select * from telemetry")
        }
        for row in self.all(
            "select m.*,b.gflops,b.measured from machines m left join benchmarks b on b.machine=m.name and b.measured>? order by gpu_gib desc, name",
            now - 30 * 86400,
        ):
            if row["last_seen"] <= now - OFFLINE_AFTER:
                state = "offline"
            elif row["paused"]:
                state = "paused"
            elif row["name"] in holders:
                state = "busy"
            elif row["outside"] is not None:
                state = "in use by the lab"
            elif row["name"] in booked:
                state = "reserved"
            else:
                state = "free"
            machines.append(
                {
                    "name": row["name"],
                    "owner": row["owner"],
                    "gpu": row["gpu"],
                    "gpu_gib": row["gpu_gib"],
                    "profile": row["profile"],
                    "gflops": row["gflops"],
                    "measured": row["measured"],
                    "credits_per_hour": performance.rate(
                        row["gpu_gib"], row["gflops"] or 0
                    ),
                    "memory_gib": row["memory_gib"],
                    "last_seen": row["last_seen"],
                    "compute_capability": device_versions(
                        readings.get(row["name"], {})
                    ).get("compute_capability", ""),
                    "driver": device_versions(readings.get(row["name"], {})).get(
                        "driver", ""
                    ),
                    "telemetry": readings.get(row["name"], {})
                    if state != "offline"
                    else {},
                    "version": row["version"],
                    "kind": row["kind"],
                    "state": state,
                    "note": row["paused"]
                    or (
                        "reserved for " + booked[row["name"]]
                        if row["name"] in booked
                        else ""
                    ),
                    "job": holders.get(row["name"], {}).get("id"),
                    "mine": row["name"] in lent,
                }
            )
        me = {
            "name": person["name"],
            "admin": bool(person["admin"]),
            "can_high": bool(person["can_high"]),
            "guaranteed": person["guaranteed"],
            "weight": person["weight"],
            "keys": []
            if person["agent"]
            else [
                {
                    "id": row["key_hash"][:12],
                    "label": row["label"],
                    "expires": row["expires"],
                    "last_used": row["last_used"],
                    "scope": row["scope"],
                    "agent": bool(row["agent"]),
                    "created": row["created"],
                }
                for row in self.all(
                    "select * from keys left join key_policy using(key_hash) where person=? order by created",
                    person["name"],
                )
            ],
            "agent": bool(person["agent"]),
            "scope": person["scope"],
            "prefix": "agents/" + person["key_hash"][:12]
            if person["scope"] == "isolated"
            else "",
            "used_bytes": self.used(person["name"]),
            "quota_bytes": PERSON_QUOTA,
        }
        people = [
            {
                "name": row["name"],
                "balance": round(balance.get(row["name"], 0), 1),
                "weight": row["weight"],
                "guaranteed": row["guaranteed"],
                "can_high": bool(row["can_high"]),
                "admin": bool(row["admin"]),
            }
            for row in self.all(
                "select * from people where disabled=0 and name not like 'probe-%' order by name"
            )
        ]
        return {
            "me": me,
            "machines": machines,
            "jobs": jobs,
            "people": people,
            "week": {"used": used, "lent": contributed},
        }


class Throttle:
    """Slows guessing of keys: a few failures a minute per address."""

    def __init__(self, limit: int = 20, window: float = 60) -> None:
        self.limit = limit
        self.window = window
        self.failures: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def blocked(self, address: str) -> bool:
        with self.lock:
            entries = self.failures.get(address)
            while entries and entries[0] < time.monotonic() - self.window:
                entries.popleft()
            return len(entries or ()) >= self.limit

    def fail(self, address: str) -> None:
        with self.lock:
            if len(self.failures) > 10000:
                self.failures.clear()
            self.failures[address].append(time.monotonic())


MODULES = (
    "agents",
    "app",
    "charts",
    "compare",
    "core",
    "font",
    "glyphs",
    "jobs",
    "machines",
    "members",
    "motion",
    "overview",
    "pool3d",
    "scroll",
    "setup",
    "shell",
    "storage",
    "submit",
    "tips",
    "transfer",
    "workflows",
)
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    **{
        f"/{name}.js": (f"{name}.js", "text/javascript; charset=utf-8")
        for name in MODULES
    },
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/icon.png": ("icon.png", "image/png"),
    "/setup.md": ("setup.md", "text/markdown; charset=utf-8"),
    "/skill.md": ("skill.md", "text/markdown; charset=utf-8"),
    "/agents.md": ("agents.md", "text/markdown; charset=utf-8"),
    "/gpu-pool.release.json": ("gpu-pool.release.json", "application/json"),
    "/gpu-pool.release.json.sig": ("gpu-pool.release.json.sig", "text/plain"),
    "/gpu-pool.release.pub": ("gpu-pool.release.pub", "text/plain"),
    "/gpu-pool": ("gpu_pool_cli.py", "text/x-python; charset=utf-8"),
}


def make_handler(hub: Hub, throttle: Throttle) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 120

        def log_message(self, format: str, *args: Any) -> None:
            """Requests are not logged: paths carry people's file names."""

        # --- plumbing

        def reply(
            self, status: int, data: bytes, kind: str = "application/json"
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; "
                "frame-ancestors 'none'",
            )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def json(self, value: Any, status: int = 200) -> None:
            self.reply(status, json.dumps(value).encode())

        def body(self, limit: int) -> bytes:
            length = self.headers.get("Content-Length", "0")
            if not length.isdecimal() or int(length) > limit:
                self.close_connection = True
                raise Refused(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request is too large"
                )
            return self.rfile.read(int(length))

        def object(self, limit: int = JSON_LIMIT) -> dict[str, Any]:
            try:
                value = json.loads(self.body(limit) or b"{}")
            except ValueError as error:
                raise bad("request is not JSON") from error
            if not isinstance(value, dict):
                raise bad("request must be a JSON object")
            return value

        def credential(self, prefix: str) -> str:
            scheme, _, value = self.headers.get("Authorization", "").partition(" ")
            return value if scheme == "Bearer" and value.startswith(prefix) else ""

        def refuse_key(self) -> Refused:
            throttle.fail(self.address)
            return Refused(HTTPStatus.UNAUTHORIZED, "unknown or revoked key")

        def need_person(self) -> Any:
            key = self.credential("gp_")
            person = hub.person(key) if key else None
            if not person:
                raise self.refuse_key()
            return person

        def need_admin(self) -> Any:
            person = self.need_person()
            if not person["admin"]:
                raise Refused(HTTPStatus.FORBIDDEN, "admins only")
            return person

        def need_human(self) -> Any:
            person = self.need_person()
            if person["agent"]:
                raise Refused(HTTPStatus.FORBIDDEN, "an agent key cannot do that")
            return person

        def need_machine(self) -> Any:
            key = self.credential("gm_")
            machine = hub.machine(key) if key else None
            if not machine:
                raise self.refuse_key()
            return machine

        # --- routes

        def handle_request(self) -> None:
            url = urlsplit(self.path)
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            # cloudflared is the only way in from outside and sets this header.
            self.address = self.headers.get("CF-Connecting-IP", self.client_address[0])
            try:
                if throttle.blocked(self.address):
                    self.close_connection = True
                    raise Refused(HTTPStatus.TOO_MANY_REQUESTS, "wait a minute")
                self.route(url.path, query)
            except Refused as error:
                # An unread body would be taken for the next request.
                self.close_connection = True
                self.json({"error": str(error)}, error.status)
            except ValueError:
                self.close_connection = True
                self.json({"error": "malformed request"}, HTTPStatus.BAD_REQUEST)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = handle_request

        def route(self, path: str, query: dict[str, str]) -> None:
            method = "GET" if self.command == "HEAD" else self.command
            parts = path.strip("/").split("/")
            if method == "GET" and path in PAGES:
                name, kind = PAGES[path]
                return self.reply(200, (APP / name).read_bytes(), kind)
            if path in ("/health", "/live"):
                hub.one("select 1")
                ok = path == "/live" or monitor.ready(hub)
                return self.json({"ok": ok}, 200 if ok else 503)
            if parts[0] != "api":
                raise Refused(HTTPStatus.NOT_FOUND, "not found")
            match (method, *parts[1:]):
                case ("POST", "join"):
                    code = self.object().get("code")
                    try:
                        return self.json(hub.join(str(code)))
                    except Refused:
                        throttle.fail(self.address)
                        raise
                case ("GET", "status"):
                    return self.json(hub.status(self.need_person()))
                case ("GET", "stats"):
                    self.need_person()
                    return self.json(stats.report(hub, query))
                case ("GET", "agents"):
                    return self.json(stats.agents(hub, self.need_person(), query))
                case ("GET", "schedule"):
                    return self.json(stats.schedule(hub, self.need_person(), query))
                case ("GET", "people", name, "stats"):
                    self.need_person()
                    return self.json(stats.person(hub, name, query))
                case ("GET", "machines", name, "sensors"):
                    self.need_person()
                    return self.json(capacity.sensors(hub, name, query))
                case ("GET", "machines", name, "stats"):
                    return self.json(
                        stats.machine(hub, self.need_person(), name, query)
                    )
                case ("GET", "queue"):
                    self.need_person()
                    return self.json(performance.forecast(hub))
                case (_, "schedules", *tail):
                    return self.json(
                        timed_jobs.route(
                            hub,
                            self.need_human(),
                            method,
                            tail,
                            self.object() if method == "POST" else {},
                        )
                    )
                case (_, "capacity", *tail):
                    return self.json(
                        capacity.route(
                            hub,
                            self.need_person(),
                            method,
                            tail,
                            self.object() if method == "POST" else {},
                        )
                    )
                case (_, "projects", *tail):
                    return self.json(
                        projects.route(
                            hub,
                            self.need_human(),
                            method,
                            tail,
                            self.object() if method in ("POST", "PATCH") else {},
                            PERSON_QUOTA,
                            TOTAL_QUOTA,
                        )
                    )
                case ("POST", "arrays"):
                    return self.json(
                        {"ids": hub.array(self.need_person(), self.object())}, 201
                    )
                case ("POST", "plan"):
                    return self.json(hub.preflight(self.need_person(), self.object()))
                case ("GET", "jobs", job, "attempts"):
                    row = hub.job(self.need_person(), job)
                    return self.json(
                        [
                            dict(r)
                            for r in hub.all(
                                "select a.*,d.backend,d.gpu,d.gpu_gib,d.driver,d.compute_capability,d.helper_version,d.image_id,d.image_digest,p.rate,u.gb_hours credits,u.lender "
                                "from attempts a left join attempt_devices d using(job,attempt) left join pricing p using(job,attempt) "
                                "left join usage u on u.job=a.job and u.ended=a.ended where a.job=? order by a.attempt",
                                job,
                            )
                        ]
                    )
                case ("POST", "jobs", job, "rerun"):
                    actor = self.need_person()
                    settings = hub.settings(hub.job(actor, job))
                    return self.json({"id": hub.submit(actor, settings)}, 201)
                case ("GET", "jobs", job, "settings"):
                    person = self.need_person()
                    settings = hub.settings(hub.job(person, job))
                    if person["agent"]:
                        # Values may be credentials the owner never gave the agent.
                        settings["hidden_env"] = sorted(settings.pop("env"))
                    return self.json(settings)
                case ("POST", "jobs"):
                    person = self.need_person()
                    return self.json({"id": hub.submit(person, self.object())}, 201)
                case ("GET", "jobs", job):
                    row = hub.job(self.need_person(), job)
                    keys = set(row.keys()) - {"avoid", "command", "env", "inputs"}
                    return self.json(
                        {key: row[key] for key in keys}
                        | hub.requirements(job)
                        | {
                            "delivery": hub.artifacts.delivery(row),
                            "agent": hub.sender(job),
                        }
                    )
                case ("DELETE", "jobs", job):
                    hub.cancel(self.need_person(), job)
                    return self.json({"ok": True})
                case ("GET", "jobs", job, "log"):
                    return self.log(hub.job(self.need_person(), job), query)
                case ("POST", "checkpoint"):
                    token = self.credential("gj_")
                    if not token or not hub.token_job(token):
                        raise self.refuse_key()
                    with hub.transfers:
                        hub.artifacts.publish(token, self.object(MANIFEST_LIMIT))
                    return self.json({"ok": True})
                case ("GET" | "POST", "jobs", job, "checkpoints"):
                    row = hub.job(self.need_person(), job)
                    if (
                        method == "POST"
                        and self.object().get("generation") != "previous"
                    ):
                        raise bad("select the previous checkpoint")
                    return self.json(hub.artifacts.checkpoints(row, method == "POST"))
                case (_, "files") | (_, "files", "content"):
                    return self.files(method, parts[-1] == "content", query)
                case ("POST", "machines"):
                    person = self.need_human()
                    return self.json(
                        hub.add_machine(person["name"], self.object()), 201
                    )
                case ("DELETE", "machines", name):
                    hub.remove_machine(self.need_human(), name)
                    return self.json({"ok": True})
                case ("POST", "keys"):
                    person = self.need_human()
                    options = self.object()
                    return self.json(
                        {
                            "key": hub.add_agent_key(
                                person,
                                options.get("label"),
                                options.get("scope", "personal"),
                                options.get("days", 90),
                            )
                        },
                        201,
                    )
                case ("DELETE", "keys", key):
                    hub.revoke_key(self.need_human(), key)
                    return self.json({"ok": True})
                case ("POST", "people"):
                    self.need_admin()
                    body = self.object()
                    name = str(body.pop("name", ""))
                    return self.json({"link": hub.invite(name, **body)}, 201)
                case ("PATCH", "people", name):
                    self.need_admin()
                    hub.update_person(name, self.object())
                    return self.json({"ok": True})
                case ("DELETE", "people", name):
                    if self.need_admin()["name"] == name:
                        raise bad("you cannot remove yourself")
                    hub.remove_person(name)
                    return self.json({"ok": True})
                case ("POST", "lease"):
                    return self.json(hub.lease(self.credential("gj_")))
                case ("POST", "machine", "poll"):
                    machine = self.need_machine()
                    wait = min(20.0, float(query.get("wait", "20")))
                    return self.json(
                        hub.poll(
                            machine["name"], self.object(), wait, machine["key_hash"]
                        )
                    )
                case ("POST", "machine", "jobs", job, action):
                    return self.report(self.need_machine(), job, action, query)
            raise Refused(HTTPStatus.NOT_FOUND, "not found")

        def log(self, row: Any, query: dict[str, str]) -> None:
            offset = query.get("offset", "0")
            if not offset.isdecimal():
                raise bad("offset must be a number")
            path = hub.log_path(row["id"])
            data = b""
            if path.exists():
                with path.open("rb") as file:
                    file.seek(int(offset))
                    data = file.read(1024**2)
            self.json(
                {
                    "text": data.decode(errors="replace"),
                    "offset": int(offset) + len(data),
                    "state": row["state"],
                    "exit_code": row["exit_code"],
                    "delivery": hub.artifacts.delivery(row),
                    "reason": hub.waiting_note(row),
                    "machine": row["machine"],
                    "attempt": row["attempt"],
                }
            )

        def report(
            self, machine: Any, job: str, action: str, query: dict[str, str]
        ) -> None:
            attempt = query.get("attempt", "")
            row = hub.one(
                "select * from jobs where id=? and machine=? and attempt=? and "
                "state in ('starting', 'running')",
                job,
                machine["name"],
                int(attempt) if attempt.isdecimal() else -1,
            )
            if not row or machine["last_seen"] <= hub.clock() - LOST_AFTER:
                raise Refused(HTTPStatus.GONE, "that attempt is over")
            if action == "log":
                offset = query.get("offset", "")
                data = self.body(CHUNK_LIMIT)
                at = int(offset) if offset.isdecimal() else None
                return self.json({"size": hub.write_log(job, at, data)})
            body = self.object()
            if action == "running":
                hub.running(
                    job, row["attempt"], body.get("image_id"), body.get("image_digest")
                )
            elif action == "finish":
                code = body.get("exit_code")
                hub.finish(
                    job,
                    row["attempt"],
                    code if isinstance(code, int) else None,
                    interrupted=body.get("interrupted") is True,
                    reason=str(body.get("reason", "")),
                    start_failed=body.get("start_failed") is True,
                )
            else:
                raise Refused(HTTPStatus.NOT_FOUND, "not found")
            self.json({"ok": True})

        def files(self, method: str, content: bool, query: dict[str, str]) -> None:
            path = query.get("path", "")
            token = self.credential("gj_")
            input_job = None
            if token:
                # A machine running someone's Job sees that Job's inputs and
                # folder, and writes only the folder.
                row = hub.token_job(token)
                if not row:
                    raise self.refuse_key()
                person = row["owner"]
                folder = PurePosixPath("jobs", row["id"])
                target = clean_path(path)
                if not target.is_relative_to(folder):
                    input_job = row
                readable = [folder, *map(PurePosixPath, json.loads(row["inputs"]))]
                allowed = [folder] if method != "GET" else readable
                if not any(target.is_relative_to(item) for item in allowed):
                    raise Refused(HTTPStatus.FORBIDDEN, "outside this Job's files")
            else:
                actor = self.need_person()
                hub.authorize_path(actor, path)
                person = actor["name"]
            match (method, content):
                case ("GET", False):
                    with hub.lock:
                        if input_job is not None:
                            hub.artifacts.check_inputs(
                                person, input_job["id"], json.loads(input_job["inputs"])
                            )
                        files = hub.list_files(person, path)
                    return self.json(files)
                case ("GET", True):
                    with hub.lock:
                        if input_job is not None:
                            hub.artifacts.check_inputs(
                                person, input_job["id"], json.loads(input_job["inputs"])
                            )
                        item = hub.one(
                            "select blob from entries where person=? and path=? and generation=''",
                            person,
                            str(clean_path(path)),
                        )
                        if not item:
                            raise Refused(HTTPStatus.NOT_FOUND, "no such file")
                        file = (hub.data / item["blob"]).open("rb")
                    return self.send_file(file)
                case ("PUT", True):
                    with hub.transfers:
                        hub.write_file(
                            person, path, query, self.body(CHUNK_LIMIT), token
                        )
                case ("DELETE", False):
                    if token:
                        raise Refused(
                            HTTPStatus.FORBIDDEN,
                            "publish a checkpoint to remove results",
                        )
                    hub.delete_files(person, path)
                case _:
                    raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "not supported")
            self.json({"ok": True})

        def send_file(self, file: Any) -> None:
            with file:
                self.send_response(200)
                size = os.fstat(file.fileno()).st_size
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", "attachment")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                if self.command != "HEAD":
                    shutil.copyfileobj(file, self.wfile, 1024**2)

    return Handler


def schedule_forever(hub: Hub) -> None:
    tidied = 0.0
    checked = 0.0
    while True:
        try:
            hub.schedule()
            timed_jobs.tick(hub)
            capacity.sample(hub, hub.clock(), OFFLINE_AFTER)
            hub.last_schedule = time.monotonic()
            if hub.last_reconcile is not None and time.monotonic() - checked > 60:
                checked = time.monotonic()
                performance.tick(hub)
            if time.monotonic() - tidied > 3600:
                hub.tidy()
                tidied = time.monotonic()
        except Exception as error:  # noqa: BLE001 - keep scheduling
            print(f"schedule: {error!r}", file=sys.stderr, flush=True)
        time.sleep(2)


def serve() -> None:
    hub = Hub(DATA)
    nodes = json.loads(os.environ.get("CLUSTER_MACHINES", "[]"))
    if nodes:
        import cluster

        hub.last_reconcile = time.monotonic()
        threading.Thread(
            target=monitor.serve, args=(hub, TOTAL_QUOTA), daemon=True
        ).start()
        hub.set_cluster_machines(nodes)
        threading.Thread(target=cluster.Cluster(hub).run, daemon=True).start()
    threading.Thread(target=schedule_forever, args=(hub,), daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(hub, Throttle()))
    server.daemon_threads = True
    print(f"listening on {PORT}", flush=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with server:
        server.serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("serve")
    invite = commands.add_parser("invite")
    invite.add_argument("name")
    invite.add_argument("--admin", action="store_true")
    args = parser.parse_args()
    if args.action == "serve":
        serve()
        return 0
    settings = {"admin": True, "can_high": True} if args.admin else {}
    print(Hub(DATA).invite(args.name, **settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

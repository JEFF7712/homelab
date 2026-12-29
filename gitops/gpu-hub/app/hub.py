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

import monitor
import scheduler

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
create table if not exists usage (
  person text not null, lender text not null, job text not null,
  gb_hours real not null, ended real not null);
"""


class Refused(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def bad(message: str) -> Refused:
    return Refused(HTTPStatus.BAD_REQUEST, message)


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


def clean_path(value: str) -> PurePosixPath:
    """A path inside a person's folder. The hub alone writes there and never
    creates links, so checking the text is enough."""
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or ".." in path.parts
        or len(value) > 1000
        or any(ord(character) < 32 for character in value)
        or any(len(part.encode()) > 200 for part in path.parts)
    ):
        raise bad(f"bad path {value[:80]!r}")
    return path


def number(body: dict[str, Any], key: str, default: float, low: float, high: float):
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise bad(f"{key} must be a number")
    if not low <= value <= high:
        raise bad(f"{key} must be between {low:g} and {high:g}")
    return value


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
        self.db.execute(
            "insert or ignore into meta values ('secret', ?)", (secrets.token_hex(32),)
        )
        self.secret = self.one("select value from meta where key='secret'")["value"]
        self.sizes: dict[str, int] = {}
        self.last_schedule = time.monotonic()
        self.last_reconcile: float | None = None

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
                db.execute(
                    "insert into machines (name, owner, kind, gpu, gpu_gib, created) "
                    "values (:name, :owner, 'cluster', :gpu, :gpu_gib, :now) "
                    "on conflict (name) do update set owner=excluded.owner, "
                    "kind='cluster', key_hash=null, gpu=excluded.gpu, "
                    "gpu_gib=excluded.gpu_gib",
                    {**item, "now": self.clock()},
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
        return job

    def job(self, person: Any, job: str) -> Any:
        row = self.one("select * from jobs where id=? and owner=?", job, person["name"])
        if not row or not self.allowed_job(person, job):
            raise Refused(HTTPStatus.NOT_FOUND, "no such Job of yours")
        return row

    def machines(self, now: float) -> list[scheduler.Machine]:
        return [
            scheduler.Machine(
                name=row["name"],
                owner=row["owner"],
                gpu_gib=row["gpu_gib"],
                memory_gib=row["memory_gib"],
                online=row["last_seen"] > now - OFFLINE_AFTER,
                paused=bool(row["paused"]),
                accepts=(
                    frozenset(json.loads(row["accepts"])) if row["accepts"] else None
                ),
                outside_rank=row["outside"],
            )
            for row in self.all("select * from machines")
        ]

    def preflight(self, person: Any, body: dict[str, Any]) -> dict[str, Any]:
        priority = body.get("priority", "normal")
        if (
            not isinstance(priority, str)
            or priority not in scheduler.PRIORITIES
            or (priority == "high" and not person["can_high"])
        ):
            raise bad("unsupported priority")
        candidate = scheduler.Job(
            "preview",
            person["name"],
            priority,
            self.clock(),
            int(number(body, "gpu_gib", 0, 0, 1024)),
            number(body, "memory_gib", 2, 0.25, 512),
        )
        return {
            "machines": self.fit_report(candidate, body.get("machine")),
            "queued": self.one("select count(*) n from jobs where state='queued'")["n"],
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
                    "memory_gib": m.memory_gib,
                    "eligible": not why,
                    "reason": why,
                    "interrupts": not why
                    and (holder is not None or m.outside_rank is not None),
                }
            )
        return report

    def waiting_note(self, row: Any) -> str:
        if row["state"] != "queued":
            return row["reason"] or row["stopping"]
        opt = self.one("select depends,target from job_options where job=?", row["id"])
        if opt and opt["depends"]:
            return "waiting for " + opt["depends"]
        avoid = {
            m: until
            for m, until in json.loads(row["avoid"]).items()
            if until > self.clock()
        }
        candidate = scheduler.Job(
            row["id"],
            row["owner"],
            row["priority"],
            row["created"],
            row["gpu_gib"],
            row["memory_gib"],
            avoid=frozenset(avoid),
        )
        report = self.fit_report(candidate, opt and opt["target"])
        if any(m["eligible"] for m in report):
            return row["reason"]
        notes = []
        for m in report:
            why = m["reason"]
            if why == "retry cooldown":
                why += f" ({int(avoid[m['name']] - self.clock())}s)"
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

    def running(self, job: str, attempt: int) -> None:
        with self.change() as db:
            db.execute(
                "update jobs set state='running', running_at=? "
                "where id=? and attempt=? and state='starting'",
                (self.clock(), job, attempt),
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
                hours = max(0, now - row["running_at"]) / 3600
                db.execute(
                    "insert into usage values (?, ?, ?, ?, ?)",
                    (
                        row["owner"],
                        card["owner"],
                        row["id"],
                        hours * card["gpu_gib"],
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
            db.execute(
                "update job_options set depends=null where depends in (select id from jobs where state='done')"
            )
            db.execute(
                "delete from machines where kind='retiring' and not exists "
                "(select 1 from jobs where jobs.machine=machines.name "
                "and state in ('starting','running'))"
            )
            machines = self.machines(now)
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
                    target=row["target"],
                    avoid=frozenset(
                        name
                        for name, until in json.loads(row["avoid"]).items()
                        if until > now
                    ),
                )
                for row in self.all(
                    "select j.*,o.prefer_idle,o.target from jobs j left join job_options o on j.id=o.job where o.depends is null and state in "
                    "('queued', 'starting', 'running')"
                )
            ]
            plan = scheduler.plan(people, machines, jobs, self.balances())
            for job, machine, level in plan.start:
                db.execute(
                    "update jobs set state='starting', machine=?, assigned=?, "
                    "level=?, reason='' where id=? and state='queued'",
                    (machine, now, level, job),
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
                (now - row["running_at"]) / 3600 * row["card"],
                now,
            )
            for row in self.all(
                "select jobs.owner, machines.owner as lender, running_at, "
                "machines.gpu_gib as card from jobs join machines on "
                "machines.name=jobs.machine where state='running'"
            )
        ]
        return usage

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
        # Uploads that were never finished.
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
            "command": json.loads(row["command"]),
            "env": json.loads(row["env"]),
            "inputs": json.loads(row["inputs"]),
            "token": self.job_token(row["id"], row["attempt"]),
        }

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
                "version=? where name=?",
                (
                    self.clock(),
                    str(body.get("paused", ""))[:80],
                    number(body, "memory_gib", 0, 0, 4096),
                    json.dumps([str(name) for name in accepts][:100])
                    if isinstance(accepts, list)
                    else None,
                    str(body.get("version", ""))[:20],
                    machine,
                ),
            )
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

    def home(self, person: str) -> Path:
        return self.data / "files" / person

    def used(self, person: str) -> int:
        if person not in self.sizes:
            home = self.home(person)
            self.sizes[person] = sum(
                (Path(folder) / name).stat().st_size
                for folder, _, names in os.walk(home)
                for name in names
            )
        return self.sizes[person]

    def list_files(self, person: str, path: str) -> list[dict[str, Any]]:
        home = self.home(person)
        target = home / clean_path(path)
        if target.is_file():
            found = [target]
        else:
            found = [
                Path(folder) / name
                for folder, _, names in os.walk(target)
                for name in names
            ]
        result = []
        for item in found:
            with contextlib.suppress(FileNotFoundError):
                status = item.stat()
                result.append(
                    {
                        "path": item.relative_to(home).as_posix(),
                        "size": status.st_size,
                        "mtime": status.st_mtime,
                        "mode": status.st_mode & 0o777,
                    }
                )
        return sorted(result, key=lambda item: item["path"])

    def write_file(
        self, person: str, path: str, query: dict[str, str], data: bytes
    ) -> None:
        """One chunk of an upload. The file appears when the last one arrives."""
        relative = clean_path(path)
        if not relative.parts:
            raise bad("name a file")
        try:
            offset, total = int(query.get("offset", 0)), int(query["total"])
            mtime, mode = float(query.get("mtime", 0)), int(query.get("mode", "420"))
        except (KeyError, ValueError) as error:
            raise bad("offset, total, mtime and mode must be numbers") from error
        if offset < 0 or total < 0 or offset + len(data) > total:
            raise bad("chunk outside the file")
        target = self.home(person) / relative
        old = target.stat().st_size if target.is_file() else 0
        with self.lock:
            people = [row["name"] for row in self.all("select name from people")]
            if self.used(person) - old + total > PERSON_QUOTA:
                raise Refused(
                    HTTPStatus.INSUFFICIENT_STORAGE,
                    f"over your {PERSON_QUOTA // GIB} GB; delete files with rm",
                )
            if sum(self.used(name) for name in people) - old + total > TOTAL_QUOTA:
                raise Refused(HTTPStatus.INSUFFICIENT_STORAGE, "the hub is full")
        parts = self.data / "parts"
        parts.mkdir(exist_ok=True)
        upload = f"{person}/{relative}/{total}/{mtime}/{query.get('upload', '')}"
        part = parts / digest(upload)
        with part.open("r+b" if offset and part.exists() else "wb") as file:
            if offset and file.seek(0, os.SEEK_END) < offset:
                raise Refused(HTTPStatus.CONFLICT, "missing an earlier chunk")
            file.seek(offset)
            file.write(data)
        if offset + len(data) < total:
            return
        os.utime(part, (mtime, mtime))
        part.chmod(0o600 | (mode & 0o155))
        with self.lock:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                part.replace(target)
            except OSError as error:
                raise bad(f"{relative} clashes with an existing file") from error
            self.sizes[person] = self.used(person) - old + total

    def delete_files(self, person: str, path: str) -> None:
        relative = clean_path(path)
        if not relative.parts:
            raise bad("name a file or folder")
        target = self.home(person) / relative
        with self.lock:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
            self.sizes.pop(person, None)

    # --- what the website and `status` show

    def status(self, person: Any) -> dict[str, Any]:
        now = self.clock()
        usage = self.usage(now)
        balance = scheduler.balances(self.people(), usage, now)
        used: dict[str, float] = {}
        contributed: dict[str, float] = {}
        for item in usage:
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
            # A lender may know what runs on their PC; others only that it does.
            if job["mine"] or (row["machine"] in lent and not person["agent"]):
                job["image"] = row["image"]
                job["command"] = json.loads(row["command"])
                job["reason"] = self.waiting_note(row)
            jobs.append(job)
        holders = {job["machine"]: job for job in jobs if job["state"] in ACTIVE}
        machines = []
        for row in self.all("select * from machines order by gpu_gib desc, name"):
            if row["last_seen"] <= now - OFFLINE_AFTER:
                state = "offline"
            elif row["paused"]:
                state = "paused"
            elif row["name"] in holders:
                state = "busy"
            elif row["outside"] is not None:
                state = "in use by the lab"
            else:
                state = "free"
            machines.append(
                {
                    "name": row["name"],
                    "owner": row["owner"],
                    "gpu": row["gpu"],
                    "gpu_gib": row["gpu_gib"],
                    "memory_gib": row["memory_gib"],
                    "last_seen": row["last_seen"],
                    "version": row["version"],
                    "kind": row["kind"],
                    "state": state,
                    "note": row["paused"],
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
            for row in self.all("select * from people where disabled=0 order by name")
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


PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/agents.md": ("agents.md", "text/markdown; charset=utf-8"),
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
                "connect-src 'self'; base-uri 'none'; form-action 'none'; "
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

        def object(self) -> dict[str, Any]:
            try:
                value = json.loads(self.body(JSON_LIMIT) or b"{}")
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
                                "select * from attempts where job=? order by attempt",
                                job,
                            )
                        ]
                    )
                case ("POST", "jobs", job, "rerun"):
                    actor = self.need_person()
                    row = hub.job(actor, job)
                    spec = hub.spec(row)
                    return self.json(
                        {
                            "id": hub.submit(
                                actor, {**spec, "priority": row["priority"]}
                            )
                        },
                        201,
                    )
                case ("POST", "jobs"):
                    person = self.need_person()
                    return self.json({"id": hub.submit(person, self.object())}, 201)
                case ("GET", "jobs", job):
                    row = hub.job(self.need_person(), job)
                    keys = set(row.keys()) - {"avoid", "command", "env", "inputs"}
                    return self.json({key: row[key] for key in keys})
                case ("DELETE", "jobs", job):
                    hub.cancel(self.need_person(), job)
                    return self.json({"ok": True})
                case ("GET", "jobs", job, "log"):
                    return self.log(hub.job(self.need_person(), job), query)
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
                hub.running(job, row["attempt"])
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
            if token:
                # A machine running someone's Job sees that Job's inputs and
                # folder, and writes only the folder.
                row = hub.token_job(token)
                if not row:
                    raise self.refuse_key()
                person = row["owner"]
                folder = PurePosixPath("jobs", row["id"])
                target = clean_path(path)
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
                    return self.json(hub.list_files(person, path))
                case ("GET", True):
                    return self.send_file(hub.home(person) / clean_path(path))
                case ("PUT", True):
                    hub.write_file(person, path, query, self.body(CHUNK_LIMIT))
                case ("DELETE", False):
                    hub.delete_files(person, path)
                case _:
                    raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "not supported")
            self.json({"ok": True})

        def send_file(self, path: Path) -> None:
            try:
                file = path.open("rb")
            except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as error:
                raise Refused(HTTPStatus.NOT_FOUND, "no such file") from error
            with file:
                self.send_response(200)
                size = os.fstat(file.fileno()).st_size
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", "attachment")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                if self.command != "HEAD":
                    shutil.copyfileobj(file, self.wfile, 1024**2)

    return Handler


def schedule_forever(hub: Hub) -> None:
    tidied = 0.0
    while True:
        try:
            hub.schedule()
            hub.last_schedule = time.monotonic()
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

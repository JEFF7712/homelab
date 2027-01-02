"""Idle-only cluster health checks and attempt-time benchmark rates."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

import gpu_pool_cli
import scheduler

if TYPE_CHECKING:
    from hub import Hub

PROBE = "probe-health"
SCHEMA = """
create table if not exists benchmarks(machine text primary key,gflops real,measured real);
create table if not exists health_checks(machine text primary key,job text,submitted real,passed real,state text);
create table if not exists pricing(job text, attempt integer, machine text, rate real, primary key(job,attempt));
create table if not exists fastest(job text primary key);
create trigger if not exists clear_settings after delete on jobs begin
delete from pricing where job=old.id;
delete from fastest where job=old.id;
end;
create trigger if not exists clear_performance after delete on machines begin
delete from benchmarks where machine=old.name;
delete from health_checks where machine=old.name;
end;
"""


def score(db: sqlite3.Connection, machine: str, report: Any, now: float) -> bool:
    if not isinstance(report, dict) or report.get("kind") != "sgemm-2048-v1":
        return False
    value = report.get("gflops")
    measured = report.get("measured_at")
    if (
        not isinstance(value, (float, int))
        or isinstance(value, bool)
        or not 0 < value <= 2_000_000
        or not isinstance(measured, (float, int))
        or isinstance(measured, bool)
        or not now - 30 * 86400 <= measured <= now + 300
    ):
        return False
    db.execute(
        "insert into benchmarks values(?,?,?) on conflict(machine) do update set gflops=excluded.gflops,measured=excluded.measured where excluded.measured>measured",
        (machine, value, measured),
    )
    return True


def rate(gib: int, speed: float) -> float:
    # Preserve legacy rates on unmeasured devices. Limit the influence of
    # individual runs and self-reported data on the shared queue.
    if not speed:
        return float(gib)
    return round(max(gib / 2, min(gib * 2, speed / 500)), 3)


def estimate(hub: Hub, machines: list[dict[str, Any]], queued: int) -> int | None:
    """Recent typical runtimes, including the next wave of queued work."""
    waits = []
    now = hub.clock()
    for card in machines:
        if not card["eligible"] and card["reason"] not in (
            "busy with equal or higher priority",
            "finishing previous job",
        ):
            continue
        if card["eligible"] and queued == 0:
            return 0
        typical = hub.one(
            "select avg(ended-started) seconds from attempts a join jobs j on j.id=a.job where a.machine=? and a.outcome='done' and j.owner not like 'probe-%' and a.ended>?",
            card["name"],
            now - 7 * 86400,
        )["seconds"]
        if not typical:
            continue
        waits.append((0 if card["eligible"] else typical / 2, typical))
    if not waits:
        return None
    for _ in range(queued):
        i = min(range(len(waits)), key=lambda n: waits[n][0])
        start, period = waits[i]
        waits[i] = (start + period, period)
    return round(min(waits)[0])


BUSY = ("busy with equal or higher priority", "finishing previous job")


def forecast(hub: Hub) -> list[dict[str, Any]]:
    """Who is next, when, and why not yet, from how long recent Jobs ran.

    An estimate: it follows priority, guarantees and balance as the scheduler
    does, but cannot know how long a Job will run or who submits next.
    """
    now = hub.clock()
    recent = hub.all(
        "select a.machine, avg(a.ended-a.started) seconds, count(*) n from attempts a "
        "join jobs j on j.id=a.job where a.outcome='done' and j.owner not like 'probe-%' "
        "and a.ended>? group by a.machine",
        now - 7 * 86400,
    )
    runs = sum(r["n"] for r in recent)
    usual = sum(r["seconds"] * r["n"] for r in recent) / runs if runs else None
    typical = {r["machine"]: r["seconds"] for r in recent}
    people = {p.name: p for p in hub.people()}
    balance = scheduler.balances(people.values(), hub.usage(now), now)
    lenders = {m.name: m.owner for m in hub.machines(now)}
    free: dict[str, float] = {}
    taken: set[str] = set()
    borrowed: dict[str, int] = {}
    for row in hub.all("select * from jobs where state in ('starting','running')"):
        seconds = typical.get(row["machine"], usual)
        if lenders.get(row["machine"]) != row["owner"]:
            borrowed[row["owner"]] = borrowed.get(row["owner"], 0) + 1
        if seconds is None:
            continue
        age = now - (row["running_at"] or now)
        left = seconds - age if age < seconds else seconds / 2
        free[row["machine"]] = max(0, min(left, row["max_hours"] * 3600 - age))

    def turn(row: Any) -> tuple[float, ...]:
        rank = scheduler.PRIORITIES[row["priority"]]
        owner = people.get(row["owner"])
        if not owner or borrowed.get(row["owner"], 0) >= owner.guaranteed:
            rank = 0
        return -rank, balance.get(row["owner"], 0), row["created"]

    result = []
    queued = hub.all(
        "select j.*, o.depends, o.target from jobs j left join job_options o on o.job=j.id "
        "where j.state='queued'"
    )
    for place, row in enumerate(sorted(queued, key=turn), 1):
        entry = {"job": row["id"], "place": place, "fits": 0, "starts_in": None}
        result.append(entry)
        if row["depends"]:
            entry["waits_for"] = "job"
            continue
        report = hub.fit_report(hub.candidate(row), row["target"])
        open_to = [m for m in report if m["eligible"] or m["reason"] in BUSY]
        entry["fits"] = len(open_to)
        if not open_to:
            entry["waits_for"] = "machine"
            continue
        ready = [m["name"] for m in open_to if m["eligible"] and m["name"] not in taken]
        if ready:
            # Jobs further back see this card as gone.
            taken.add(ready[0])
        entry["waits_for"] = "turn" if ready else "card"
        starts = {
            m["name"]: 0 if m["name"] in ready else free.get(m["name"]) for m in open_to
        }
        known = {name: at for name, at in starts.items() if at is not None}
        if not known:
            continue
        name = min(known, key=lambda item: known[item])
        entry["starts_in"] = round(known[name])
        length = typical.get(name, usual)
        if length is not None:
            free[name] = known[name] + min(length, row["max_hours"] * 3600)
    return result


def tick(hub: Hub) -> None:
    """At most one small daily test at a time, only on idle lab servers."""
    now = hub.clock()
    with hub.change() as db:
        for check in hub.all("select * from health_checks where state='pending'"):
            job = hub.one("select * from jobs where id=?", check["job"])
            if job and job["state"] in ("starting", "running", "queued"):
                if now - check["submitted"] > 900 or job["attempt"] > 1:
                    hub._cancel(db, job["id"])
                return
            ok = False
            if job and job["state"] == "done" and hub.artifacts.final(job):
                entry = hub.one(
                    "select blob,size from entries where person=? and path=? and generation=''",
                    PROBE,
                    "jobs/" + job["id"] + "/measurement.json",
                )
                if entry and entry["size"] <= 1024:
                    try:
                        body = json.loads((hub.data / entry["blob"]).read_bytes())
                        ok = score(db, check["machine"], body, now)
                    except (ValueError, OSError):
                        pass
            db.execute(
                "update health_checks set state=?,passed=case when ? then ? else passed end where machine=?",
                ("ok" if ok else "failed", ok, now, check["machine"]),
            )
        if hub.one("select 1 from jobs where state in ('queued','starting','running')"):
            return
        for card in hub.machines(now):
            if (
                card.profile != "server"
                or not card.online
                or card.paused
                or card.reserved_for
                or card.outside_rank is not None
                or card.memory_gib < 1
                or not hub.one(
                    "select 1 from machines where name=? and kind='cluster'", card.name
                )
            ):
                continue
            if hub.one(
                "select 1 from health_checks where machine=? and submitted>?",
                card.name,
                now - 86400,
            ):
                continue
            if hub.one(
                "select 1 from reservations where machine=? and starts<=? and ends>?",
                card.name,
                now + 900,
                now,
            ):
                continue
            command = (
                "import contextlib,os\nwith open(os.path.join(os.environ['JOB_DIR'],'measurement.json'),'w') as f,contextlib.redirect_stdout(f):\n"
                + "".join(
                    "    " + line + "\n"
                    for line in gpu_pool_cli.BENCHMARK_CODE.splitlines()
                )
            )
            actor = {"name": PROBE, "key_hash": "", "admin": False, "can_high": False}
            job_id = hub.submit(
                actor,
                {
                    "machine": card.name,
                    "image": gpu_pool_cli.BENCHMARK_IMAGE,
                    "command": ["python3", "-c", command],
                    "priority": "low",
                    "memory_gib": 1,
                    "cpus": 1,
                    "max_hours": 0.05,
                },
                db,
            )
            db.execute(
                "insert into health_checks values(?,?,?,null,'pending') on conflict(machine) do update set job=excluded.job,submitted=excluded.submitted,state='pending'",
                (card.name, job_id, now),
            )
            break

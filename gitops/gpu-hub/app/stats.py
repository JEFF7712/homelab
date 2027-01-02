"""Who used and lent how much, measured from the same records as the credits."""

from __future__ import annotations

from collections import defaultdict
from http import HTTPStatus
from statistics import median
from typing import TYPE_CHECKING, Any

from gpu_artifacts import Refused, bad

if TYPE_CHECKING:
    from hub import Hub

# Window in hours, and how many bars its trend has.
WINDOWS = {24: 24, 168: 7, 720: 30}
SAMPLES_KEPT_HOURS = 168
SCHEDULE_HOURS = (6, 24, 168)
SCHEDULE_RUNS = 3000
MACHINE_RUNS = 600
# Upper ends, in seconds, of the job lengths a machine's page counts.
LENGTHS = (60, 600, 3600, 6 * 3600)
USAGE = """
select u.person, u.lender, u.job, u.gb_hours, u.ended, a.started, a.outcome, a.machine,
 coalesce(d.gpu, m.gpu) gpu,
 p.rate, coalesce(d.gpu_gib, m.gpu_gib) gib, b.gflops
from usage u
left join attempts a on a.job=u.job and a.ended=u.ended
left join pricing p on p.job=a.job and p.attempt=a.attempt
left join attempt_devices d on d.job=a.job and d.attempt=a.attempt
left join machines m on m.name=a.machine
left join benchmarks b on b.machine=a.machine
where u.ended>?
"""
RUNNING = """
select j.owner person, m.owner lender, j.id job, j.running_at started, v.started sent,
 m.name machine, m.gpu,
 m.gpu_gib gib, coalesce(p.rate, m.gpu_gib) rate, b.gflops
from jobs j join machines m on m.name=j.machine
left join pricing p on p.job=j.id and p.attempt=j.attempt
left join deliveries v on v.job=j.id and v.attempt=j.attempt
left join benchmarks b on b.machine=m.name
where j.state='running' and j.running_at is not null
"""


class Tally:
    def __init__(self, buckets: int) -> None:
        self.hours = self.vram = self.pflop = self.credits = 0.0
        self.jobs: set[str] = set()
        self.others: set[str] = set()
        self.trend = [0.0] * buckets

    def add(self, run: dict[str, Any], other: str, first: float, width: float) -> None:
        hours = (run["end"] - run["start"]) / 3600
        self.hours += hours
        self.vram += hours * (run["gib"] or 0)
        # A card's measured speed times the time it was held.
        self.pflop += hours * 3600 * (run["gflops"] or 0) / 1e6
        self.credits += hours * run["rate"]
        self.jobs.add(run["job"])
        self.others.add(other)
        for i in range(len(self.trend)):
            low = max(run["start"], first + i * width)
            high = min(run["end"], first + (i + 1) * width)
            self.trend[i] += max(0, high - low) / 3600

    def report(self) -> dict[str, Any]:
        return {
            "gpu_hours": round(self.hours, 2),
            "vram_gb_hours": round(self.vram, 1),
            "pflop": round(self.pflop, 4),
            "credits": round(self.credits, 2),
            "jobs": len(self.jobs),
            "people": len(self.others),
            "trend": [round(value, 2) for value in self.trend],
        }


def runs(hub: Hub, now: float, first: float) -> list[dict[str, Any]]:
    """Every stretch of GPU time in the window, cut to fit it."""
    found = []
    for row in hub.all(USAGE, first):
        if row["rate"]:
            hours = row["gb_hours"] / row["rate"]
        elif row["started"]:
            hours = (row["ended"] - row["started"]) / 3600
        else:
            continue
        start = row["started"] or row["ended"] - hours * 3600
        rate = row["rate"] or row["gb_hours"] / max(hours, 1e-9)
        found.append(
            {**dict(row), "rate": rate, "start": start, "end": start + hours * 3600}
        )
    for row in hub.all(RUNNING):
        end = min(now, row["sent"] or now)
        found.append({**dict(row), "start": row["started"], "end": end})
    cut = ({**run, "start": max(run["start"], first)} for run in found)
    return [run for run in cut if run["end"] > run["start"]]


def report(hub: Hub, query: dict[str, str]) -> dict[str, Any]:
    window = query.get("hours", "168")
    if window not in map(str, WINDOWS):
        raise bad("hours must be 24, 168 or 720")
    hours = int(window)
    now = hub.clock()
    first, buckets = now - hours * 3600, WINDOWS[hours]
    width = hours * 3600 / buckets
    members = {p.name for p in hub.people() if not p.name.startswith("probe-")}
    used = {name: Tally(buckets) for name in members}
    lent = {name: Tally(buckets) for name in members}
    pool = Tally(buckets)
    for run in runs(hub, now, first):
        person, lender = run["person"], run["lender"]
        if person not in members or lender not in members:
            continue
        pool.add(run, person, first, width)
        used[person].add(run, lender, first, width)
        if person != lender:
            lent[lender].add(run, person, first, width)

    waits: dict[str, list[float]] = {name: [] for name in members}
    for row in hub.all(
        "select j.owner, a.assigned-j.created wait from attempts a join jobs j on j.id=a.job "
        "where a.attempt=1 and a.assigned>? union all "
        "select owner, assigned-created from jobs where attempt=1 and assigned>? "
        "and state in ('starting','running')",
        first,
        first,
    ):
        if row["owner"] in members:
            waits[row["owner"]].append(max(0, row["wait"]))
    every = [wait for some in waits.values() for wait in some]
    ended = {"done": 0, "failed": 0}
    for row in hub.all(
        "select u.person, a.outcome from attempts a join usage u on u.job=a.job and u.ended=a.ended "
        "where a.ended>? and a.outcome in ('done','failed')",
        first,
    ):
        if row["person"] in members:
            ended[row["outcome"]] += 1
    cards = (
        hub.one(
            "select sum(busy) busy, sum(online) online, sum(watts)*300/3600000 kwh "
            "from capacity_history where bucket>?",
            int(first // 300),
        )
        if hours <= SAMPLES_KEPT_HOURS
        else None
    )
    return {
        "hours": hours,
        "first": first,
        "bucket_seconds": width,
        "pool": {
            **pool.report(),
            **ended,
            "wait_seconds": round(median(every)) if every else None,
            "busy_pct": round(100 * cards["busy"] / cards["online"], 1)
            if cards and cards["online"]
            else None,
            "kwh": round(cards["kwh"], 2)
            if cards and cards["kwh"] is not None
            else None,
        },
        "people": [
            {
                "name": name,
                "used": used[name].report(),
                "lent": lent[name].report(),
                "wait_seconds": round(median(waits[name])) if waits[name] else None,
            }
            for name in sorted(members)
        ],
    }


def split(
    found: list[dict[str, Any]], key: str, other: str, first: float
) -> list[dict[str, Any]]:
    """The same GPU time, divided by machine or by person, largest first."""
    parts: dict[str, Tally] = defaultdict(lambda: Tally(0))
    latest: dict[str, dict[str, Any]] = {}
    for run in found:
        if run[key]:
            parts[run[key]].add(run, run[other], first, 1)
            latest[run[key]] = run
    return sorted(
        (
            {
                "name": name,
                "gpu": latest[name]["gpu"] if key == "machine" else None,
                "owner": latest[name]["lender"] if key == "machine" else None,
                **{
                    field: value
                    for field, value in tally.report().items()
                    if field != "trend"
                },
            }
            for name, tally in parts.items()
        ),
        key=lambda part: -part["gpu_hours"],
    )


def person(hub: Hub, name: str, query: dict[str, str]) -> dict[str, Any]:
    everyone = report(hub, query)
    entry = next((p for p in everyone["people"] if p["name"] == name), None)
    if not entry:
        raise Refused(HTTPStatus.NOT_FOUND, "no such member")
    first = everyone["first"]
    members = {p["name"] for p in everyone["people"]}
    found = [
        run
        for run in runs(hub, hub.clock(), first)
        if run["person"] in members and run["lender"] in members
    ]
    used = [run for run in found if run["person"] == name]
    lent = [run for run in found if run["lender"] == name and run["person"] != name]
    ended = [run["outcome"] for run in used if run.get("outcome")]
    return {
        **{key: everyone[key] for key in ("hours", "first", "bucket_seconds")},
        **entry,
        "done": ended.count("done"),
        "failed": ended.count("failed"),
        "used_machines": split(used, "machine", "person", first),
        "lent_machines": split(lent, "machine", "person", first),
        "lent_to": split(lent, "person", "lender", first),
    }


def schedule(hub: Hub, viewer: Any, query: dict[str, str]) -> dict[str, Any]:
    """Which card was held when, and by whom. Cards that left the pool stay listed."""
    window = query.get("hours", "24")
    if window not in map(str, SCHEDULE_HOURS):
        raise bad("hours must be 6, 24 or 168")
    now = hub.clock()
    first = now - int(window) * 3600
    members = {p.name for p in hub.people() if not p.name.startswith("probe-")}
    cards = {
        row["name"]: {"name": row["name"], "gpu": row["gpu"], "present": True}
        for row in hub.all("select name, gpu from machines order by name")
    }
    found = []
    for run in runs(hub, now, first):
        name = run["machine"]
        if not name or run["person"] not in members or run["lender"] not in members:
            continue
        cards.setdefault(name, {"name": name, "gpu": run["gpu"], "present": False})
        live = "outcome" not in run
        mine = run["person"] == viewer["name"] and hub.allowed_job(viewer, run["job"])
        found.append(
            {
                "machine": name,
                "person": run["person"],
                # Finished jobs of other people stay private, as in the job list.
                "job": run["job"] if live or mine else None,
                "start": run["start"],
                "end": run["end"],
                "outcome": "running" if live else run["outcome"],
            }
        )
    found.sort(key=lambda run: run["start"])
    return {
        "start": first,
        "end": now,
        "machines": list(cards.values()),
        "runs": found[-SCHEDULE_RUNS:],
    }


def activity(hub: Hub, name: str, now: float) -> list[dict[str, Any]]:
    """What the card was doing over the last 7 days, sampled every five minutes."""
    found: list[dict[str, Any]] = []
    for row in hub.all(
        "select bucket, online, idle, busy from capacity_history "
        "where machine=? and bucket>? order by bucket",
        name,
        int(now // 300) - 2016,
    ):
        state = (
            "busy"
            if row["busy"]
            else "free"
            if row["idle"]
            else "paused"
            if row["online"]
            else "offline"
        )
        start = row["bucket"] * 300
        # A gap in the samples, when the hub was down, stays a gap.
        if found and found[-1]["state"] == state and found[-1]["end"] == start:
            found[-1]["end"] = start + 300
        else:
            found.append({"state": state, "start": start, "end": start + 300})
    if found:
        found[-1]["end"] = min(found[-1]["end"], now)
    return found


def machine(hub: Hub, viewer: Any, name: str, query: dict[str, str]) -> dict[str, Any]:
    window = query.get("hours", "168")
    if window not in map(str, WINDOWS):
        raise bad("hours must be 24, 168 or 720")
    card = hub.one("select owner from machines where name=?", name)
    if not card:
        raise Refused(HTTPStatus.NOT_FOUND, "no such machine")
    hours, now = int(window), hub.clock()
    first, buckets = now - hours * 3600, WINDOWS[hours]
    width = hours * 3600 / buckets
    members = {p.name for p in hub.people() if not p.name.startswith("probe-")}
    # The activity strip always covers a week, whatever the window is.
    week = [
        run
        for run in runs(hub, now, min(first, now - 7 * 86400))
        if run["machine"] == name
        and run["person"] in members
        and run["lender"] in members
    ]
    found = [
        {**run, "start": max(run["start"], first)} for run in week if run["end"] > first
    ]
    used, others = Tally(buckets), Tally(buckets)
    for run in found:
        used.add(run, run["person"], first, width)
        if run["person"] != run["lender"]:
            others.add(run, run["person"], first, width)
    took = sorted(run["end"] - run["start"] for run in found if run.get("outcome"))
    lengths = [0] * (len(LENGTHS) + 1)
    for seconds in took:
        lengths[sum(seconds >= end for end in LENGTHS)] += 1
    outcomes = [run["outcome"] for run in found if run.get("outcome")]
    week.sort(key=lambda run: run["start"])
    return {
        "machine": name,
        "hours": hours,
        "first": first,
        "bucket_seconds": width,
        "used": used.report(),
        "others": others.report(),
        **{
            outcome: outcomes.count(outcome)
            for outcome in ("done", "failed", "interrupted")
        },
        "lengths": lengths,
        "median_seconds": round(median(took)) if took else None,
        "longest_seconds": round(took[-1]) if took else None,
        "people": split(found, "person", "lender", first),
        "activity": activity(hub, name, now),
        "runs": [
            {
                "person": run["person"],
                # Finished jobs of other people stay private, as in the job list.
                "job": run["job"]
                if "outcome" not in run
                or (
                    run["person"] == viewer["name"]
                    and hub.allowed_job(viewer, run["job"])
                )
                else None,
                "start": run["start"],
                "end": run["end"],
                "outcome": run.get("outcome") or "running",
                "credits": round((run["end"] - run["start"]) / 3600 * run["rate"], 3)
                if run["person"] != run["lender"]
                else 0,
            }
            for run in week[-MACHINE_RUNS:]
        ],
    }


def agents(hub: Hub, viewer: Any, query: dict[str, str]) -> dict[str, Any]:
    """What each of a person's keys did. An agent's key only reads about itself."""
    window = query.get("hours", "168")
    if window not in map(str, WINDOWS):
        raise bad("hours must be 24, 168 or 720")
    hours, now = int(window), hub.clock()
    first, buckets = now - hours * 3600, WINDOWS[hours]
    width = hours * 3600 / buckets
    keys = {
        row["key_hash"]: row["agent"]
        for row in hub.all(
            "select key_hash, agent from keys where person=?", viewer["name"]
        )
        if not viewer["agent"] or row["key_hash"] == viewer["key_hash"]
    }
    # Jobs outlive the key that submitted them. Those count together.
    sides: dict[str, dict[str, Any]] = {}

    def side(key: str | None) -> dict[str, Any] | None:
        if key not in keys and viewer["agent"]:
            return None
        if key is None or key not in keys:
            name = "revoked"
        else:
            name = key[:12] if keys[key] else "you"
        return sides.setdefault(
            name,
            {
                "id": name,
                "tally": Tally(buckets),
                "submitted": 0,
                "done": 0,
                "failed": 0,
                "active": 0,
                "last": None,
            },
        )

    for key in keys:
        side(key)
    sent = {}
    for row in hub.all(
        "select j.id, j.state, j.created, j.finished, o.submitted_by from jobs j "
        "left join job_options o on o.job=j.id where j.owner=? order by j.created",
        viewer["name"],
    ):
        mine = side(row["submitted_by"])
        if mine is None:
            continue
        sent[row["id"]] = mine
        mine["last"] = row["created"]
        mine["submitted"] += row["created"] > first
        mine["active"] += not row["finished"]
        if (row["finished"] or 0) > first and row["state"] in ("done", "failed"):
            mine[row["state"]] += 1
    for run in runs(hub, now, first):
        if run["person"] == viewer["name"] and run["job"] in sent:
            sent[run["job"]]["tally"].add(run, run["lender"], first, width)
    return {
        "hours": hours,
        "first": first,
        "bucket_seconds": width,
        "keys": [
            {
                **{key: value for key, value in entry.items() if key != "tally"},
                "used": entry["tally"].report(),
            }
            for entry in sides.values()
        ],
    }

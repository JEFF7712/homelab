"""Who used and lent how much, measured from the same records as the credits."""

from __future__ import annotations

from statistics import median
from typing import TYPE_CHECKING, Any

from gpu_artifacts import bad

if TYPE_CHECKING:
    from hub import Hub

# Window in hours, and how many bars its trend has.
WINDOWS = {24: 24, 168: 7, 720: 30}
SAMPLES_KEPT_HOURS = 168
USAGE = """
select u.person, u.lender, u.job, u.gb_hours, u.ended, a.started, a.outcome,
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
            "pflop": round(self.pflop, 1),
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

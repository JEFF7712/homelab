"""Who runs next, and where. Pure decisions; hub.py carries them out.

The rules, as told to people in agents.md:

- A person's own machine puts their Jobs first and costs them nothing.
- Elsewhere everyone has a guaranteed number of running Jobs. Beyond it, Jobs
  run only on cards nobody else wants, and give way like low-priority ones.
- A higher rank interrupts a lower one. Equal ranks never interrupt.
- Among equals, the person with the lowest balance goes first: GPU time used on
  other people's machines, divided by their weight, less the time their own
  machines ran for others. Both fade with a half-life of a week.
"""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict
from collections.abc import Iterable

HALF_LIFE_SECONDS = 7 * 86400
PRIORITIES = {"low": 0, "normal": 1, "high": 2}
OWNER_RANK = 3
PROFILES = ("server", "desktop", "laptop")


@dataclasses.dataclass(frozen=True)
class Person:
    name: str
    weight: float = 1.0
    guaranteed: int = 2


@dataclasses.dataclass(frozen=True)
class Machine:
    name: str
    owner: str
    gpu_gib: int
    memory_gib: float
    online: bool = True
    paused: bool = False
    # Whose Jobs the owner accepts; None is everyone. The owner always counts.
    accepts: frozenset[str] | None = None
    # Rank of GPU work outside the hub that holds the card; None if none does.
    # A Job has to outrank it.
    outside_rank: int | None = None
    reserved_for: str | None = None
    gpu: str = ""
    compute_capability: str = ""
    driver: str = ""
    profile: str = "desktop"
    gflops: float = 0.0
    server_probe: bool = False


@dataclasses.dataclass(frozen=True)
class Job:
    id: str
    owner: str
    priority: str
    created: float
    gpu_gib: int = 0
    memory_gib: float = 2.0
    machine: str | None = None
    started: float = 0.0
    stopping: bool = False
    prefer_idle: bool = False
    target: str | None = None
    # Machines this Job just failed to start on.
    avoid: frozenset[str] = frozenset()
    gpu_name: str = ""
    min_compute: str = ""
    min_driver: str = ""
    fastest: bool = False


@dataclasses.dataclass(frozen=True)
class Usage:
    """GPU time of one attempt, in GB-hours: card size times hours."""

    person: str
    lender: str
    gb_hours: float
    ended: float


@dataclasses.dataclass(frozen=True)
class Plan:
    # Job, machine, and the Job's priority there against work outside the hub.
    start: list[tuple[str, str, int]]
    stop: list[str]


def balances(
    people: Iterable[Person], usage: Iterable[Usage], now: float
) -> dict[str, float]:
    weights = {person.name: person.weight for person in people}
    result = dict.fromkeys(weights, 0.0)
    for item in usage:
        if item.person == item.lender:
            continue
        faded = item.gb_hours * 0.5 ** (max(0, now - item.ended) / HALF_LIFE_SECONDS)
        if item.person in result:
            result[item.person] += faded / weights[item.person]
        if item.lender in result:
            result[item.lender] -= faded
    return result


def version(value: str) -> tuple[int, ...]:
    """Compare dotted numeric components, so 550.10 sorts after 550.9."""
    if not re.fullmatch(r"[0-9]{1,5}(?:[.][0-9]{1,5}){0,3}", value):
        return ()
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (4 - len(parts))


def blocker(job: Job, machine: Machine) -> str:
    if job.owner == "probe-health" and not machine.server_probe:
        return "health checks run on cluster servers only"
    if machine.reserved_for and job.owner != machine.reserved_for:
        return f"reserved for {machine.reserved_for}"
    if job.target and job.target != machine.name:
        return "different machine requested"
    if (
        machine.accepts is not None
        and job.owner != machine.owner
        and job.owner not in machine.accepts
    ):
        return "owner restricts lending"
    if job.gpu_name and job.gpu_name.casefold() not in machine.gpu.casefold():
        return f"needs GPU {job.gpu_name}, card is {machine.gpu or 'unknown'}"
    for label, minimum, actual in (
        ("compute capability", job.min_compute, machine.compute_capability),
        ("NVIDIA driver", job.min_driver, machine.driver),
    ):
        if minimum and version(actual) < version(minimum):
            return f"needs {label} {minimum} or newer, reported {actual or 'unknown'}"
    if job.gpu_gib > machine.gpu_gib:
        return f"needs {job.gpu_gib} GB of GPU memory, card has {machine.gpu_gib}"
    if not machine.online:
        return "offline"
    if machine.paused:
        return "paused"
    if job.memory_gib > machine.memory_gib:
        return f"needs {job.memory_gib:g} GB of RAM, {machine.memory_gib:g} available"
    if machine.name in job.avoid:
        return "retry cooldown"
    return ""


def fits(job: Job, machine: Machine) -> bool:
    return not blocker(job, machine)


class Ranks:
    """Rank of each Job, given how many cards of others its owner holds."""

    def __init__(
        self, people: dict[str, Person], machines: dict[str, Machine], jobs: list[Job]
    ) -> None:
        self.people = people
        self.machines = machines
        self.borrowed: dict[str, int] = defaultdict(int)
        self.running: dict[str, int] = {}
        for job in sorted(jobs, key=lambda job: (job.started, job.id)):
            if job.machine in machines:
                self.running[job.id] = self.take(job, machines[job.machine])

    def rank(self, job: Job, machine: Machine) -> int:
        if job.owner == machine.owner:
            return OWNER_RANK
        person = self.people.get(job.owner)
        if person is None or self.borrowed[job.owner] >= person.guaranteed:
            return PRIORITIES["low"]
        return PRIORITIES[job.priority]

    def take(self, job: Job, machine: Machine) -> int:
        rank = self.rank(job, machine)
        if job.owner != machine.owner:
            self.borrowed[job.owner] += 1
        return rank


def plan(
    people: Iterable[Person],
    machines: Iterable[Machine],
    jobs: Iterable[Job],
    balance: dict[str, float],
    now: float | None = None,
) -> Plan:
    by_name = {machine.name: machine for machine in machines}
    jobs = list(jobs)
    active = [job for job in jobs if job.machine]
    ranks = Ranks({person.name: person for person in people}, by_name, active)
    holder = {job.machine: job for job in active if job.machine}
    # Cards spoken for in this round, by a start or a Job waiting for a stop.
    claimed: set[str] = set()
    start: list[tuple[str, str, int]] = []
    stop: list[str] = []
    waiting = [job for job in jobs if not job.machine]

    while waiting:
        # Re-rank after every placement: it uses up the owner's guarantee.
        best: tuple[tuple[float, ...], Job, Machine] | None = None
        for job in waiting:
            for machine in by_name.values():
                if machine.name in claimed or not fits(job, machine):
                    continue
                rank = ranks.rank(job, machine)
                current = holder.get(machine.name)
                # Owning the machine does not lift a Job over the owner's other
                # work on it, only over other people's Jobs.
                level = min(rank, PRIORITIES[job.priority])
                if machine.outside_rank is not None and level <= machine.outside_rank:
                    continue
                if (
                    current
                    and not current.stopping
                    and rank <= ranks.running.get(current.id, 0)
                ):
                    continue
                # Owner may opt to borrow a free card at normal cost before
                # interrupting another member. Never raise borrowing priority.
                order = (
                    -rank
                    if not (
                        job.prefer_idle
                        and (current or machine.outside_rank is not None)
                    )
                    else 1,
                    # After six hours prefer the oldest within its priority
                    # class, without acquiring new preemption privileges.
                    job.created
                    if now is not None and now - job.created >= 21600
                    else float("inf"),
                    balance.get(job.owner, 0.0),
                    job.created,
                    # A free card before an interruption, the owner's own, then
                    # availability profile and the smallest card that fits.
                    current is not None,
                    ranks.running.get(current.id, 0) if current else 0,
                    machine.owner != job.owner,
                    machine.outside_rank is not None,
                    -machine.gflops if job.fastest else 0,
                    PROFILES.index(machine.profile),
                    machine.gpu_gib,
                )
                if best is None or order < best[0]:
                    best = (order, job, machine)
        if best is None:
            break
        _, job, machine = best
        waiting.remove(job)
        claimed.add(machine.name)
        rank = ranks.take(job, machine)
        current = holder.get(machine.name)
        if current is None:
            level = min(rank, PRIORITIES[job.priority])
            start.append((job.id, machine.name, level))
        elif not current.stopping:
            stop.append(current.id)
    return Plan(start, stop)

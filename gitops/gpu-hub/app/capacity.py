"""Short owner-authorized reservations and a sampled view of available cards."""

from __future__ import annotations

import json
import secrets
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from gpu_artifacts import Refused, bad

if TYPE_CHECKING:
    from hub import Hub

SCHEMA = """
create table if not exists reservations (
 id text primary key, machine text not null, owner text not null,
 member text not null, starts real not null, ends real not null);
create index if not exists reserved on reservations(machine,starts,ends);
create table if not exists capacity_history (
 bucket integer, machine text, online integer, idle integer, busy integer,
 watts real, primary key(bucket,machine));
create trigger if not exists forget_reservations after delete on machines begin
 delete from reservations where machine=old.name;
 delete from capacity_history where machine=old.name;
end;
create trigger if not exists revoke_reservations after update of disabled on people
when new.disabled=1 begin
 delete from reservations where owner=new.name or member=new.name;
end;
"""
SAMPLE = 300


def current(hub: Hub, now: float) -> dict[str, str]:
    return {
        r["machine"]: r["member"]
        for r in hub.all(
            "select machine,member from reservations r join machines m on r.machine=m.name and m.owner=r.owner where starts<=? and ends>?",
            now,
            now,
        )
    }


def route(
    hub: Hub, actor: Any, method: str, tail: list[str], body: dict[str, Any]
) -> Any:
    now = hub.clock()
    if method == "GET" and not tail:
        return report(hub, now)
    if actor["agent"]:
        raise Refused(HTTPStatus.FORBIDDEN, "use your personal key")
    with hub.change() as db:
        if method == "DELETE" and len(tail) == 1:
            if not db.execute(
                "delete from reservations where id=? and owner=?",
                (tail[0], actor["name"]),
            ).rowcount:
                raise Refused(
                    HTTPStatus.NOT_FOUND, "no such reservation on your machines"
                )
            return {"ok": True}
        if method != "POST" or tail:
            raise bad("unknown reservation operation")
        start, end = body.get("starts"), body.get("ends")
        machine, member = body.get("machine"), body.get("member")
        if not isinstance(machine, str) or not isinstance(member, str):
            raise bad("select a machine and a member")
        if (
            not isinstance(start, (float, int))
            or isinstance(start, bool)
            or not isinstance(end, (float, int))
            or isinstance(end, bool)
            or not now - 60 <= start <= now + 30 * 86400
            or not 60 <= end - start <= 86400
        ):
            raise bad("reserve 1 minute to 24 hours in the next 30 days")
        card = hub.one(
            "select * from machines where name=? and kind!='retiring'", machine
        )
        if not card or card["owner"] != actor["name"]:
            raise Refused(HTTPStatus.FORBIDDEN, "only the lender can reserve this card")
        if not hub.one("select 1 from people where name=? and disabled=0", member):
            raise bad("choose an active member")
        if (
            card["accepts"]
            and member != actor["name"]
            and member not in json.loads(card["accepts"])
        ):
            raise bad("this machine does not accept that member")
        if hub.one(
            "select 1 from reservations where machine=? and starts<? and ends>?",
            machine,
            end,
            start,
        ):
            raise Refused(
                HTTPStatus.CONFLICT, "reservation overlaps an existing booking"
            )
        if (
            hub.one(
                "select count(*) n from reservations where machine=? and ends>?",
                machine,
                now,
            )["n"]
            >= 30
        ):
            raise bad("at most 30 bookings per machine")
        identifier = secrets.token_hex(10)
        db.execute(
            "insert into reservations values(?,?,?,?,?,?)",
            (identifier, machine, actor["name"], member, start, end),
        )
        return {"id": identifier}


def sample(hub: Hub, now: float, offline_after: int) -> None:
    bucket = int(now // SAMPLE)
    if hub.one("select 1 from capacity_history where bucket=?", bucket):
        return
    with hub.change() as db:
        locked = current(hub, now)
        db.execute("delete from reservations where ends<=?", (now,))
        db.execute(
            "delete from capacity_history where bucket<=?",
            (bucket - 7 * 86400 // SAMPLE,),
        )
        for row in hub.all(
            "select m.*, t.readings,exists(select 1 from jobs where machine=m.name and state in ('starting','running')) busy from machines m left join telemetry t on t.machine=m.name"
        ):
            online = row["last_seen"] > now - offline_after
            idle = (
                online
                and not row["busy"]
                and not row["paused"]
                and row["outside"] is None
                and row["name"] not in locked
            )
            watts = (
                json.loads(row["readings"] or "{}").get("power_w") if online else None
            )
            db.execute(
                "insert or ignore into capacity_history values(?,?,?,?,?,?)",
                (bucket, row["name"], online, idle, row["busy"], watts),
            )


def report(hub: Hub, now: float) -> dict[str, Any]:
    bucket = int(now // SAMPLE)
    first = bucket - 86400 // SAMPLE + 1
    series: list[dict[str, Any]] = [
        {"time": (first + i * 12) * SAMPLE, "busy": 0, "idle": 0, "samples": 0}
        for i in range(24)
    ]
    for row in hub.all(
        "select bucket,sum(busy) busy,sum(idle) idle from capacity_history where bucket between ? and ? group by bucket",
        first,
        bucket,
    ):
        point = series[(row["bucket"] - first) // 12]
        for field in ("busy", "idle"):
            point[field] += row[field]
        point["samples"] += 1
    for point in series:
        if point["samples"]:
            for field in ("busy", "idle"):
                point[field] = round(point[field] / point["samples"], 2)
    history = [
        dict(r)
        for r in hub.all(
            "select machine,count(*) samples,round(100*avg(online),1) online_pct,round(100*avg(idle),1) idle_pct,"
            "round(sum(watts)*?/3600000,3) kwh, count(watts) power_samples,"
            "round(100*avg(case when bucket%288/12=? then idle end),1) same_hour_idle_pct "
            "from capacity_history where bucket>? group by machine",
            SAMPLE,
            bucket % 288 // 12,
            bucket - 2016,
        )
    ]
    bookings = [
        dict(r)
        for r in hub.all("select * from reservations where ends>? order by starts", now)
    ]
    contributions = [
        dict(r)
        for r in hub.all(
            "select a.machine,date(a.ended,'unixepoch') day,round(sum(u.gb_hours/p.rate),3) hours,round(sum(u.gb_hours),3) credits "
            "from attempts a join pricing p on p.job=a.job and p.attempt=a.attempt join usage u on u.job=a.job and u.ended=a.ended "
            "join people b on b.name=u.person and b.disabled=0 join people l on l.name=u.lender and l.disabled=0 "
            "where a.ended>? and u.person!=u.lender and u.person not like 'probe-%' and u.lender not like 'probe-%' "
            "group by a.machine,day order by day desc,a.machine",
            now - 7 * 86400,
        )
    ]
    return {
        "contributions": contributions,
        "history": history,
        "series": series,
        "reservations": bookings,
    }

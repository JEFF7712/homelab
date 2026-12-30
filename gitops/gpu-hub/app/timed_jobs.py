"""One-shot and recurring personal jobs, driven by the existing scheduler.

The saved request outlives normal job-history pruning. It contains no job
token or credential. Each dispatch rechecks the authorizing key, permissions,
inputs, queue limits and hardware selection in the same transaction that
advances the schedule.
"""

from __future__ import annotations

import json
import math
import secrets
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from gpu_artifacts import Refused, bad

if TYPE_CHECKING:
    from hub import Hub

MAX_ACTIVE = 20
YEAR = 365 * 86400
SCHEMA = """
create table if not exists schedules (
  id text primary key, owner text not null, key_hash text not null,
  template text not null, request text, first real not null, interval_hours integer,
  next_run real, last_job text, note text not null default '', updated real not null);
create index if not exists schedules_due on schedules(next_run);
create unique index if not exists schedules_active on schedules(owner,template)
  where next_run is not null;
create trigger if not exists stop_schedules after delete on keys begin
  update schedules set next_run=null, request=null, note='personal key replaced'
    where key_hash=old.key_hash and next_run is not null;
end;
"""


def _actor(hub: Hub, name: str, key_hash: str) -> Any:
    return hub.one(
        "select people.*,keys.key_hash,agent,'personal' as scope from keys "
        "join people on name=person left join key_policy using(key_hash) "
        "where keys.key_hash=? and person=? and agent=0 and disabled=0 "
        "and (expires is null or expires>?)",
        key_hash,
        name,
        hub.clock(),
    )


def route(
    hub: Hub, person: Any, method: str, tail: list[str], body: dict[str, Any]
) -> Any:
    name = person["name"]
    with hub.change() as db:
        actor = _actor(hub, name, person["key_hash"])
        if not actor:
            raise Refused(HTTPStatus.FORBIDDEN, "use an active personal key")
        now = hub.clock()
        if method == "GET" and not tail:
            return [
                {**dict(row), "enabled": row["next_run"] is not None}
                for row in hub.all(
                    "select id,template,first,interval_hours,next_run,last_job,note "
                    "from schedules where owner=? order by updated desc",
                    name,
                )
            ]
        if method == "DELETE" and len(tail) == 1:
            removed = db.execute(
                "update schedules set next_run=null,request=null,note='disabled',updated=? "
                "where owner=? and id=?",
                (now, name, tail[0]),
            )
            if not removed.rowcount:
                raise Refused(HTTPStatus.NOT_FOUND, "no such schedule")
            return {"ok": True}
        if method != "POST" or tail:
            raise Refused(HTTPStatus.NOT_FOUND, "no such schedule operation")

        template = body.get("template")
        first = body.get("first")
        interval = body.get("interval_hours")
        if not isinstance(template, str):
            raise bad("choose a template job ID")
        if (
            isinstance(first, bool)
            or not isinstance(first, int | float)
            or not now - 60 <= first <= now + YEAR
        ):
            raise bad("first must be a Unix timestamp within the coming year")
        if interval is not None and (
            type(interval) is not int or not 1 <= interval <= YEAR // 3600
        ):
            raise bad(
                "interval_hours must be 1–8760 whole hours or omitted for a single run"
            )
        row = hub.job(actor, template)
        if hub.one(
            "select 1 from schedules where owner=? and template=? and next_run is not null",
            name,
            template,
        ):
            raise Refused(
                HTTPStatus.CONFLICT, "template already has an active schedule"
            )
        if (
            hub.one(
                "select count(*) as n from schedules where owner=? and next_run is not null",
                name,
            )["n"]
            >= MAX_ACTIVE
        ):
            raise bad(f"at most {MAX_ACTIVE} active schedules")
        options = hub.one(
            "select target,prefer_idle,depends from job_options where job=?", template
        )
        if options and options["depends"]:
            raise bad("wait for the template's dependency to finish")
        spec = {
            key: row[key]
            for key in (
                "image",
                "priority",
                "gpu_gib",
                "memory_gib",
                "cpus",
                "max_hours",
            )
        }
        spec.update(hub.requirements(template))
        spec.update({key: json.loads(row[key]) for key in ("command", "env", "inputs")})
        if options:
            spec.update(
                machine=options["target"],
                prefer_idle=bool(options["prefer_idle"]),
                fastest=bool(hub.one("select 1 from fastest where job=?", template)),
            )
        schedule = secrets.token_hex(10)
        db.execute(
            "insert into schedules(id,owner,key_hash,template,request,first,interval_hours,next_run,updated) "
            "values(?,?,?,?,?,?,?,?,?)",
            (
                schedule,
                name,
                actor["key_hash"],
                template,
                json.dumps(spec),
                first,
                interval,
                first,
                now,
            ),
        )
        return {"id": schedule}


def _dispatch(hub: Hub, schedule: str) -> None:
    with hub.change() as db:
        now = hub.clock()
        row = hub.one(
            "select * from schedules where id=? and next_run<=?", schedule, now
        )
        if not row:
            return
        actor = _actor(hub, row["owner"], row["key_hash"])
        last = row["last_job"]
        due = None
        note = ""
        if actor is None:
            note = "personal key expired or disabled"
        else:
            # Skip missed ticks in one step. Preserve the originally requested
            # phase even when dispatch is late or the hub restarts.
            if row["interval_hours"]:
                period = row["interval_hours"] * 3600
                due = (
                    row["first"]
                    + (math.floor((now - row["first"]) / period) + 1) * period
                )
            if hub.one(
                "select 1 from jobs where owner=? and state in ('queued','starting','running') "
                "and (id=? or id in (select last_job from schedules where owner=? and template=?))",
                row["owner"],
                row["template"],
                row["owner"],
                row["template"],
            ):
                if due is None:
                    due = now + 60
                    note = "waiting for previous job"
                else:
                    note = "skipped while previous job is active"
            else:
                db.execute("savepoint dispatch")
                try:
                    last = hub.submit(actor, json.loads(row["request"]), db)
                except Refused as error:
                    # submit may already have recorded some input versions.
                    db.execute("rollback to dispatch")
                    note = str(error)[:300]
                    if error.status == HTTPStatus.TOO_MANY_REQUESTS:
                        due = due or now + 60
                    else:
                        due = None
                finally:
                    db.execute("release dispatch")
        db.execute(
            "update schedules set next_run=?,last_job=?,note=?,updated=?,request=? where id=?",
            (
                due,
                last,
                note,
                now,
                row["request"] if due is not None else None,
                schedule,
            ),
        )


def tick(hub: Hub) -> None:
    now = hub.clock()
    for item in hub.all(
        "select id from schedules where next_run<=? order by next_run,id limit 10", now
    ):
        _dispatch(hub, item["id"])
    if hub.one(
        "select 1 from schedules where next_run is null and updated<?", now - 30 * 86400
    ):
        with hub.change() as db:
            db.execute(
                "delete from schedules where next_run is null and updated<?",
                (now - 30 * 86400,),
            )

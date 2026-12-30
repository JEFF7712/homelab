"""Human-only project sharing.

A share grants permission to import one exact manifest. Changes to the
publisher's directory cannot implicitly grant access to new files. An import
creates personal file entries for immutable blobs. It survives withdrawal of
the share and consumes the recipient's quota.
"""

from __future__ import annotations

import re
import sqlite3
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from gpu_artifacts import FILE_LIMIT, Refused, bad, clean_path, fingerprint, prefix

if TYPE_CHECKING:
    from hub import Hub

SCHEMA = """
create table if not exists projects (name text primary key, owner text not null);
create table if not exists project_members (
  project text not null, person text not null, primary key(project, person));
create table if not exists project_shares (
  project text not null, label text not null, publisher text not null,
  source text not null, manifest text not null, files integer not null,
  bytes integer not null, created real not null, primary key(project,label));
"""
NAME = re.compile(r"[a-z][a-z0-9-]{1,31}")


def _name(value: Any) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise bad(
            "use 2-32 lowercase letters, digits and dashes starting with a letter"
        )
    return value


def _path(value: Any) -> str:
    if not isinstance(value, str) or not (path := clean_path(value)).parts:
        raise bad("name a file or directory")
    return str(path)


def _drop(db: sqlite3.Connection, project: str) -> None:
    db.execute("delete from project_shares where project=?", (project,))
    db.execute("delete from project_members where project=?", (project,))
    db.execute("delete from projects where name=?", (project,))


def remove_person(db: sqlite3.Connection, name: str) -> None:
    """Removal is permanent even if the account name is later reused."""
    for (project,) in db.execute(
        "select name from projects where owner=?", (name,)
    ).fetchall():
        _drop(db, project)
    db.execute("delete from project_members where person=?", (name,))
    db.execute("delete from project_shares where publisher=?", (name,))


def _members(hub: Hub, project: str, owner: str, names: Any) -> None:
    if not isinstance(names, list) or len(names) > 100:
        raise bad("members must be a list of at most 100 account names")
    members = {owner, *(_name(name) for name in names)}
    if any(
        not hub.one("select 1 from people where name=? and disabled=0", name)
        for name in members
    ):
        raise bad("choose active pool members")
    hub.db.execute("delete from project_members where project=?", (project,))
    hub.db.executemany(
        "insert into project_members values (?,?)",
        [(project, name) for name in members],
    )
    hub.db.execute(
        "delete from project_shares where project=? and publisher not in (select person from project_members where project=?)",
        (project, project),
    )


def _list(hub: Hub, person: str) -> list[dict[str, Any]]:
    return [
        {
            "name": project,
            "owner": owner,
            "members": [
                row["person"]
                for row in hub.all(
                    "select person from project_members where project=? order by person",
                    project,
                )
            ],
            "shares": [
                dict(row)
                for row in hub.all(
                    "select label,publisher,files,bytes,created from project_shares where project=? order by label",
                    project,
                )
            ],
        }
        for project, owner in hub.all(
            "select name,owner from projects join project_members on name=project where person=? order by name",
            person,
        )
    ]


def _manifest(hub: Hub, publisher: str, source: str) -> tuple[list[sqlite3.Row], str]:
    entries = hub.all(
        "select * from entries where person=? and generation='' and (path=? or (path>=? and path<?)) order by path",
        publisher,
        source,
        *prefix(source),
    )
    manifest = fingerprint({row["path"]: row["blob"] for row in entries})
    return entries, manifest


def _import(
    hub: Hub,
    person: str,
    share: sqlite3.Row,
    destination: str,
    personal: int,
    total_limit: int,
) -> dict[str, Any]:
    if destination.split("/", 1)[0] in {"jobs", "agents"}:
        raise bad("choose a personal folder outside jobs and agents")
    entries, manifest = _manifest(hub, share["publisher"], share["source"])
    if manifest != share["manifest"]:
        raise Refused(
            HTTPStatus.CONFLICT, "source changed or withdrawn; ask for a fresh share"
        )
    if any(
        hub.one(
            f"select 1 from {table} where person=? and generation='' and "
            "(path=? or (path>=? and path<?) or substr(?,1,length(path)+1)=path||'/')",
            person,
            destination,
            *prefix(destination),
            destination,
        )
        for table in ("entries", "uploads")
    ):
        raise Refused(HTTPStatus.CONFLICT, "choose an empty destination")
    existing = {
        item["blob"]
        for item in hub.all("select blob from entries where person=?", person)
    }
    if any(item["blob"] in existing for item in entries):
        raise Refused(HTTPStatus.CONFLICT, "one or more files already belong to you")
    used, count = hub.artifacts.usage(person)
    if (
        used + share["bytes"] > personal
        or count + len(entries) > FILE_LIMIT
        or hub.artifacts.usage()[0] > total_limit
    ):
        raise Refused(HTTPStatus.INSUFFICIENT_STORAGE, "over the storage or file quota")
    hub.db.executemany(
        "insert into entries values (?,?, '',?,?,?,?,?,?)",
        [
            (
                person,
                _path(destination + row["path"][len(share["source"]) :]),
                row["blob"],
                row["size"],
                row["mtime"],
                row["mode"],
                row["sha256"],
                hub.clock(),
            )
            for row in entries
        ],
    )
    return {
        "ok": True,
        "path": destination,
        "files": len(entries),
        "bytes": share["bytes"],
    }


def route(
    hub: Hub,
    person: Any,
    method: str,
    tail: list[str],
    body: dict[str, Any],
    personal: int,
    total_limit: int,
) -> Any:
    name = person["name"]
    with hub.change() as db:
        if person["agent"] or not hub.one(
            "select 1 from people where name=? and disabled=0", name
        ):
            raise Refused(HTTPStatus.FORBIDDEN, "use a personal key")
        if not tail:
            if method == "GET":
                return _list(hub, name)
            if method != "POST":
                raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "use GET or POST")
            project = _name(body.get("name"))
            if hub.one("select 1 from projects where name=?", project):
                raise Refused(HTTPStatus.CONFLICT, "choose another project name")
            db.execute("insert into projects values (?,?)", (project, name))
            _members(hub, project, name, body.get("members", []))
            return {"ok": True, "name": project}

        project = _name(tail[0])
        row = hub.one(
            "select owner from projects join project_members on project=name where name=? and person=?",
            project,
            name,
        )
        if not row:
            raise Refused(HTTPStatus.NOT_FOUND, "no such project")
        owner = row["owner"] == name
        match (method, *tail[1:]):
            case ("PATCH",) | ("DELETE",):
                if not owner:
                    raise Refused(
                        HTTPStatus.FORBIDDEN, "only the project owner can do that"
                    )
                if method == "PATCH":
                    _members(hub, project, name, body.get("members"))
                else:
                    _drop(db, project)
            case ("POST", "share"):
                label = _name(body.get("label"))
                path = _path(body.get("path"))
                entries, manifest = _manifest(hub, name, path)
                if not entries:
                    raise bad("missing or empty personal file or directory")
                if hub.one(
                    "select 1 from project_shares where project=? and label=?",
                    project,
                    label,
                ):
                    raise Refused(HTTPStatus.CONFLICT, "choose a unique share label")
                db.execute(
                    "insert into project_shares values (?,?,?,?,?,?,?,?)",
                    (
                        project,
                        label,
                        name,
                        path,
                        manifest,
                        len(entries),
                        sum(row["size"] for row in entries),
                        hub.clock(),
                    ),
                )
            case ("DELETE", "shares", label):
                db.execute(
                    "delete from project_shares where project=? and label=? and (publisher=? or ?)",
                    (project, _name(label), name, owner),
                )
                if not hub.one("select changes() as n")["n"]:
                    raise Refused(HTTPStatus.NOT_FOUND, "no removable share")
            case ("POST", "import"):
                share = hub.one(
                    "select * from project_shares where project=? and label=?",
                    project,
                    _name(body.get("label")),
                )
                if not share:
                    raise Refused(HTTPStatus.NOT_FOUND, "no such share")
                return _import(
                    hub,
                    name,
                    share,
                    _path(body.get("destination")),
                    personal,
                    total_limit,
                )
            case _:
                raise Refused(HTTPStatus.NOT_FOUND, "no such project operation")
        return {"ok": True}

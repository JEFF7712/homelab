"""Immutable blobs, quota reservations and atomic checkpoint publication.

The empty generation is visible. Workers stage only changed files and commit
a complete manifest. Previous and current generations share unchanged blobs.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import shutil
from http import HTTPStatus
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hub import Hub

FLOOR = 512 * 1024**2
FILE_LIMIT = 50000
MANIFEST_LIMIT = 8 * 1024**2
SCHEMA = """
create table if not exists entries (
 person text, path text, generation text, blob text, size integer, mtime real,
 mode integer, sha256 text, updated real, primary key(person,generation,path));
create index if not exists artifact_blobs on entries(blob);
create table if not exists uploads (
 person text, path text, generation text, upload text, blob text, size integer,
 updated real, primary key(person,generation,path));
create table if not exists deliveries (
 job text, attempt integer, started real, verified real, primary key(job,attempt));
create table if not exists checkpoints (
 job text, generation text, attempt integer, created real, final integer,
 files integer, bytes integer, manifest text, primary key(job,generation));
create table if not exists input_versions (
 job text, path text, manifest text, primary key(job,path));
create table if not exists garbage (blob text primary key);
create trigger if not exists discarded after delete on entries begin
 insert or ignore into garbage values(old.blob);
end;
"""


class Refused(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def bad(message: str) -> Refused:
    return Refused(HTTPStatus.BAD_REQUEST, message)


def clean_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or ".." in path.parts
        or len(value) > 1000
        or any(ord(c) < 32 for c in value)
        or any(len(part.encode()) > 200 for part in path.parts)
    ):
        raise bad(f"bad path {value[:80]!r}")
    return path


def fingerprint(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def stage(row: Any) -> str:
    return f"{row['id']}.{row['attempt']}"


def prefix(path: str) -> tuple[str, str]:
    # Binary SQLite range containing exactly the descendants of path.
    return path + "/", path + "0"


class Artifacts:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub
        (hub.data / "objects").mkdir(exist_ok=True)
        self.hashes: dict[str, tuple[int, Any]] = {}
        hub.db.executescript(SCHEMA)
        with hub.change() as db:
            if hub.one("select 1 from meta where key='file_index'"):
                return
            # One-time index of the legacy layout. Files stay in place.
            for item in (hub.data / "files").glob("*"):
                for path in item.rglob("*"):
                    if path.is_file():
                        st = path.stat()
                        with path.open("rb") as f:
                            sha = hashlib.file_digest(f, "sha256").hexdigest()
                        db.execute(
                            "insert into entries values (?,?,?,?,?,?,?,?,?)",
                            (
                                item.name,
                                str(path.relative_to(item)),
                                "",
                                str(path.relative_to(hub.data)),
                                st.st_size,
                                st.st_mtime,
                                st.st_mode & 0o777,
                                sha,
                                hub.clock(),
                            ),
                        )
            db.execute("insert into meta values ('file_index','1')")

    def collect(self) -> None:
        h = self.hub
        with h.change() as db:
            cutoff = h.clock() - 86400
            db.execute(
                "insert or ignore into garbage select blob from uploads where updated<?",
                (cutoff,),
            )
            db.execute("delete from uploads where updated<?", (cutoff,))
            db.execute(
                "delete from entries where generation not in ('','previous') and updated<?",
                (cutoff,),
            )
            db.execute(
                "delete from input_versions where job not in (select id from jobs)"
            )
            db.execute("delete from deliveries where job not in (select id from jobs)")
            db.execute("delete from checkpoints where job not in (select id from jobs)")
            db.execute(
                "delete from entries where generation='previous' and substr(path,6,8) not in (select id from jobs)"
            )
            for row in h.all(
                "select blob from garbage where blob not in (select blob from entries)"
            ):
                (h.data / row["blob"]).unlink(missing_ok=True)
                self.hashes.pop(row["blob"], None)
            db.execute("delete from garbage")

    def usage(self, person: str | None = None) -> tuple[int, int]:
        clause = " where person=?" if person else ""
        args = (person, person) if person else ()
        row = self.hub.one(
            f"select coalesce(sum(size),0) as size,count(*) as n from (select size from entries{clause} group by blob union all select size from uploads{clause})",
            *args,
        )
        return row["size"], row["n"]

    def listing(self, person: str, path: str) -> list[dict[str, Any]]:
        root = clean_path(path)
        where = "and (path=? or (path>=? and path<?))" if root.parts else ""
        args = (str(root), *prefix(str(root))) if root.parts else ()
        return [
            dict(row)
            for row in self.hub.all(
                f"select path,size,mtime,mode,sha256 from entries where person=? and generation='' {where} order by path",
                person,
                *args,
            )
        ]

    def check_inputs(
        self, person: str, job: str, paths: list[str], submit: bool = False
    ) -> None:
        for path in set(paths):
            if not clean_path(path).parts:
                raise bad("name an input file or folder")
            files = self.listing(person, path)
            if not files:
                raise bad(f"missing or empty input: {path}")
            version = fingerprint({f["path"]: f["sha256"] for f in files})
            if submit:
                self.hub.db.execute(
                    "insert into input_versions values (?,?,?)", (job, path, version)
                )
            else:
                row = self.hub.one(
                    "select manifest from input_versions where job=? and path=?",
                    job,
                    path,
                )
                if row and row["manifest"] != version:
                    raise Refused(
                        HTTPStatus.CONFLICT, f"input changed since submission: {path}"
                    )

    def protect(self, person: str, path: str) -> None:
        if self.hub.one(
            "select 1 from jobs where owner=? and state in ('queued','starting','running') and (?='jobs' or ?='jobs/'||id or substr(?,1,14)='jobs/'||id||'/')",
            person,
            path,
            path,
            path,
        ):
            raise Refused(HTTPStatus.CONFLICT, "job results are in use")

    def remove(self, person: str, path: str) -> None:
        path = str(clean_path(path))
        if path == ".":
            raise bad("name a file or folder")
        with self.hub.change() as db:
            self.protect(person, path)
            db.execute(
                "delete from entries where person=? and (path=? or (path>=? and path<?))",
                (person, path, *prefix(path)),
            )
            db.execute(
                "delete from checkpoints where job in (select id from jobs where owner=? and (?='jobs' or ?='jobs/'||id or substr(?,1,14)='jobs/'||id||'/'))",
                (person, path, path, path),
            )

    def write(
        self,
        person: str,
        path: str,
        query: dict[str, str],
        data: bytes,
        token: str,
        personal: int,
        total_limit: int,
    ) -> None:
        h = self.hub
        relative = clean_path(path)
        if not relative.parts:
            raise bad("name a file")
        path = str(relative)
        try:
            offset, total = int(query.get("offset", 0)), int(query["total"])
            mtime, mode = float(query.get("mtime", 0)), int(query.get("mode", "420"))
        except (KeyError, ValueError) as error:
            raise bad("invalid upload metadata") from error
        if (
            not math.isfinite(mtime)
            or offset < 0
            or total < 0
            or offset + len(data) > total
        ):
            raise bad("chunk outside the file")
        if total > personal:
            raise Refused(HTTPStatus.INSUFFICIENT_STORAGE, "file exceeds quota")
        upload = query.get("upload", "")
        expected = query.get("sha256", "")
        with h.change() as db:
            gen = ""
            if token:
                job = h.token_job(token)
                if not job or self.final(job):
                    raise Refused(HTTPStatus.GONE, "attempt closed")
                gen = stage(job)
            else:
                self.protect(person, path)
            key = (person, gen, path)
            pending = h.one(
                "select * from uploads where person=? and generation=? and path=?", *key
            )
            old = h.one(
                "select * from entries where person=? and generation=? and path=?", *key
            )
            if pending and pending["upload"] != upload:
                if offset:
                    raise Refused(HTTPStatus.CONFLICT, "upload replaced")
                db.execute(
                    "insert or ignore into garbage values (?)", (pending["blob"],)
                )
                db.execute("delete from uploads where blob=?", (pending["blob"],))
                self.hashes.pop(pending["blob"], None)
                pending = None
            if not pending:
                if offset:
                    if old and expected and expected == old["sha256"]:
                        return
                    raise Refused(HTTPStatus.CONFLICT, "missing earlier chunk")
                if h.one(
                    "select 1 from entries where person=? and generation=? and (path>=? and path<? or substr(?,1,length(path)+1)=path||'/')",
                    person,
                    gen,
                    *prefix(path),
                    path,
                ):
                    raise bad(f"{path} clashes with an existing file")
                # Reserve the full size for incomplete transfers. Single-chunk
                # replacements can release the old file in this transaction.
                delta = total
                if (
                    old
                    and len(data) == total
                    and not h.one(
                        "select 1 from entries where blob=? and (generation!=? or person!=?)",
                        old["blob"],
                        gen,
                        person,
                    )
                ):
                    delta -= old["size"]
                used, n = self.usage(person)
                if used + delta > personal or n >= FILE_LIMIT and not old:
                    raise Refused(
                        HTTPStatus.INSUFFICIENT_STORAGE,
                        "over your file or storage quota",
                    )
                if self.usage()[0] + delta > total_limit:
                    raise Refused(HTTPStatus.INSUFFICIENT_STORAGE, "the hub is full")
                blob = "objects/" + secrets.token_hex(24)
                db.execute(
                    "insert into uploads values (?,?,?,?,?,?,?)",
                    (person, path, gen, upload, blob, total, h.clock()),
                )
            else:
                if pending["size"] != total:
                    raise Refused(HTTPStatus.CONFLICT, "upload size changed")
                blob = pending["blob"]
                db.execute(
                    "update uploads set updated=? where blob=?", (h.clock(), blob)
                )
            if shutil.disk_usage(h.data).free < FLOOR + len(data):
                raise Refused(HTTPStatus.INSUFFICIENT_STORAGE, "low disk space")
            part = h.data / blob
            if offset and (not part.exists() or part.stat().st_size < offset):
                raise Refused(HTTPStatus.CONFLICT, "missing earlier chunk")
            try:
                hashed, sha = self.hashes.pop(blob, (0, hashlib.sha256()))
                with part.open("r+b" if offset else "w+b") as out:
                    out.truncate(offset)
                    if hashed != offset:
                        # Retry or hub restart. Rebuild the digest of the prefix.
                        sha = hashlib.file_digest(out, "sha256")
                    out.seek(offset)
                    out.write(data)
                    sha.update(data)
                    if offset + len(data) < total:
                        self.hashes[blob] = (offset + len(data), sha)
                        return
                    out.flush()
                    os.fsync(out.fileno())
                actual = sha.hexdigest()
                if expected and actual != expected:
                    raise Refused(HTTPStatus.CONFLICT, "upload checksum mismatch")
                db.execute("delete from uploads where blob=?", (blob,))
                db.execute(
                    "delete from entries where person=? and generation=? and path=?",
                    key,
                )
                db.execute(
                    "insert into entries values (?,?,?,?,?,?,?,?,?)",
                    (
                        person,
                        path,
                        gen,
                        blob,
                        total,
                        mtime,
                        0o600 | (mode & 0o155),
                        actual,
                        h.clock(),
                    ),
                )
            except BaseException:
                if not pending:
                    part.unlink(missing_ok=True)
                raise

    def delivery(self, row: Any) -> str:
        receipt = self.hub.one(
            "select verified from deliveries where job=? and attempt=?",
            row["id"],
            row["attempt"],
        )
        if receipt and receipt["verified"] is not None:
            return "verified"
        if row["state"] in ("starting", "running"):
            return "uploading" if receipt else ""
        return (
            "incomplete"
            if receipt or row["reason"].startswith("results incomplete")
            else ""
        )

    def final(self, row: Any) -> bool:
        return bool(
            self.hub.one(
                "select 1 from deliveries where job=? and attempt=? and verified is not null",
                row["id"],
                row["attempt"],
            )
        )

    def publish(self, token: str, body: dict[str, Any]) -> None:
        if body.get("begin") is True:
            with self.hub.change() as db:
                row = self.hub.token_job(token)
                if not row:
                    raise Refused(HTTPStatus.GONE, "attempt closed")
                db.execute(
                    "insert or ignore into deliveries values (?,?,?,null)",
                    (row["id"], row["attempt"], self.hub.clock()),
                )
            return
        files = body.get("files")
        if not isinstance(files, dict) or not all(
            isinstance(x, str) for x in files.values()
        ):
            raise bad("expected a file manifest")
        final = body.get("final") is True
        manifest = fingerprint(files)
        h = self.hub
        with h.change() as db:
            row = h.token_job(token)
            if not row:
                raise Refused(HTTPStatus.GONE, "attempt closed")
            job, person = row["id"], row["owner"]
            folder = f"jobs/{job}"
            bounds = (person, *prefix(folder))
            if not final and self.delivery(row):
                raise Refused(HTTPStatus.CONFLICT, "final upload in progress")
            current = h.one(
                "select * from checkpoints where job=? and generation=''", job
            )
            if (
                current
                and current["manifest"] == manifest
                and current["attempt"] == row["attempt"]
                and bool(current["final"]) == final
            ):
                return
            if self.final(row):
                raise Refused(HTTPStatus.CONFLICT, "results already final")
            available = {
                (f["path"], f["sha256"]): f
                for f in h.all(
                    "select * from entries where person=? and path>=? and path<? and generation in ('',?)",
                    *bounds,
                    stage(row),
                )
            }
            selected = []
            for path, sha in files.items():
                entry = available.get((path, sha))
                if not entry or any(
                    str(p) in files for p in PurePosixPath(path).parents
                ):
                    raise Refused(HTTPStatus.CONFLICT, f"incomplete manifest: {path}")
                selected.append(entry)
            if not current or current["manifest"] != manifest:
                db.execute(
                    "delete from checkpoints where job=? and generation='previous'",
                    (job,),
                )
                db.execute(
                    "update checkpoints set generation='previous' where job=?", (job,)
                )
                db.execute(
                    "delete from entries where person=? and path>=? and path<? and generation='previous'",
                    bounds,
                )
                db.execute(
                    "update entries set generation='previous' where person=? and path>=? and path<? and generation=''",
                    bounds,
                )
                db.executemany(
                    "insert into entries values (:person,:path,'',:blob,:size,:mtime,:mode,:sha256,:updated)",
                    [dict(f) for f in selected],
                )
            db.execute(
                "delete from entries where person=? and generation=?",
                (person, stage(row)),
            )
            if final:
                db.execute(
                    "insert into deliveries values (?,?,?,?) on conflict(job,attempt) do update set verified=excluded.verified",
                    (job, row["attempt"], h.clock(), h.clock()),
                )
            db.execute(
                "insert or replace into checkpoints values (?,'',?,?,?,?,?,?)",
                (
                    job,
                    row["attempt"],
                    h.clock(),
                    int(final),
                    len(files),
                    sum(f["size"] for f in selected),
                    manifest,
                ),
            )

    def checkpoints(self, row: Any, restore: bool) -> list[dict[str, Any]]:
        h = self.hub
        job = row["id"]
        with h.change() as db:
            if restore:
                if not h.one(
                    "select 1 from jobs where id=? and state not in ('starting','running')",
                    job,
                ):
                    raise Refused(HTTPStatus.CONFLICT, "job is active")
                if not h.one(
                    "select 1 from checkpoints where job=? and generation='previous'",
                    job,
                ):
                    raise Refused(HTTPStatus.NOT_FOUND, "no previous checkpoint")
                for old, new in (("", "swap"), ("previous", ""), ("swap", "previous")):
                    db.execute(
                        "update checkpoints set generation=? where job=? and generation=?",
                        (new, job, old),
                    )
                    db.execute(
                        "update entries set generation=? where person=? and path>=? and path<? and generation=?",
                        (new, row["owner"], *prefix(f"jobs/{job}"), old),
                    )
            return [
                {
                    **dict(item),
                    "generation": item["generation"] or "current",
                    "final": bool(item["final"]),
                }
                for item in h.all(
                    "select generation,attempt,created,final,files,bytes from checkpoints where job=? order by generation",
                    job,
                )
            ]

"""Run the scheduled importer and report durable, observable progress."""

import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

# Tag writes on tank/media stay pinned by its 7 daily snapshots, so a full
# library pass consumes pool space for a week. Stop well before the shared
# pool fills; saved progress resumes on a later night.
MIN_FREE_BYTES = 800 * 10**9
POLL_SECONDS = 60
STOP_GRACE_SECONDS = 300
# Quiet mode records the albums it skips, so a normal night examines only
# new directories. Re-matching the ~4,150 skipped albums every night took
# 9-15 hours of MusicBrainz lookups for about one new match a night
# (2026-12-23); on this day of each month they are retried instead, and
# the retry continues on following nights until it completes.
RETRY_DAY = 1


def counts(database: Path) -> dict[str, int]:
    if not database.exists():
        return {"tracks": 0, "albums": 0}
    with sqlite3.connect(
        database.resolve().as_uri() + "?mode=ro", uri=True
    ) as connection:
        return {
            name: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for name, table in (("tracks", "items"), ("albums", "albums"))
        }


def skipped_albums(
    log: Path, database: Path, retried_from: int | None = None
) -> list[str]:
    """Skip-log entries whose albums exist and are still not imported.

    An entry keeps the log's "; "-joined form, so beets retries a multi-disc
    album as one album. Already imported albums are left out: re-importing
    them without incremental state would match them a second time. Entries
    logged from byte ``retried_from`` on were already retried in this
    pass and are left out too.
    """
    if not log.exists():
        return []
    imported: set[str] = set()
    if database.exists():
        with sqlite3.connect(
            database.resolve().as_uri() + "?mode=ro", uri=True
        ) as connection:
            for (path,) in connection.execute("SELECT path FROM items"):
                if isinstance(path, bytes):
                    path = os.fsdecode(path)
                imported.add(os.path.dirname(path))
    content = log.read_bytes()
    end = len(content) if retried_from is None else min(retried_from, len(content))

    def skips(data: bytes) -> dict[str, None]:
        entries: dict[str, None] = {}
        # beets reads the retry file as UTF-8, so undecodable lines are dropped.
        for line in data.decode(errors="replace").splitlines():
            if line.startswith("skip ") and "�" not in line:
                entries[line.removeprefix("skip ")] = None
        return entries

    retried = skips(content[end:])
    return [
        entry
        for entry in skips(content[:end])
        if entry not in retried
        and any(os.path.isdir(path) for path in entry.split("; "))
        and not any(path in imported for path in entry.split("; "))
    ]


def free_bytes(path: Path) -> int:
    stats = os.statvfs(path)
    return stats.f_bavail * stats.f_frsize


def import_until_low_space(
    command: list[str], directory: Path
) -> tuple[int | None, str | None]:
    """Run the importer; interrupt cleanly on low space or SIGTERM (node drain)."""
    interrupted: list[str] = []
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL)
    previous_sigterm = signal.getsignal(signal.SIGTERM)

    def handle_sigterm(_signum: int, _frame: object) -> None:
        interrupted.append("paused_node_drain")
        process.send_signal(signal.SIGINT)

    signal.signal(signal.SIGTERM, handle_sigterm)
    try:
        while True:
            try:
                rc = process.wait(timeout=POLL_SECONDS)
                return rc, (interrupted[0] if interrupted else None)
            except subprocess.TimeoutExpired:
                if interrupted:
                    break
                if free_bytes(directory) >= MIN_FREE_BYTES:
                    continue
                interrupted.append("paused_low_space")
                print(json.dumps({"event": "beets_low_space_stop"}), flush=True)
                process.send_signal(signal.SIGINT)
                break
        try:
            process.wait(timeout=STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        return process.returncode, interrupted[0]
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)


def run(config_path: Path, paths: list[str], today: int | None = None) -> int:
    """Hold one lock per library: Kubernetes does not count a manually created
    Job as an active CronJob run, so its Forbid policy cannot stop an overlap."""
    database = Path(yaml.safe_load(config_path.read_text())["library"])
    database.parent.mkdir(parents=True, exist_ok=True)
    with (database.parent / "nightly.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"event": "beets_already_running"}), flush=True)
            return 0
        return run_import(config_path, paths, today)


def run_import(config_path: Path, paths: list[str], today: int | None) -> int:
    config = yaml.safe_load(config_path.read_text())
    directory = Path(config["directory"])
    database = Path(config["library"])
    state = Path(config["statefile"])
    state.parent.mkdir(parents=True, exist_ok=True)
    before = counts(database)
    command: list[str] | None = ["beet", "-c", str(config_path), "import", "--quiet"]
    # A retry pass can outlast a night or be cut short by a node drain; it
    # continues on later nights from where the import log says it stopped.
    pending = database.parent / "retry-pending.json"
    import_log = Path(config["import"]["log"])
    if not paths and (pending.exists() or (today or datetime.now().day) == RETRY_DAY):
        mode = "retry_skipped"
        if pending.exists():
            retried_from = json.loads(pending.read_text())["log_offset"]
        else:
            retried_from = import_log.stat().st_size if import_log.exists() else 0
            pending.write_text(json.dumps({"log_offset": retried_from}) + "\n")
        retry = skipped_albums(import_log, database, retried_from)
        retry_log = database.parent / "retry-skipped.log"
        retry_log.write_text(
            "".join(f"skip {entry}\n" for entry in retry), encoding="utf-8"
        )
        # beets refuses an import with no paths; nothing to retry is success.
        command = (
            command + ["--noincremental", "--from-logfile", str(retry_log)]
            if retry
            else None
        )
    else:
        mode = "new_albums"
        command += ["--resume", *(paths or [str(directory)])]
    print(
        json.dumps({"event": "beets_start", "mode": mode, "before": before}),
        flush=True,
    )
    if command is None:
        returncode, pause_reason = 0, None
    elif free_bytes(directory) < MIN_FREE_BYTES:
        returncode, pause_reason = None, "paused_low_space"
    else:
        returncode, pause_reason = import_until_low_space(command, directory)
    after = counts(database)
    if pause_reason:
        code, status = 0, pause_reason
    else:
        code = returncode or (1 if after["tracks"] == 0 else 0)
        status = "failed" if code else "completed"
    if mode == "retry_skipped" and status == "completed":
        pending.unlink(missing_ok=True)
    summary = {
        "event": "beets_summary",
        "finished_at": datetime.now(UTC).isoformat(),
        "status": status,
        "mode": mode,
        "before": before,
        "after": after,
        "added": {key: after[key] - before[key] for key in before},
        "import_exit_code": returncode,
        "free_bytes": free_bytes(directory),
    }
    (database.parent / "last-run.json").write_text(json.dumps(summary) + "\n")
    print(json.dumps(summary), flush=True)
    if status == "failed" and not returncode:
        print(
            "beets imported no tracks into an empty library; inspect import.log and matching configuration",
            file=sys.stderr,
        )
    return code


if __name__ == "__main__":
    sys.exit(run(Path("/config/config.yaml"), sys.argv[1:]))

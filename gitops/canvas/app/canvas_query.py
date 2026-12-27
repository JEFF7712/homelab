"""Shared, allowlisted query contract for the read-only snapshot."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import canvas_data as data

Row = dict[str, Any]
Error = data.CanvasLookupError


@dataclass(frozen=True)
class Table:
    scope: str
    description: str
    defaults: str
    extra: str
    dates: str
    filters: str = ""

    @property
    def fields(self) -> list[str]:
        return (self.defaults + " " + self.extra).split()


TABLES = {
    "query_assignments": Table(
        "coursework",
        "Assignments including undated work. Use ids for batches.",
        "course id name due_at state completion",
        "course_id missing group group_weight points_possible submission_platform requires_student_action action_needed_now assignment_requires_student_work action_reason platform_source requires_canvas_submission instructions links unlock_at lock_at url updated_at",
        "due_at updated_at unlock_at lock_at",
        "state completion submission_platform group missing action_needed_now",
    ),
    "query_submissions": Table(
        "grades",
        "One latest submission state per assignment, including unsubmitted work. Select comments and rubric for feedback.",
        "course id name state submitted_at score points_possible",
        "course_id grade graded_at due_at late missing excused attempt workflow_state comments rubric submission_attachments url",
        "submitted_at graded_at due_at",
        "state workflow_state late missing excused",
    ),
    "query_events": Table(
        "coursework",
        "Course calendar events by start time. Set include_exams to add dates discovered in course materials.",
        "course id event_id title date start_at end_at location url",
        "course_id all_day body kind primary_source corroborating_source_count applicable_sections applies_to_student confidence due_at",
        "start_at end_at",
        "location all_day kind",
    ),
    "query_files": Table(
        "files",
        "File metadata across courses. Filter types by any file label, including lecture and reference.",
        "course id name types updated_at",
        "course_id folder content_type size cached url",
        "updated_at",
        "types folder content_type cached",
    ),
    "query_announcements": Table(
        "communication",
        "Cached announcements. Select body for full visible text.",
        "course id title posted_at",
        "course_id author body url",
        "posted_at",
        "author",
    ),
    "query_assignment_history": Table(
        "coursework",
        "Observed assignment changes. Filter by assignment ids or changed field. Times reflect sync observations.",
        "course id name at field before after",
        "course_id url",
        "at",
        "field",
    ),
}

PAGE = {
    "offset": {"type": "integer", "minimum": 0, "default": 0},
    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
    "snapshot_at": {
        "type": "string",
        "description": "Pass synced_at from page one to reject paging across a refresh.",
    },
}


def schema(properties: Row, *required: str) -> Row:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def array(kind: str, **kwargs: Any) -> Row:
    return {
        "type": "array",
        "items": {"type": kind, **kwargs},
        "minItems": 1,
        "maxItems": 100,
    }


OPTIONS = {
    "state": [
        "graded",
        "graded_hidden",
        "submitted_ungraded",
        "excused",
        "unpublished",
        "missing",
        "past_due_unknown",
        "upcoming",
    ],
    "completion": ["done", "not_done", "unknown"],
    "field": [
        "due_at",
        "name",
        "points_possible",
        "lock_at",
        "unlock_at",
        "allowed_attempts",
        "instructions",
        "rubric",
    ],
    "types": list(data.FILE_TYPES),
}


def tool(name: str, table: Table) -> Row:
    dates = table.dates.split()
    props = {
        "courses": {
            **array("string"),
            "description": "Course codes, names or IDs. Defaults to active academic courses. Explicit IDs allow archives.",
        },
        "ids": array("integer"),
        "fields": {
            **array("string", enum=table.fields),
            "default": table.defaults.split(),
        },
        "where": schema(
            {
                key: array(
                    "boolean"
                    if key
                    in {
                        "late",
                        "missing",
                        "excused",
                        "all_day",
                        "cached",
                        "action_needed_now",
                    }
                    else "string",
                    **({"enum": OPTIONS[key]} if key in OPTIONS else {}),
                )
                for key in table.filters.split()
            }
        ),
        "date_field": {"type": "string", "enum": dates, "default": dates[0]},
        "since": {
            "type": "string",
            "description": "Inclusive ISO timestamp (UTC if no offset)",
        },
        "before": {"type": "string", "description": "Exclusive ISO timestamp"},
        "sort_by": {
            "type": "string",
            "enum": [*dates, "id", "title" if "title" in table.fields else "name"],
            "description": "Defaults to date_field",
        },
        "descending": {"type": "boolean", "default": False},
        **PAGE,
    }
    if name == "query_events":
        props["ids"]["items"] = {"type": ["integer", "string"]}
        props["include_exams"] = {
            "type": "boolean",
            "default": False,
            "description": "Include applicable exams found in syllabus and pages. Use string event_id values in ids to retrieve inferred exams or native events.",
        }
    return {
        "name": name,
        "description": table.description
        + " where combines filters with AND, values within each filter with OR. Nulls sort last.",
        "inputSchema": schema(props),
    }


TOOLS = [tool(name, table) for name, table in TABLES.items()]


def validate(value: Any, spec: Row, path: str = "arguments") -> None:
    """Validate the small schema subset used by the composable tools."""
    kind = spec["type"]
    if isinstance(kind, list):
        if (
            type(value) not in (int, str)
            or isinstance(value, str)
            and not value.strip()
        ):
            raise Error(f"{path} must be an integer or a nonempty string")
        return
    expected = {
        "object": dict,
        "array": list,
        "string": str,
        "integer": int,
        "boolean": bool,
    }[kind]
    if type(value) is not expected:
        raise Error(f"{path} must be {kind}")
    if "enum" in spec and value not in spec["enum"]:
        raise Error(f"invalid {path}: {value}")
    if kind == "object":
        for field in spec["required"]:
            if field not in value:
                raise Error(f"missing {path}.{field}")
        for key, item in value.items():
            if key not in spec["properties"]:
                raise Error(f"unknown {path}.{key}")
            validate(item, spec["properties"][key], f"{path}.{key}")
    elif kind == "array":
        if not spec["minItems"] <= len(value) <= spec["maxItems"]:
            raise Error(f"invalid number of items for {path}")
        for item in value:
            validate(item, spec["items"], path)
    elif kind == "integer" and not spec.get("minimum", value) <= value <= spec.get(
        "maximum", value
    ):
        raise Error(f"{path} out of range")
    elif kind == "string" and not value.strip():
        raise Error(f"{path} cannot be blank")


def page(rows: list[Row], args: Row, snapshot: Row) -> Row:
    if "snapshot_at" in args and args["snapshot_at"] != snapshot.get("synced_at"):
        raise Error("Snapshot changed. Restart at offset 0 with the new synced_at.")
    offset = args.get("offset", 0)
    end = offset + args.get("limit", 25)
    return {
        "total": len(rows),
        "next_offset": end if end < len(rows) else None,
        "rows": rows[offset:end],
    }


def _rows(
    name: str,
    snapshot: Row,
    c: Row,
    now: dt.datetime,
    include_exams: bool,
    file_text: data.FileText | None,
) -> Iterator[Row]:
    if name == "query_files":
        for f in c.get("files", []):
            yield {
                **f,
                "name": f.get("display_name"),
                "types": data.file_types(f, c),
                "cached": bool(f.get("local_path")),
                "url": data.file_url(snapshot, c, f["id"]),
            }
    elif name in {"query_events", "query_announcements"}:
        contexts = {}
        if name == "query_events" and include_exams:
            exams = data.exam_schedule(
                snapshot, now, str(c["id"]), include_past=True, file_text=file_text
            )["exams"]
            contexts = data.exam_contexts(exams)
            for exam in exams:
                if any(src["kind"] == "calendar" for src in exam["sources"]) or (
                    exam["applicable_sections"]
                    and exam["applies_to_student"] is not True
                ):
                    continue
                yield {**exam, "id": exam["event_id"]}
        for item in c.get(
            "calendar" if name == "query_events" else "announcements", []
        ):
            context = contexts.get(("calendar", item.get("id")), {})
            yield {
                **context,
                **item,
                "event_id": data.calendar_id(c["id"], item["id"])
                if "id" in item
                else None,
                "kind": "exam"
                if data.EXAM.search(item.get("title") or "")
                else "event",
                "location": item.get("location_name") or context.get("location"),
                "url": item.get("html_url") or context.get("url"),
            }
    elif name == "query_assignment_history":
        yield from c.get("assignment_history", [])
        for e in c.get("deadline_changes", []):
            yield {
                "id": e["assignment_id"],
                "name": e["title"],
                "at": e["at"],
                "field": "due_at",
                "before": e["previous_due_at"],
                "after": e["due_at"],
                "url": e.get("url"),
            }
    else:
        missing = {
            a["id"]
            for a in snapshot.get("missing", [])
            if a.get("course_id") == c["id"]
        }
        seen = set()
        for group in c.get("assignment_groups", []):
            for a in group.get("assignments", []):
                seen.add(a["id"])
                row = {
                    **a,
                    "group": group.get("name"),
                    "group_weight": group.get("group_weight"),
                    "url": a.get("html_url"),
                }
                sub = a.get("submission") or {}
                row["_assignment"] = a
                if name == "query_submissions":
                    row.update(sub)
                    row["id"] = a["id"]
                    row["comments"] = (a.get("feedback") or {}).get("comments", [])
                row["state"] = data.assignment_state(a, now)
                row["missing"] = bool(sub.get("missing") or a["id"] in missing)
                if row["missing"] and row["state"] in {"upcoming", "past_due_unknown"}:
                    row["state"] = "missing"
                yield row
        # Missing submissions may be visible even when assignments are not.
        for item in snapshot.get("missing", []):
            if item.get("course_id") == c["id"] and item["id"] not in seen:
                yield {
                    **item,
                    "state": "missing",
                    "missing": True,
                    "completion": "unknown",
                    "url": item.get("html_url"),
                }


def _enrich(row: Row, fields: set[str], c: Row, now: dt.datetime) -> None:
    """Parse rich content only for fields needed at this stage of a query."""
    if "body" in fields:
        row["body"] = data.html_to_text(row.get("message") or row.get("description"))
    a = row.get("_assignment")
    if not a:
        return
    if "rubric" in fields:
        row["rubric"] = data.assignment_detail(c, a, now)["rubric"]
    if "instructions" in fields:
        row["instructions"] = data.html_to_text(a.get("description"))
    if "links" in fields:
        row["links"] = data.html_links(a.get("description"))
    if (
        fields.intersection(
            {
                "completion",
                "submission_platform",
                "requires_student_action",
                "action_needed_now",
                "action_reason",
                "assignment_requires_student_work",
                "platform_source",
                "requires_canvas_submission",
            }
        )
        and "completion" not in row
    ):
        status = data.work_status(a, now, c)
        status.pop("state")
        row.update(status)


def query(
    name: str,
    args: Row,
    snapshot: Row,
    now: dt.datetime,
    file_text: data.FileText | None = None,
) -> Row:
    table = TABLES[name]
    fields = args.get("fields", table.defaults.split())
    dates = table.dates.split()
    date = args.get("date_field", dates[0])
    sort = args.get("sort_by", date)
    since, before = (
        data.parse_time(args.get("since")),
        data.parse_time(args.get("before")),
    )
    if since and before and since >= before:
        raise Error("since must precede before")
    if "courses" in args:
        selected = [data.find_course(snapshot, q) for q in args["courses"]]
    else:
        selected = [
            c
            for c in snapshot["courses"]
            if data.is_academic(c) and not c.get("archived")
        ]
    courses = {c["id"]: c for c in selected}
    rows = []
    where = args.get("where", {})
    ids = set(args.get("ids", []))
    for cid, c in courses.items():
        for row in _rows(
            name,
            snapshot,
            c,
            now,
            args.get("include_exams", False) or any(isinstance(i, str) for i in ids),
            file_text,
        ):
            if ids and row.get("id") not in ids and row.get("event_id") not in ids:
                continue
            if since or before:
                stamp = row.get(date)
                if stamp is None and date == "start_at":
                    stamp = row.get("date")  # a date-only exam has no start_at
                at = data.parse_time(stamp)
                if not at or (since and at < since) or (before and at >= before):
                    continue
            if where:
                _enrich(row, set(where), c, now)
            if any(
                not any(
                    v in values
                    for v in (row[key] if key == "types" else [row.get(key)])
                )
                for key, values in where.items()
            ):
                continue
            rows.append({**row, "course": c.get("course_code"), "course_id": cid})

    def order(row: Row) -> Any:
        value = row[sort]
        if sort == "id" and name == "query_events":
            return _event_order(value)
        return (
            data.parse_time(value)
            if sort in dates
            else value.casefold()
            if isinstance(value, str)
            else value
        )

    def _event_order(value: int | str) -> tuple[bool, int | str]:
        return (isinstance(value, str), value)

    rows.sort(
        key=lambda r: (
            r["course_id"],
            _event_order(r.get("id") or 0),
            r.get("field", ""),
        )
    )
    ordered = sorted(
        (r for r in rows if r.get(sort) is not None),
        key=order,
        reverse=args.get("descending", False),
    )
    ordered.extend(r for r in rows if r.get(sort) is None)
    result = page(ordered, args, snapshot)
    for row in result["rows"]:
        _enrich(row, set(fields), courses[row["course_id"]], now)
    result["rows"] = [{field: r.get(field) for field in fields} for r in result["rows"]]
    # ID lookups report failures in relevant sources even when an item is absent.
    sources = {
        "query_assignments": {"assignments"},
        "query_submissions": {"assignments", "feedback"},
        "query_assignment_history": {"assignments"},
        "query_announcements": {"announcements"},
        "query_events": {
            "calendar",
            "sections",
            "assignments",
            "pages",
            "files",
            "linked pages",
            "linked files",
        },
        "query_files": {
            "files",
            "folders",
            "module items",
            "modules",
            "linked files",
            "linked pages",
            "pages",
        },
    }[name]
    scope = set(courses)
    if ids:
        # Found items and course-prefixed string IDs name their courses; an
        # unresolved numeric ID could be in any selected course.
        found = {r.get("id") for r in rows} | {r.get("event_id") for r in rows}
        unresolved = ids - found
        if not any(isinstance(i, int) for i in unresolved):
            scope = {r["course_id"] for r in rows} | {
                int(head)
                for i in unresolved
                if (head := str(i).partition(":")[0]).isdigit()
            }
    errors = {}
    for cid, c in courses.items():
        if cid not in scope:
            continue
        relevant = {
            key: value
            for key, value in (c.get("errors") or {}).items()
            if not ids or key in sources
        }
        if relevant:
            errors[str(cid)] = relevant
    result["errors"] = errors
    return result

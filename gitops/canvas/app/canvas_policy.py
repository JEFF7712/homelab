"""Conservative, source-attributed policy extraction and exam reconciliation."""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from typing import Any

import canvas_data as data

Row = dict[str, Any]
_RANGE = re.compile(r"\[\s*(\d+)\s*,\s*(\d+)\s*[)\]]\s*([A-F]{1,2})\b")
_COMPONENT = re.compile(
    r"(?im)^\s*(homework|assignments|problem sets|midterm(?: exam)?\s*\d+|exam\s*#?\s*\d+|final exam)\s*(?:\(best (\d+) of (\d+)\))?\s*:\s*(\d+(?:\.\d+)?)\s*%\s*$"
)


POLICY_VERSION = 3
_LETTERS = ("A", "AB", "B", "BC", "C", "D")
_PERCENT = r"(\d{1,3}(?:\.\d{1,2})?)\s*%"
_SCALE_ROW = re.compile(
    r"(?<!\w)(AB|BC|A|B|C|D)\s*:?\s*(?:(≥|>=)\s*)?"
    + _PERCENT
    + r"(?:\s*(?:[-–—−]|to)\s*"
    + _PERCENT
    + r")?",
    re.IGNORECASE,
)


def _percentage_table(text: str) -> Row:
    """Accept a complete contiguous table with consistent endpoint precision."""
    rows = list(_SCALE_ROW.finditer(text))
    if tuple(row[1].upper() for row in rows) != _LETTERS:
        return {}
    result = {}
    upper = Decimal(100)
    end = rows[0].start()
    for row in rows:
        letter, minimum, low, high = row.groups()
        if text[end : row.start()].strip(" \t\r\n,;|") or bool(minimum) == bool(high):
            return {}
        if minimum != rows[0][2] or not 0 < Decimal(low) < upper:
            return {}
        if high:
            limit = Decimal(high)
            step = Decimal(1).scaleb(-len(high.partition(".")[2]))
            if limit != (upper - step if result else upper) or limit < Decimal(low):
                return {}
        upper = Decimal(low)
        result[letter.upper()] = float(upper)
        end = row.end()
    return result


def _cutoffs(text: str) -> Row:
    matches = _RANGE.findall(text)
    if not matches:
        return _percentage_table(text)
    if not re.search(r"grade (?:lines|cutoffs|thresholds)", text, re.IGNORECASE):
        return {}
    high = 100
    values = {}
    for upper, lower, letter in matches:
        if int(upper) != high or int(lower) >= high or letter in values:
            return {}
        high = int(lower)
        values[letter] = high
    if list(values) != ["A", "AB", "B", "BC", "C", "D", "F"] or values.pop("F") != 0:
        return {}
    return values


def _component_policy(course: Row, text: str) -> Row:
    components = _COMPONENT.findall(text)
    if not components or sum(float(v) for *_, v in components) != 100:
        return {}
    groups = {
        g["name"]: g for g in course.get("assignment_groups", []) if g.get("name")
    }
    if len({data._norm(name) for name in groups}) != len(
        course.get("assignment_groups", [])
    ):
        return {}
    weights: dict[str, float] = {}
    rules = {}
    exams = []
    labels = set()
    for label, kept, total, value in components:
        normalized = data._norm(label).replace("midtermexam", "midterm")
        if normalized in labels:
            return {}
        labels.add(normalized)
        candidates = [
            name
            for name in groups
            if data._norm(name).replace("midtermexam", "midterm") == normalized
        ]
        if not candidates and normalized.startswith("exam") and "Exams" in groups:
            candidates = ["Exams"]
            exams.append((label, float(value)))
        if not candidates and normalized == "problemsets" and "Assignments" in groups:
            candidates = ["Assignments"]
        if len(candidates) != 1:
            return {}
        name = candidates[0]
        items = [a for a in groups[name]["assignments"] if data._counted(a)]
        if kept:
            if (
                not 0 < int(kept) < int(total) == len(items)
                or len({a["points_possible"] for a in items}) != 1
            ):
                return {}
            rules[name] = {"drop_lowest": int(total) - int(kept)}
        weights[name] = weights.get(name, 0) + float(value)
    if any(
        name not in weights
        and (g.get("group_weight") or any(data._counted(a) for a in g["assignments"]))
        for name, g in groups.items()
    ):
        return {}
    future = []
    if exams:
        items = [a for a in groups["Exams"]["assignments"] if data._counted(a)]
        if (
            len({weight for _, weight in exams}) != 1
            or len({a["points_possible"] for a in items}) != 1
        ):
            return {}
        known = {data._norm(a["name"]) for a in items}
        if not known.issubset({data._norm(label) for label, _ in exams}) or len(
            known
        ) != len(items):
            return {}
        for label, _ in exams:
            if data._norm(label) not in known:
                if any(
                    data._norm(a["name"]) == data._norm(label)
                    for g in groups.values()
                    for a in g["assignments"]
                ):
                    # An unpublished or zero-point placeholder is already in Canvas.
                    return {}
                future.append(
                    {
                        "name": label,
                        "group": "Exams",
                        "points": items[0]["points_possible"],
                    }
                )
    return {"group_weights": weights, "group_rules": rules, "future_work": future}


def extract(snapshot: Row, course: Row, file_text: data.FileText) -> Row:
    sources: list[tuple[Row, str]] = [
        (
            {
                "kind": "syllabus",
                "url": f"{snapshot.get('base_url') or data.DEFAULT_BASE_URL}/courses/{course['id']}/assignments/syllabus",
            },
            data.html_to_text(
                re.sub(
                    r"</t[dh]>",
                    r"\g<0> ",
                    course.get("syllabus_html") or "",
                    flags=re.IGNORECASE,
                )
            ),
        )
    ]
    # Some courses keep the syllabus as a page, such as "Policies and Grading".
    for p in course.get("pages", []):
        if p.get("url") and re.search(
            r"\b(?:syllab\w*|grading|polic(?:y|ies))\b",
            p.get("title") or "",
            re.IGNORECASE,
        ):
            sources.append(
                (
                    {
                        "kind": "page",
                        "page": p["url"],
                        "title": p.get("title"),
                        "url": data.page_url(snapshot, course, p["url"]),
                    },
                    data.html_to_text(
                        re.sub(
                            r"</t[dh]>",
                            r"\g<0> ",
                            p.get("body") or "",
                            flags=re.IGNORECASE,
                        )
                    ),
                )
            )
    for f in course.get("files", []):
        if (
            f.get("cache_stale")
            or "syllab" not in (f.get("display_name") or "").lower()
        ):
            continue
        for number, text in enumerate(file_text(f) or [], 1):
            sources.append(
                (
                    {
                        "file_id": f["id"],
                        "page_number": number,
                        "url": data.file_url(snapshot, course, f["id"]),
                    },
                    text,
                )
            )
    findings: dict[str, list[Row]] = {}
    for source, text in sources:
        flat = " ".join(text.split())
        targets = _cutoffs(flat)
        if targets:
            findings.setdefault("targets", []).append(
                {
                    "value": targets,
                    "source": source,
                    "may_lower": bool(
                        re.search(
                            r"may be lowered|may (?:lead us to )?lower",
                            flat,
                            re.IGNORECASE,
                        )
                    ),
                }
            )
        components = _component_policy(course, text)
        if components:
            findings.setdefault("components", []).append(
                {"value": components, "source": source}
            )
        if re.search(
            r"\bhomework\b.{0,220}\bsubmitted (?:on|through|via) gradescope\b",
            flat,
            re.IGNORECASE,
        ):
            findings.setdefault("homework_platform", []).append(
                {"value": "gradescope", "source": source}
            )
    result: Row = {"conflicts": []}
    for key, rows in findings.items():
        if all(row["value"] == rows[0]["value"] for row in rows):
            result[key] = rows[0]
            if key == "targets":
                result[key]["may_lower"] = any(r["may_lower"] for r in rows)
        else:
            result["conflicts"].append(key)
    return result


def _exam_key(name: str) -> str:
    match = re.search(r"\b(exam|midterm)\s*#?\s*(\d+)\b", name, re.IGNORECASE)
    if (
        re.search(r"\bfinal\s+(?:exam|examination)\b", name, re.IGNORECASE)
        or data._norm(name) == "final"
    ):
        return "final"
    return data._norm(match[0]) if match else ""


def unresolved(
    course: Row,
    exams: list[Row],
    future: list[Row],
    weights: Row | None,
    now: dt.datetime,
) -> list[Row]:
    candidates = []
    for group in course.get("assignment_groups", []):
        name = group.get("name") or ""
        if (weights or course.get("apply_group_weights")) and not (weights or {}).get(
            name, group.get("group_weight")
        ):
            continue
        if not group.get("assignments") and (
            weights or course.get("apply_group_weights")
        ):
            candidates.append({"name": name})
        for a in group.get("assignments", []):
            if data._counted(a) and data.assignment_state(a, now) == "upcoming":
                candidates.append(a)
    candidates.extend(future)
    missing = []
    for exam in exams:
        if exam["kind"] == "makeup exam" or exam.get("applies_to_student") is False:
            continue
        if (stop := data.parse_time(exam.get("end_at"))) and stop < now:
            continue
        ids = {s["assignment_id"] for s in exam["sources"] if s.get("assignment_id")}
        key = _exam_key(exam["title"]) or exam.get("exam_type")
        for i, a in enumerate(candidates):
            due = data.parse_time(a.get("due_at"))
            same_day = (
                not due
                or due.astimezone(data.CENTRAL).date().isoformat() == exam["date"]
            )
            if a.get("id") in ids or (same_day and key and _exam_key(a["name"]) == key):
                candidates.pop(i)
                break
        else:
            missing.append(
                {
                    k: exam.get(k)
                    for k in (
                        "date",
                        "title",
                        "confidence",
                        "primary_source",
                        "corroborating_source_count",
                    )
                }
            )
    return missing


def project(
    snapshot: Row, course: Row, args: Row, now: dt.datetime, file_text: data.FileText
) -> Row:
    policy = course.get("grading_policy")
    if policy is None or course.get("grading_policy_version") != POLICY_VERSION:
        policy = extract(snapshot, course, file_text)
    components = policy.get("components", {}).get("value", {})
    targets = args.get("targets") or policy.get("targets", {}).get("value")
    manual = any(
        args.get(k) is not None for k in ("group_weights", "future_work", "group_rules")
    )
    auto = not manual and bool(components)
    weights = args.get("group_weights") if manual else components.get("group_weights")
    rules = args.get("group_rules") if manual else components.get("group_rules")
    future = (
        args.get("future_work") if manual else components.get("future_work")
    ) or []
    result = data.project_grade(
        course,
        targets,
        future,
        weights,
        rules,
        now,
        args.get("assignment_scores"),
        args.get("group_scores"),
    )
    result["policy"] = {
        "targets": targets or data.DEFAULT_TARGETS,
        "target_source": "caller"
        if args.get("targets")
        else policy.get("targets", {}).get("source", "fallback scale"),
        "components_source": "caller"
        if manual
        else policy["components"]["source"]
        if auto
        else "Canvas",
        "conflicts": policy["conflicts"],
    }
    may_lower = not args.get("targets") and policy.get("targets", {}).get("may_lower")
    if may_lower:
        result["notes"].append(
            "These are guaranteed cutoffs. The instructor may lower them."
        )
    if auto and future:
        result["inferred_future_work"] = future
        result["notes"].append(
            "Equal exam weights are explicit. Raw points for missing exams are inferred from posted exams."
        )
        result["notes"] = [
            n
            for n in result["notes"]
            if not n.startswith("Includes future work you supplied")
        ]
    schedule = data.exam_schedule(snapshot, now, str(course["id"]), file_text=file_text)
    pending = unresolved(course, schedule["exams"], future, weights, now)
    result["unresolved_future_work"] = pending
    if pending:
        result["requires_future_work"] = True
        result["notes"].append(
            "Scheduled exams are missing from the model. Verify their grade contribution before drawing conclusions."
        )
    incomplete = bool(
        pending
        or result["requires_future_work"]
        or result["assignment_coverage"]["error"]
        or ("components" in policy["conflicts"] and not manual)
        or ("targets" in policy["conflicts"] and not args.get("targets"))
    )
    if incomplete or not targets or (auto and future):
        result["projection_complete"] = False

    field = (
        "needed_average_on_unscored_percent"
        if result["has_unknown_scores"]
        else "needed_average_on_remaining_percent"
    )
    values = result[field] or {}
    result["target_results"] = []
    for letter, cutoff in result["policy"]["targets"].items():
        value = values.get(letter)
        status = (
            "insufficient_data"
            if incomplete or value is None
            else "secured"
            if value == "secured"
            else "unreachable_under_assumptions"
            if value == "out of reach"
            else "attainable"
        )
        result["target_results"].append(
            {
                "target": letter,
                "cutoff": cutoff,
                "status": status,
                "required_score": value if status == "attainable" else None,
            }
        )
    if incomplete:
        result["diagnostics"] = {"partial_model": {field: values}}
        result[field] = None
        result["notes"].append(
            "The partial model omits potentially counted work or has conflicting evidence. Its estimates are diagnostic only."
        )
    else:
        for letter, value in values.items():
            if isinstance(value, str) and (
                not result["projection_complete"]
                or (may_lower and value == "out of reach")
            ):
                values[letter] = None
    if not result["projection_complete"]:
        result["notes"].append(
            "Conditional model only. Check policy sources and assumptions before using a target."
        )
    return result

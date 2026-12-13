"""Rank course resources for one assignment without fetching linked URLs."""

from __future__ import annotations

import re
from typing import Any

import canvas_data as data
from canvas_resources import links, neighbors

Row = dict[str, Any]
Key = tuple[str, int | str]
INTENTS = {
    "complete": (),
    "learn": ("lecture", "notes"),
    "practice": ("practice", "exam", "homework"),
    "verify": ("solution",),
    "review": ("notes", "lecture"),
}
_SKIP = {
    "the",
    "and",
    "for",
    "with",
    "this",
    "that",
    "your",
    "you",
    "are",
    "from",
    "how",
    "what",
    "use",
    "using",
    "will",
    "all",
    "homework",
    "assignment",
    "problem",
    "problems",
    "question",
    "questions",
    "submit",
    "submission",
    "gradescope",
    "canvas",
    "upload",
    "complete",
    "review",
    "read",
    "see",
    "due",
    "points",
    "file",
    "pdf",
    "lecture",
    "slides",
    "notes",
    "chapter",
    "page",
    "pages",
    "please",
    "work",
    "show",
    "answer",
    "answers",
}


def _terms(text: str) -> list[str]:
    text = re.sub(r"\((?:https?://|/)[^)]*\)", "", text)
    return list(
        dict.fromkeys(
            word
            for word in re.findall(r"[^\W_]+", text.casefold())
            if len(word) >= 2
            and word not in _SKIP
            and not word.isdigit()
            and not re.fullmatch(r"(?:hw|lab|quiz|pset)\d*", word)
        )
    )[:24]


def materials(
    snapshot: Row,
    course_query: str,
    assignment_query: str,
    file_text: data.FileText,
    transcripts: data.Transcripts,
    semantic: data.SemanticSearch | None = None,
    focus: str = "",
    limit: int = 6,
    intent: str = "complete",
    exclude_types: list[str] | None = None,
    prefer_types: list[str] | None = None,
    include_related_problems: bool = True,
) -> Row:
    if type(limit) is not int or not 1 <= limit <= 15:
        raise data.CanvasLookupError("limit must be an integer from 1 to 15")
    if not isinstance(focus, str) or len(focus) > 500:
        raise data.CanvasLookupError("focus must be text up to 500 characters")
    if intent not in INTENTS or not isinstance(include_related_problems, bool):
        raise data.CanvasLookupError(
            "Invalid material intent or include_related_problems"
        )
    for labels in (exclude_types, prefer_types):
        if labels is not None and (
            not isinstance(labels, list) or not all(isinstance(t, str) for t in labels)
        ):
            raise data.CanvasLookupError("Material types must be arrays of labels")
    data.check_types(exclude_types, prefer_types)
    excluded = set(exclude_types or [])
    if intent in ("learn", "practice"):
        excluded.add("solution")
    if not include_related_problems:
        excluded.update(("practice", "exam", "homework"))
    preferred = set(prefer_types or INTENTS[intent])
    course = data.find_course(snapshot, course_query)
    assignment = data.find_assignment(course, assignment_query)
    linked = {
        key
        for key in links(snapshot, course, assignment.get("description"))
        if key[0] in {"file", "page"}
    }
    nearby = neighbors(course, ("assignment", assignment["id"]))
    terms = _terms(
        focus
        or assignment["name"] + " " + data.html_to_text(assignment.get("description"))
    )
    pattern = (
        re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b", re.IGNORECASE)
        if terms
        else None
    )
    objects = data.math_objects(
        focus or data.html_to_text(assignment.get("description")) + assignment["name"]
    )
    # Use the index for ranking only. Resolve citations and snippets against
    # the current course snapshot even if the index is still rebuilding.
    meaning = {}
    if semantic and terms:
        for score, hit in semantic(" ".join(terms), {course["id"]}, 60):
            if hit["course_id"] == course["id"] and hit.get("confidence") in (
                "medium",
                "high",
            ):
                meaning[
                    (
                        hit["kind"],
                        hit.get("file_id"),
                        hit.get("page"),
                        hit.get("page_number"),
                    )
                ] = (score, hit.get("excerpt"))
    types_by_id = {f["id"]: data.file_types(f, course) for f in course.get("files", [])}
    best = {}
    found = set()
    for kind, title, text, ref in data.documents(
        snapshot, course, file_text, transcripts
    ):
        if kind not in {"page", "file", "file text", "transcription"}:
            continue
        key = ("page", ref["page"]) if kind == "page" else ("file", ref["file_id"])
        found.add(key)
        types = types_by_id.get(ref.get("file_id"), ["page"])
        if kind == "page":
            types = ["page", *data.file_types({"display_name": title}, course)]
        if excluded.intersection(types):
            continue
        direct = key in linked
        neighbor = nearby.get(key)
        distance = neighbor[0] if neighbor else 0
        match = meaning.get(
            (kind, ref.get("file_id"), ref.get("page"), ref.get("page_number"))
        )
        if match and match[1] and match[1] not in " ".join(text.split()):
            match = None  # Index still refers to an earlier revision.
        if kind == "file":
            text = ""  # Folder names are not evidence of page contents.
        words = {w.casefold() for w in pattern.findall(text)} if pattern else set()
        heading = {w.casefold() for w in pattern.findall(title)} if pattern else set()
        if not (direct or (neighbor and distance <= 3) or words or heading or match):
            continue
        # Only cite a numbered page if that page itself matched.
        if ref.get("page_number") and not (words or match):
            continue
        shown = [o for o in objects if text and data.shows_math_object(o, text)]
        # A focused practice or answer request needs the named object itself,
        # not a problem that only shares words such as "mean" and "variance".
        practicing = intent in ("practice", "verify") and focus and objects
        if practicing and text and not shown and not direct:
            continue
        reasons = []
        if direct:
            reasons.append("linked in assignment")
        if neighbor:
            reasons.append("same module")
        if words or heading:
            reasons.append("keyword")
        if match:
            reasons.append("semantic")
        preferred_match = bool(preferred.intersection(types))
        if intent == "review" and re.search(
            r"\b(?:review|summary|study guide)\b", title, re.IGNORECASE
        ):
            preferred_match = True
        if preferred_match:
            reasons.append("preferred material")
        if shown:
            reasons.append("shows " + ", ".join(shown))
        rank = (
            preferred_match,
            len(shown),
            direct,
            bool(neighbor),
            len(words | heading),
            bool(match),
            len(words),
            match[0] if match else 0,
            -distance,
        )
        if key in best and best[key][0] >= rank:
            continue
        row = {"kind": kind, "title": title, **ref, "reasons": reasons, "types": types}
        if neighbor:
            row.update(module=neighbor[1], module_distance=distance)
        if words or heading:
            row["matched_terms"] = sorted(words | heading)
        if match:
            row["similarity"] = round(match[0], 3)
        if text.strip():
            first = pattern.search(text) if pattern else None
            start = max(0, first.start() - 100) if first else 0
            row["excerpt"] = text[start : start + 360].strip()
            if match and match[1]:
                row["excerpt"] = match[1][:360]
        best[key] = (rank, row)
    ranked = sorted(best.values(), key=lambda pair: pair[0], reverse=True)
    return {
        "course": course.get("course_code"),
        "course_id": course["id"],
        "assignment": assignment["name"],
        "assignment_id": assignment["id"],
        "url": assignment.get("html_url"),
        "intent": intent,
        "materials": [row for _, row in ranked[:limit]],
        "uncached_links": [
            {("file_id" if kind == "file" else "page"): value}
            for kind, value in sorted(linked - found)
        ],
        "semantic_search": bool(semantic and terms),
        "errors": course.get("errors", {}),
    }

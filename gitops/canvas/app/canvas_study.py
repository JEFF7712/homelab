"""Read-only exam study guides assembled from cached course evidence."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import canvas_data as data
from canvas_resources import page_texts, question_at, question_spans, questions

MAX_TOPICS = 3
MAX_EXCERPT_CHARS = 280
MAX_SCOPE_STATEMENTS = 12
EXAM_LABEL = re.compile(
    r"\b(final|midterm|exam)(?:\s+(?:exam\s+)?(\d+))?\b", re.IGNORECASE
)
SCOPE_LINE = re.compile(
    r"^\s*[-•]?\s*(?:(?P<exam>final(?: exam)?|midterm(?: exam)?(?: \d+)?|exam \d+)\s+)?"
    r"(?P<label>scope|topics(?: covered)?|material covered|covers|coverage)\s*"
    r"(?:[:–—-]\s*|(?<=covers)\s+)(?P<text>.*)$",
    re.IGNORECASE,
)
SCOPE_PAGE = re.compile(
    r"\b(?:scope|topics|information|study guide|review guide)\b", re.IGNORECASE
)
SCOPE_PROSE = re.compile(
    r"\b(?:exam|final|midterm) (?:is|will be) cumulative\b"
    r"|\b(?:focus|emphasis) on (?:new|prior|earlier|recent) material\b",
    re.IGNORECASE,
)
TOPIC_INTRO = re.compile(
    r"\b(?:topics?|concepts|material)\b.*\b(?:study|covered|given below|listed below)\b",
    re.IGNORECASE,
)
SCOPE_EXCLUSION = re.compile(
    r"\b(?:will not be relevant|will not be covered|will not be tested|"
    r"not on the exam|excluded from the exam)\b",
    re.IGNORECASE,
)
BULLET = re.compile(r"^\s*[-•]\s+(\S.*)$")


def _exam_label(title: str) -> tuple[str, str | None] | None:
    match = EXAM_LABEL.search(title)
    return (match[1].lower(), match[2]) if match else None


def _source_text(
    course: dict[str, Any], source: dict[str, Any], file_text: data.FileText | None
) -> str:
    kind = source["kind"]
    if kind == "syllabus":
        return data.html_to_text(course.get("syllabus_html"))
    if kind == "page":
        page = next(
            (p for p in course.get("pages", []) if p.get("url") == source.get("page")),
            None,
        )
        return data.html_to_text((page or {}).get("body"))
    if kind == "assignment":
        assignment = next(
            (
                a
                for group in course.get("assignment_groups", [])
                for a in group.get("assignments", [])
                if a.get("id") == source.get("assignment_id")
            ),
            None,
        )
        return data.html_to_text((assignment or {}).get("description"))
    if kind == "file" and file_text:
        entry = next(
            (f for f in course.get("files", []) if f["id"] == source.get("file_id")),
            None,
        )
        if entry and not entry.get("cache_stale"):
            pages = file_text(entry) or []
            page_number = source.get("page_number", 0)
            if 1 <= page_number <= len(pages):
                return pages[page_number - 1]
    return ""


def _scope_statements(
    text: str,
    source: dict[str, Any],
    selected: tuple[str, str | None],
    scope_page: bool,
) -> list[tuple[str, str]]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    context = _exam_label(source.get("title") or "")
    if scope_page:
        context = selected
    statements = []
    section_topics = []
    in_list = False
    for line in lines:
        match = SCOPE_LINE.match(line)
        if match:
            label = _exam_label(match["exam"]) if match["exam"] else context
            in_list = label == selected and not match["text"].strip()
            if label == selected and match["text"].strip():
                statements.append((match["text"].strip(), "topic"))
            continue
        heading = _exam_label(line)
        if heading and re.match(r"^(?:final|midterm|exam)\b", line, re.IGNORECASE):
            context = heading
            in_list = False
        if context != selected:
            continue
        bullet = BULLET.match(line)
        if SCOPE_EXCLUSION.search(line):
            # Retain the sentence with the restriction and don't search it as a topic.
            statements.append((line, "exclusion"))
            in_list = False
        elif SCOPE_PROSE.search(line):
            statements.append((line, "overview"))
        elif TOPIC_INTRO.search(line):
            in_list = True
        elif scope_page and re.match(
            r"^(?:(?i:ch(?:apter)?)\s+\d+:|[A-Z]{2,}-\d+\s+\S+\s+\S)",
            line,
        ):
            section_topics.append((line, "topic"))
            in_list = True
        elif in_list and bullet:
            statements.append((bullet[1], "topic"))
        elif in_list:
            in_list = False
    return section_topics + statements


def _stated_scope(
    snapshot: dict[str, Any],
    course: dict[str, Any],
    exam: dict[str, Any],
    file_text: data.FileText | None,
) -> list[dict[str, Any]]:
    selected = _exam_label(exam["title"])
    if exam.get("exam_type") == "final":
        selected = ("final", None)
    if selected is None:
        return []
    sources = [
        (source, _source_text(course, source, file_text), False)
        for source in exam["sources"]
    ]
    dated_pages = {
        source.get("page") for source in exam["sources"] if source["kind"] == "page"
    }
    for page in course.get("pages", []):
        title = page.get("title") or ""
        slug = page.get("url") or ""
        if slug in dated_pages or not slug or not SCOPE_PAGE.search(title):
            continue
        year = data.YEAR.search(title)
        if year and year[0] != exam["date"][:4]:
            continue
        text = data.html_to_text(page.get("body"))
        # A numbered topics page can describe the same final explicitly in its introduction.
        # Mentions in links to other exams deeper in the page do not establish that association.
        heading = _exam_label(title)
        introduction = next(
            (line.strip() for line in text.splitlines() if line.strip()), ""
        )
        if heading != selected and not (
            selected[0] == "final"
            and heading
            and heading[0] == "exam"
            and heading[1]
            and re.match(r"^(?:the |this )?final exam\b", introduction, re.IGNORECASE)
        ):
            continue
        sources.append(
            (
                {
                    "kind": "page",
                    "title": title,
                    "page": slug,
                    "url": data.page_url(snapshot, course, slug),
                },
                text,
                True,
            )
        )
    findings: dict[str, dict[str, Any]] = {}
    for source, text, scope_page in sources:
        for statement, role in _scope_statements(text, source, selected, scope_page):
            findings.setdefault(
                statement.casefold(),
                {
                    "text": statement[:MAX_EXCERPT_CHARS],
                    "role": role,
                    "source": source,
                },
            )
    # Retain an explicit exclusion even when a separate study guide lists many topics.
    important = [item for item in findings.values() if item["role"] != "topic"]
    topics = [item for item in findings.values() if item["role"] == "topic"]
    return [*important, *topics]


def _practice_matches(
    query: str, texts: list[str], exclusions: list[re.Pattern[str]]
) -> list[tuple[str | None, str]]:
    """Screen each numbered question against both text sources where possible."""
    parts = [question_spans(t) for t in texts if t.strip()]
    if not parts:
        return []
    numbers = [n for n, _ in parts[0]]
    split = (
        bool(numbers)
        and len(set(numbers)) == len(numbers)
        and all([n for n, _ in rows] == numbers for rows in parts)
    )
    candidates = (
        [(n, [rows[i][1] for rows in parts]) for i, n in enumerate(numbers)]
        if split
        else [(None, texts)]
    )
    terms = set(re.findall(r"\b\w{3,}\b", query.casefold())) - data._SEARCH_STOPWORDS
    objects = data.math_objects(query)
    matches = []
    for number, versions in candidates:
        evidence = "\n".join(versions)
        if any(pattern.search(evidence) for pattern in exclusions):
            continue
        if objects:
            if not any(data.shows_math_object(o, evidence) for o in objects):
                continue
        elif (
            split
            and terms
            and not terms.intersection(re.findall(r"\w+", evidence.casefold()))
        ):
            continue
        matches.append((number, versions[0]))
    return matches


def _study_citations(
    snapshot: dict[str, Any],
    course: dict[str, Any],
    query: str,
    types: list[str],
    maximum: int,
    file_text: data.FileText | None,
    semantic: data.SemanticSearch | None,
    transcripts: data.Transcripts | None,
    captions: data.Captions | None,
    exclusions: list[re.Pattern[str]] | None = None,
) -> list[dict[str, Any]]:
    hits = data.search_materials(
        snapshot,
        query,
        str(course["id"]),
        limit=maximum * (12 if exclusions is not None else 4),
        file_text=file_text,
        semantic=semantic,
        transcripts=transcripts,
        captions=captions,
        resource_types=types,
        exclude_types=["solution"],
    )
    if exclusions is not None and re.search(r"\bconvolution\b", query, re.IGNORECASE):
        # A question can ask for a sum density without naming the method.
        seen = {(h.get("file_id"), h.get("page_number")) for h in hits}
        for hit in data.search_materials(
            snapshot,
            "independent",
            str(course["id"]),
            limit=100,
            mode="keyword",
            file_text=file_text,
            transcripts=transcripts,
            resource_types=types,
            exclude_types=["solution"],
        ):
            key = (hit.get("file_id"), hit.get("page_number"))
            if key not in seen and key[1]:
                seen.add(key)
                hits.append({**hit, "match": "distribution of independent sum"})
    citations = []
    emitted = set()
    entities: dict[int, list[dict[str, Any]]] = {}
    for hit in hits:
        if not hit.get("page_number") and not hit.get("start"):
            continue
        matches = [(None, hit.get("excerpt", ""))]
        if exclusions is not None and hit.get("file_id"):
            entry = next(
                (f for f in course.get("files", []) if f["id"] == hit["file_id"]), None
            )
            if not entry:
                continue
            number = hit["page_number"]
            pages = (file_text(entry) if file_text else None) or []
            scan = (transcripts(entry) if transcripts else None) or {}
            typed = pages[number - 1] if 1 <= number <= len(pages) else ""
            machine = scan.get("pages", {}).get(number, "")
            texts = (
                [typed, machine] if hit["kind"] != "transcription" else [machine, typed]
            )
            matches = _practice_matches(
                query, [t for t in texts if t.strip()], exclusions
            )
        citation = {
            key: hit[key]
            for key in (
                "title",
                "url",
                "file_id",
                "page_number",
                "video_id",
                "start",
                "end",
                "kind",
                "match",
                "cache_stale",
            )
            if hit.get(key) is not None
        }
        for question, excerpt in matches:
            entity = None
            if exclusions is not None and hit.get("file_id") and file_text:
                if hit["file_id"] not in entities:
                    entities[hit["file_id"]] = questions(
                        hit["file_id"], page_texts(entry, file_text, transcripts)
                    )
                entity = question_at(
                    entities[hit["file_id"]], hit["page_number"], question
                )
            if hit.get("file_id"):
                # A continuation page cites the question it belongs to, once.
                identity = (
                    (hit["file_id"], entity["question_id"])
                    if entity
                    else (hit["file_id"], hit["page_number"], question)
                )
                if identity in emitted:
                    continue
                emitted.add(identity)
            row = {**citation, "excerpt": excerpt[:MAX_EXCERPT_CHARS]}
            if entity:
                question = entity["question_number"]
                row["question_id"] = entity["question_id"]
                row["question_pages"] = entity["pages"]
                if entity["pages"][0] != hit["page_number"]:
                    row["continues_from_page"] = entity["pages"][0]
            if question is not None:
                row["question_number"] = question
            elif hit.get("excerpt"):
                row["excerpt"] = hit["excerpt"][:MAX_EXCERPT_CHARS]
            citations.append(row)
            if len(citations) == maximum:
                return citations
    return citations


def exam_study_guide(
    snapshot: dict[str, Any],
    course: dict[str, Any],
    now: dt.datetime,
    *,
    exam: str | None = None,
    topics: list[str] | None = None,
    topic_offset: int = 0,
    file_text: data.FileText | None = None,
    semantic: data.SemanticSearch | None = None,
    transcripts: data.Transcripts | None = None,
    captions: data.Captions | None = None,
) -> dict[str, Any]:
    if type(topic_offset) is not int or topic_offset < 0:
        raise data.CanvasLookupError("topic_offset must be a non-negative integer")
    schedule = data.exam_schedule(snapshot, now, str(course["id"]), file_text=file_text)
    upcoming = [
        row
        for row in schedule["exams"]
        if not row["applicable_sections"] or row["applies_to_student"] is True
    ]
    if exam:
        requested = exam.strip().casefold()
        upcoming = [
            row
            for row in upcoming
            if requested == row["date"]
            or requested in row["title"].casefold()
            or requested == row.get("exam_type")
        ]
        if len(upcoming) != 1:
            raise data.CanvasLookupError(
                "Choose one upcoming exam by title or date from get_exam_schedule."
            )
    else:
        upcoming = [row for row in upcoming if row["kind"] != "makeup exam"]
    videos = course.get("videos", [])
    result: dict[str, Any] = {
        "course": course.get("course_code"),
        "exam": upcoming[0] if upcoming else None,
        "coverage": {
            **data.file_coverage(course),
            "exam_sources": schedule["coverage"][0]["searched"],
            "videos": len(videos),
            "videos_with_transcripts": sum(bool(captions(video)) for video in videos)
            if captions
            else 0,
        },
    }
    if not upcoming:
        result["note"] = "No applicable upcoming exam was found in the cached sources."
        return result
    if topics is not None and (
        not isinstance(topics, list)
        or len(topics) > MAX_TOPICS
        or any(
            not isinstance(topic, str) or not topic.strip() or len(topic) > 160
            for topic in topics
        )
    ):
        raise data.CanvasLookupError(
            "Provide up to three topics of 1 to 160 characters each."
        )
    selected = upcoming[0]
    scope = _stated_scope(snapshot, course, selected, file_text)
    result["instructor_scope"] = {
        "status": "stated" if scope else "unknown",
        "statements": scope[:MAX_SCOPE_STATEMENTS],
    }
    if len(scope) > MAX_SCOPE_STATEMENTS:
        result["instructor_scope"]["omitted_statements"] = (
            len(scope) - MAX_SCOPE_STATEMENTS
        )
    if topics:
        queries = [(topic.strip(), "requested") for topic in topics]
        total, start = len(queries), 0
    else:
        # Every stated topic is reachable: each call searches one page of them.
        stated = list(
            dict.fromkeys(
                (row["text"], "instructor scope")
                for row in scope
                if row["role"] == "topic"
            )
        )
        total, start = len(stated), topic_offset
        queries = stated[start : start + MAX_TOPICS]
    following = start + len(queries)
    result["topic_coverage"] = {
        "total_topics": total,
        "topic_offset": start,
        "topics_processed": len(queries),
        "remaining_topics": max(total - following, 0),
        "next_topic_offset": following if following < total else None,
    }
    exclusions = []
    for statement in scope:
        if statement["role"] != "exclusion":
            continue
        text = statement["text"]
        if re.search(r"conditional (?:distributions?|densit\w+)", text, re.IGNORECASE):
            exclusions.append(
                re.compile(
                    r"\bconditional\s+(?:distributions?|densit\w+|pdf|pmf|cdf)\b|\b(?:pdf|density|distribution)\b.{0,80}\bgiven\b",
                    re.IGNORECASE | re.DOTALL,
                )
            )
        if re.search(r"conditional expectations?", text, re.IGNORECASE):
            exclusions.append(
                re.compile(
                    r"\bconditional\s+expectations?\b|\bE\s*[\[(][^\])]{1,40}(?:\||\\mid)",
                    re.IGNORECASE,
                )
            )
        prefix = SCOPE_EXCLUSION.split(text)[0].strip(" .-")
        if prefix and len(prefix.split()) <= 6:
            exclusions.append(
                re.compile(r"\b" + re.escape(prefix) + r"\b", re.IGNORECASE)
            )
    if exclusions:
        result["instructor_scope"]["practice_screening"] = (
            "numbered questions with page fallback"
        )
    groups = []
    for query, basis in dict.fromkeys(queries):
        if not re.search(r"\w{2,}", query):
            continue
        review = _study_citations(
            snapshot,
            course,
            query,
            ["lecture", "notes", "video"],
            4,
            file_text,
            semantic,
            transcripts,
            captions,
        )
        practice = _study_citations(
            snapshot,
            course,
            query,
            ["exam", "practice", "homework"],
            3,
            file_text,
            semantic,
            transcripts,
            captions,
            exclusions,
        )
        groups.append(
            {"text": query, "basis": basis, "review": review, "practice": practice}
        )
    kind = selected.get("exam_type")
    papers = []
    review_materials = []
    for item in data.course_files(
        course, resource_types=["exam"], exclude_types=["solution"]
    ):
        name = data._words(item["name"] or "")
        label = _exam_label(name)
        if "practice" in item["types"] and (not kind or (label and label[0] == kind)):
            citation = {
                "file_id": item["id"],
                "title": item["name"],
                "url": data.file_url(snapshot, course, item["id"]),
                "cache_stale": item["cache_stale"],
            }
            destination = review_materials if re.search(r"\breview\b", name) else papers
            destination.append(citation)
    result.update(
        {
            "topics": groups,
            "historical_practice": papers[:5],
            "review_materials": review_materials[:5],
            "note": "Search matches, review materials and historical papers are study suggestions. Only instructor_scope states exam coverage.",
        }
    )
    return result

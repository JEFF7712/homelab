"""Resolve Canvas references and navigate version-matched document text."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import unquote, urlsplit

import canvas_data as data
from canvas_query import PAGE, Row, array, page, schema

Key = tuple[str, int | str]
KINDS = ["assignment", "file", "page", "announcement", "syllabus", "module"]
RELATIONS = [
    "links_to",
    "linked_from",
    "belongs_to",
    "contains",
    "same_module",
    "solution_to",
    "has_solution",
    "completed_version_of",
    "has_completed_version",
]
TOOLS = [
    {
        "name": "get_resource_relations",
        "description": "Traverse cached same-course links, backlinks and module membership. Use page slugs, 'syllabus', or numeric Canvas IDs as resource_id. Distance is in module items.",
        "inputSchema": schema(
            {
                "course": {"type": "string"},
                "kind": {"type": "string", "enum": KINDS},
                "resource_id": {"type": "string"},
                "relations": array("string", enum=RELATIONS),
                **PAGE,
            },
            "course",
            "kind",
            "resource_id",
        ),
    },
    {
        "name": "navigate_document",
        "description": "Read PDF bookmarks with view=outline, browse page previews or find a literal phrase across extracted and transcribed pages. view=questions lists numbered questions with every page and lettered part they span. view=blocks marks blocks with their question_id and, inside a multi-equation derivation, its parent; block_kind=derivation returns those derivations with their child blocks. Numbers are 1-based. Inspect uncertain pages with read_course_file. Previews are text snippets, not authored headings.",
        "inputSchema": schema(
            {
                "file_id": {"type": "integer", "minimum": 1},
                "view": {
                    "type": "string",
                    "enum": ["pages", "outline", "blocks", "questions"],
                    "default": "pages",
                },
                "phrase": {"type": "string"},
                "after_block": {
                    "type": "string",
                    "description": "Resume after a block ID from view=blocks.",
                },
                "block_kind": {
                    "type": "string",
                    "enum": [
                        "heading",
                        "proof",
                        "derivation",
                        "theorem",
                        "example",
                        "problem",
                        "solution",
                        "equation",
                        "paragraph",
                    ],
                },
                "first_page": {"type": "integer", "minimum": 1},
                "last_page": {"type": "integer", "minimum": 1},
                "context_chars": {
                    "type": "integer",
                    "minimum": 20,
                    "maximum": 800,
                    "default": 120,
                },
                **PAGE,
            },
            "file_id",
        ),
    },
]


def links(snapshot: Row, course: Row, markup: str | None) -> set[Key]:
    host = urlsplit(snapshot.get("base_url") or data.DEFAULT_BASE_URL).netloc.lower()
    result = set()
    for link in data.html_links(markup):
        target = urlsplit(link["url"])
        if target.netloc and target.netloc.lower() != host:
            continue
        path = target.path.removeprefix("/api/v1")
        prefix = f"/courses/{course['id']}/"
        if not path.startswith((prefix, "/files/")):
            continue
        parts = path.removeprefix(prefix).strip("/").split("/")
        if len(parts) < 2:
            continue
        kind, value = parts[:2]
        if kind == "discussion_topics" and value.isdecimal():
            if any(
                post.get("id") == int(value) for post in course.get("announcements", [])
            ):
                result.add(("announcement", int(value)))
        elif kind == "pages":
            result.add(("page", unquote(value)))
        elif (
            kind in {"files", "assignments", "announcements", "modules"}
            and value.isdecimal()
        ):
            result.add((kind[:-1], int(value)))
    return result


def module_items(module: Row) -> list[tuple[int, Key]]:
    items = []
    for pos, item in enumerate(module.get("items", [])):
        kind = (item.get("type") or "").lower()
        value = item.get("page_url" if kind == "page" else "content_id")
        if kind in {"page", "file", "assignment"} and value is not None:
            items.append((pos, (kind, value)))
    return items


def neighbors(course: Row, key: Key) -> dict[Key, tuple[int, str]]:
    nearby = {}
    for module in course.get("modules", []):
        items = module_items(module)
        positions = [i for i, k in items if k == key]
        if not positions:
            continue
        for pos, k in items:
            if k == key:
                continue
            distance = min(abs(pos - i) for i in positions)
            if k not in nearby or distance < nearby[k][0]:
                nearby[k] = (distance, module.get("name"))
    return nearby


def relations(snapshot: Row, args: Row) -> Row:
    c = data.find_course(snapshot, args["course"])
    base = f"{snapshot.get('base_url') or data.DEFAULT_BASE_URL}/courses/{c['id']}"
    nodes = {}
    edges = set()

    def add(
        key: Key, title: str | None, url: str | None, markup: str | None = None
    ) -> None:
        nodes[key] = {
            "kind": key[0],
            "resource_id": str(key[1]),
            "title": title,
            "url": url,
        }
        for target in links(snapshot, c, markup):
            edges.add((key, target))

    add(
        ("syllabus", "syllabus"),
        "Syllabus",
        base + "/assignments/syllabus",
        c.get("syllabus_html"),
    )
    for group in c.get("assignment_groups", []):
        for a in group["assignments"]:
            add(
                ("assignment", a["id"]),
                a["name"],
                a.get("html_url"),
                a.get("description"),
            )
    front = c.get("front_page") or {}
    if front.get("url"):
        add(
            ("page", front["url"]),
            front.get("title"),
            data.page_url(snapshot, c, front["url"]),
            front.get("body"),
        )
    for p in c.get("pages", []):
        add(
            ("page", p["url"]),
            p.get("title"),
            data.page_url(snapshot, c, p["url"]),
            p.get("body"),
        )
    for f in c.get("files", []):
        add(
            ("file", f["id"]),
            f.get("display_name"),
            data.file_url(snapshot, c, f["id"]),
        )
    for post in c.get("announcements", []):
        if "id" in post:
            add(
                ("announcement", post["id"]),
                post.get("title"),
                post.get("html_url"),
                post.get("message"),
            )
    for m in c.get("modules", []):
        if "id" in m:
            add(("module", m["id"]), m.get("name"), base + f"/modules/{m['id']}")
    kind, value = args["kind"], args["resource_id"]
    key = (kind, value if kind in {"page", "syllabus"} else int(value))
    if key not in nodes:
        raise data.CanvasLookupError("Resource not found in selected course")
    rows = []

    def emit(relation: str, k: Key, **extra: Any) -> None:
        if relation not in args.get("relations", RELATIONS):
            return
        target = nodes.get(
            k, {"kind": k[0], "resource_id": str(k[1]), "unresolved": True}
        )
        evidence = extra.pop(
            "evidence",
            {
                "type": "canvas_link"
                if relation in {"links_to", "linked_from"}
                else "module_order"
            },
        )
        rows.append(
            {
                "relation": relation,
                **target,
                "evidence": evidence,
                "confidence": extra.pop("confidence", "high"),
                **extra,
            }
        )

    for source, target in sorted(edges):
        if key == source:
            emit("links_to", target)
        if key == target:
            emit("linked_from", source)
    for m in c.get("modules", []):
        parent = ("module", m.get("id"))
        for pos, k in module_items(m):
            if parent == key:
                emit("contains", k, position=pos + 1)
            if k == key and parent in nodes:
                emit("belongs_to", parent, position=pos + 1)
    for k, (distance, module) in sorted(
        neighbors(c, key).items(), key=lambda pair: pair[1][0]
    ):
        emit("same_module", k, module=module, distance=distance)
    if kind == "file":
        title = nodes[key]["title"] or ""
        source_words = data._words(title)
        source_solution = bool(data._SOLUTION.search(source_words))
        source_completed = "completed" in source_words.split()
        pages = {a for a, b in edges if b == key and a[0] == "page"}
        for other, node in nodes.items():
            if other == key or other[0] != "file":
                continue
            name = node["title"] or ""
            words = data._words(name)
            relation = None
            if source_solution != bool(data._SOLUTION.search(words)) and data._pair_key(
                title
            ) == data._pair_key(name):
                relation = "solution_to" if source_solution else "has_solution"
            elif source_completed != (
                "completed" in words.split()
            ) and data.lecture_key(title) == data.lecture_key(name):
                relation = (
                    "completed_version_of"
                    if source_completed
                    else "has_completed_version"
                )
            if relation:
                shared = sorted(a for a in pages if (a, other) in edges)
                evidence = {"type": "matching_filenames"}
                if shared:
                    evidence.update(
                        type="matching_filenames_and_page_links",
                        page=shared[0][1],
                        url=nodes[shared[0]]["url"],
                    )
                emit(
                    relation,
                    other,
                    evidence=evidence,
                    confidence="high" if shared else "medium",
                )
    return {"source": nodes[key], "course_id": c["id"], **page(rows, args, snapshot)}


def outline(snapshot: Row, args: Row, reader: Any) -> Row:
    """Retain authored order and nesting. Unresolved destinations have no page."""
    rows = []

    def walk(items: list[Any], depth: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, depth + 1)
                continue
            number = reader.get_destination_page_number(item)
            rows.append(
                {
                    "depth": depth,
                    "text": str(item.title),
                    "page_number": number + 1
                    if number is not None and number >= 0
                    else None,
                }
            )

    walk(reader.outline, 0)
    return {
        "file_id": args["file_id"],
        "total_pages": len(reader.pages),
        **page(rows, args, snapshot),
    }


_QUESTION = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*)?"
    r"(?:(?:problem|question|q)[ \t]*#?[ \t]*(\d{1,3})\b|(\d{1,2})[.)](?=\s))"
)
_DISPLAY = re.compile(r"(\$\$.*?\$\$|\\\[.*?\\\])", re.DOTALL)


def question_spans(text: str) -> list[tuple[str, str]]:
    """Keep subparts with their parent. Avoid splitting a lone numbered list item."""
    matches = list(_QUESTION.finditer(text))
    if len(matches) == 1 and not matches[0][1] and text[: matches[0].start()].strip():
        return []
    return [
        (
            m[1] or m[2],
            text[
                m.start() : matches[i + 1].start() if i + 1 < len(matches) else None
            ].strip(),
        )
        for i, m in enumerate(matches)
    ]


_SUBQUESTION = re.compile(
    r"(?:^|(?<=[\s:.;]))\(([a-h])\)(?=\s)|^[ \t]*([a-h])\)(?=\s)", re.MULTILINE
)


def _subquestions(text: str, expected: str) -> list[str]:
    """Part labels in order, ignoring ones that do not continue the sequence."""
    labels = []
    for match in _SUBQUESTION.finditer(text):
        label = match[1] or match[2]
        if label == expected:
            labels.append(label)
            expected = chr(ord(label) + 1)
    return labels


def page_texts(
    f: Row, file_text: data.FileText, transcripts: data.Transcripts | None
) -> dict[int, str]:
    """Each page's best text: a transcription where present, else extraction."""
    pages = file_text(f) or []
    scans = ((transcripts(f) if transcripts else None) or {}).get("pages", {})
    numbers = set(range(1, len(pages) + 1)) | set(scans)
    out = {}
    for number in sorted(numbers):
        text = scans.get(number) or (pages[number - 1] if number <= len(pages) else "")
        if text and text.strip():
            out[number] = text
    return out


# Pages after the last question that are not part of it.
_CLOSING_PAGE = re.compile(
    r"(?i)intentionally (?:left )?blank|\bscratch (?:paper|work|page)\b"
    r"|\bformula sheet\b|\bend of (?:the )?exam\b|\btable of (?:the )?"
    r"(?:standard )?normal\b"
)


def questions(file_id: int, texts: dict[int, str]) -> list[Row]:
    """Numbered questions with every page and lettered part they span.

    A page without a question number continues the open question, so a part
    (c) printed on the next page stays with question 2.
    """
    found: list[Row] = []
    current: Row | None = None

    def add_parts(question: Row, text: str, number: int) -> None:
        parts = question["subquestions"]
        expected = chr(ord(parts[-1]["label"]) + 1) if parts else "a"
        question["subquestions"] += [
            {"label": label, "page_number": number}
            for label in _subquestions(text, expected)
        ]

    for number, text in sorted(texts.items()):
        spans = question_spans(text)
        if not spans and _CLOSING_PAGE.search(text):
            current = None
            continue
        lead = text[: text.find(spans[0][1])] if spans else text
        if current is not None and len(lead.split()) >= 4:
            if number not in current["pages"]:
                current["pages"].append(number)
            add_parts(current, lead, number)
        for label, body in spans:
            identity = f"{file_id}:q{label}"
            if any(q["question_id"] == identity for q in found):
                identity += f"@p{number}"
            current = {
                "question_id": identity,
                "question_number": label,
                "pages": [number],
                "subquestions": [],
                "excerpt": " ".join(body.split())[:280],
            }
            add_parts(current, body, number)
            found.append(current)
    return found


def question_at(entities: list[Row], number: int, label: str | None) -> Row | None:
    """The question a numbered span belongs to, or the one a page continues."""
    if label is not None:
        return next(
            (
                e
                for e in entities
                if e["question_number"] == label and number in e["pages"]
            ),
            None,
        )
    spanning = [e for e in entities if number in e["pages"]]
    continued = [e for e in spanning if e["pages"][0] < number]
    if len(spanning) == 1:
        return spanning[0]
    return continued[0] if len(continued) == 1 else None


# Section titles in extracted PDF text, which separates lines with single
# newlines: "3. Grading", "GRADING POLICY", "Late Work Policy" or "Exams:".
_TITLE_WORD = r"(?:[A-Z][\w'’&/-]*|of|and|the|for|in|to|a|an|on|or|&)"
_SECTION_HEADING = re.compile(
    r"^([ \t]*(?:"
    r"(?:(?:\d{1,2}(?:\.\d{1,2})*\.?|[IVX]{1,4}\.)[ \t]+)?"
    r"[A-Z][\w'’&/-]*(?:[ \t]+" + _TITLE_WORD + r"){0,6}:?"
    r"|[A-Z][A-Z0-9 &/,()'’-]{2,60}"
    r")[ \t]*)$",
    re.MULTILINE,
)


def _segments(text: str):
    # Preserve multi-line TeX displays, isolating them from prose and adjacent math.
    for part in _DISPLAY.split(text):
        if _DISPLAY.fullmatch(part):
            yield part
            continue
        for line in re.split(
            r"\n\s*\n|\n(?=[ \t]*(?:#{1,6}\s|\*\*|(?:proof|example|solution|problem|question|theorem|derivation|topics:)\b|\d{1,2}[.)]\s))",
            part,
            flags=re.IGNORECASE,
        ):
            for piece in re.split(
                r"(?im)(^[ \t]*(?:#{1,6}[ \t]+[^\n]+|grading(?: policy)?|grade cutoffs|assessment|learning objectives)[ \t]*$)",
                line,
            ):
                yield from _SECTION_HEADING.split(piece)


def _blocks(file_id: int, number: int, source: str, text: str) -> list[Row]:
    """Content-bound anchors for extracted text, without guessing page geometry."""
    rows = []
    for line in _segments(text):
        line = " ".join(line.split())
        if not line:
            continue
        plain = line.lstrip("# *")
        prefix = re.match(
            r"^(?:worked )?(proof|example|problem|question|solution|derivation|theorem)\b",
            plain,
            re.IGNORECASE,
        )
        if prefix:
            kind = prefix[1].lower().replace("question", "problem")
        elif source == "extraction" and _SECTION_HEADING.fullmatch(line):
            kind = "heading"
        elif _QUESTION.match(line):
            kind = "problem"
        elif re.fullmatch(r"\$\$\s*\\text\{[^{}]+\}\s*\$\$", line) or line.startswith(
            "#"
        ):
            kind = "heading"
        elif _DISPLAY.fullmatch(line) or re.search(r"[=∑∫≈]", line):
            kind = "equation"
        elif len(line) < 80 and not line.endswith("."):
            kind = "heading"
        else:
            kind = "paragraph"
        digest = hashlib.sha256(line.encode()).hexdigest()[:12]
        rows.append(
            {
                "block_id": f"{file_id}/{number}/{source}/{len(rows) + 1}/{digest}",
                "page_number": number,
                "source": source,
                "kind": kind,
                "verify_with_image": source == "transcription" or kind == "equation",
                "text": line,
            }
        )
    return rows


def _assign_questions(rows: list[Row], entities: list[Row]) -> None:
    """Mark each block with the question it belongs to, across page breaks."""
    current = None
    for row in rows:
        number = row["page_number"]
        start = _QUESTION.match(row["text"])
        if start:
            current = question_at(entities, number, start[1] or start[2])
        elif current is None or number not in current["pages"]:
            continued = question_at(entities, number, None)
            current = (
                continued if continued and continued["pages"][0] < number else None
            )
        if current:
            row["question_id"] = current["question_id"]


# Short explanation lines between equations, which look like headings.
_CONNECTIVE = re.compile(
    r"(?i)(?:since|so|thus|hence|then|therefore|by|using|where|because|which|"
    r"and|now|taking|substituting|plugging|applying|letting|it follows)\b"
)


def _derivations(file_id: int, rows: list[Row]) -> list[Row]:
    """Runs of two or more equations, with their short connecting text.

    A labeled derivation or proof opens a run. Runs continue onto the next
    page, so one derivation can span a page break.
    """
    groups: list[Row] = []
    run: list[Row] = []

    def close() -> None:
        while run and run[-1]["kind"] != "equation":
            run.pop()
        if sum(r["kind"] == "equation" for r in run) >= 2:
            ids = [r["block_id"] for r in run]
            parent = f"{file_id}/derivation/{run[0]['page_number']}/{ids[0].rsplit('/', 1)[-1]}"
            for r in run:
                r["parent"] = parent
            groups.append(
                {
                    "block_id": parent,
                    "page_number": run[0]["page_number"],
                    "pages": sorted({r["page_number"] for r in run}),
                    "source": run[0]["source"],
                    "kind": "derivation",
                    "verify_with_image": True,
                    "children": ids,
                    "text": " ".join(r["text"] for r in run),
                }
            )
        run.clear()

    for row in rows:
        kind = row["kind"]
        if kind in ("derivation", "proof"):
            close()
            run.append(row)
        elif kind == "equation" or (
            run
            and kind in ("paragraph", "heading")
            and len(row["text"]) <= 200
            and (kind == "paragraph" or _CONNECTIVE.match(row["text"]))
        ):
            run.append(row)
        else:
            close()
    close()
    return groups


def navigate(
    snapshot: Row, args: Row, file_text: data.FileText, transcripts: data.Transcripts
) -> Row:
    c, f = data.find_file(snapshot, args["file_id"])
    pages = file_text(f) or []
    record = transcripts(f) or {}
    scans = record.get("pages", {})
    available = set(range(1, len(pages) + 1)) | set(scans)
    first, last = (
        args.get("first_page", 1),
        args.get("last_page", max(available, default=1)),
    )
    if "last_page" in args and first > last:
        raise data.CanvasLookupError("last_page must be at least first_page")
    phrase = " ".join(args.get("phrase", "").split())
    if len(phrase) > 500:
        raise data.CanvasLookupError("phrase must be at most 500 characters")
    pattern = re.compile(re.escape(phrase), re.IGNORECASE) if phrase else None
    width = args.get("context_chars", 120)
    rows = []
    blocks = args.get("view") == "blocks"
    if not blocks and ("after_block" in args or "block_kind" in args):
        raise data.CanvasLookupError("Block filters require view=blocks")
    entities = []
    if blocks or args.get("view") == "questions":
        entities = questions(f["id"], page_texts(f, file_text, transcripts))
    if args.get("view") == "questions":
        if "phrase" in args:
            raise data.CanvasLookupError("Search questions with view=pages")
        rows = [q for q in entities if any(first <= n <= last for n in q["pages"])]
        return {
            "file_id": f["id"],
            "course_id": c["id"],
            "name": f.get("display_name"),
            "url": data.file_url(snapshot, c, f["id"]),
            "question_count": len(entities),
            **page(rows, args, snapshot),
        }
    for number in sorted(available):
        if not first <= number <= last:
            continue
        typed = pages[number - 1] if number <= len(pages) else ""
        sources = [("transcription", scans.get(number)), ("extraction", typed)]
        if blocks:
            for source, raw in sources:
                if raw and raw.strip():
                    rows.extend(_blocks(f["id"], number, source, raw))
                    break
            continue
        for source, raw in sources:
            text = " ".join((raw or "").split())
            if not text:
                continue
            match = pattern.search(text) if pattern else None
            if pattern and not match:
                continue
            start = max(0, match.start() - width) if match else 0
            end = match.end() + width if match else width * 2
            rows.append(
                {
                    "page_number": number,
                    "source": source,
                    "verify_with_image": source == "transcription",
                    "excerpt": text[start:end],
                    "characters": len(text),
                    "matches": sum(1 for _ in pattern.finditer(text))
                    if pattern
                    else None,
                }
            )
            break
        else:
            if not pattern:
                rows.append({"page_number": number, "source": "no text"})
    if blocks:
        _assign_questions(rows, entities)
        groups = _derivations(f["id"], rows)
        position = {row["block_id"]: i for i, row in enumerate(rows)}
        candidates = rows
        if args.get("block_kind") == "derivation":
            grouped = {child for g in groups for child in g["children"]}
            candidates = sorted(
                groups
                + [
                    r
                    for r in rows
                    if r["kind"] == "derivation" and r["block_id"] not in grouped
                ],
                key=lambda r: position[r.get("children", [r["block_id"]])[0]],
            )
        elif "block_kind" in args:
            candidates = [r for r in rows if r["kind"] == args["block_kind"]]
        anchors = {
            **position,
            **{g["block_id"]: position[g["children"][-1]] for g in groups},
        }
        waiting = args.get("after_block")
        if waiting and waiting not in anchors:
            raise data.CanvasLookupError("Block missing or stale in this range")
        selected = []
        for row in candidates:
            first_child = position[row.get("children", [row["block_id"]])[0]]
            last_child = position[row.get("children", [row["block_id"]])[-1]]
            if waiting and first_child <= anchors[waiting]:
                continue
            text = row.pop("text")
            match = pattern.search(text) if pattern else None
            if pattern and not match:
                continue
            start = max(0, match.start() - width) if match else 0
            row.update(
                excerpt=text[start : start + 2 * width + len(phrase)],
                previous_block=rows[first_child - 1]["block_id"]
                if first_child
                else None,
                next_block=rows[last_child + 1]["block_id"]
                if last_child + 1 < len(rows)
                else None,
            )
            selected.append(row)
        rows = selected
    return {
        "file_id": f["id"],
        "course_id": c["id"],
        "name": f.get("display_name"),
        "url": data.file_url(snapshot, c, f["id"]),
        "indexed_pages": len(available),
        "transcribed_pages": len(scans),
        "transcribed_by": record.get("model"),
        "cached": bool(f.get("local_path")),
        **page(rows, args, snapshot),
    }

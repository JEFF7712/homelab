"""Resolve Canvas references and navigate version-matched document text."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlsplit

import canvas_data as data
from canvas_query import PAGE, Row, array, page, schema

Key = tuple[str, int | str]
KINDS = ["assignment", "file", "page", "announcement", "syllabus", "module"]
RELATIONS = ["links_to", "linked_from", "belongs_to", "contains", "same_module"]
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
        "description": "Read PDF bookmarks with view=outline, browse page previews or find a literal phrase across extracted and transcribed pages. Numbers are 1-based. Inspect uncertain pages with read_course_file. Previews are text snippets, not authored headings.",
        "inputSchema": schema(
            {
                "file_id": {"type": "integer", "minimum": 1},
                "view": {
                    "type": "string",
                    "enum": ["pages", "outline"],
                    "default": "pages",
                },
                "phrase": {"type": "string"},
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
        rows.append({"relation": relation, **target, **extra})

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
    for number in sorted(available):
        if not first <= number <= last:
            continue
        typed = pages[number - 1] if number <= len(pages) else ""
        sources = [("transcription", scans.get(number)), ("extraction", typed)]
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

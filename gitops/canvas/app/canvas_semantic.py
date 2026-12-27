"""Semantic search with a static embedding model, standard library only.

The model is minishlab/potion-base-8M (MIT): a model2vec distillation of
BAAI/bge-base-en-v1.5 whose embedding of a text is the normalized mean of
its tokens' rows. That needs no neural network at query time, just a BERT
WordPiece tokenizer and row lookups, so it runs in the plain Python image.
Both files are pinned to a Hugging Face revision and checked by SHA-256.

The sync worker indexes chunks of every extracted file (once per file
version), of lecture-video captions (once per caption version) and of the
snapshot's syllabi, pages, assignments and announcements (reusing vectors
whose text is unchanged). Queries rank
chunks by cosine similarity; search_course_materials fuses that ranking
with the keyword ranking.
"""

from __future__ import annotations

import array
import hashlib
import json
import math
import struct
import unicodedata
import urllib.request
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import canvas_data as data

REPO = "minishlab/potion-base-8M"
REVISION = "bf8b056651a2c21b8d2565580b8569da283cab23"
FILES = {
    "model.safetensors": "f65d0f325faadc1e121c319e2faa41170d3fa07d8c89abd48ca5358d9a223de2",
    "tokenizer.json": "e67e803f624fb4d67dea1c730d06e1067e1b14d830e2c2202569e3ef0f70bb50",  # gitleaks:allow SHA-256 of a public file
}
CHUNK_WORDS = 160
EXCERPT_CHARS = 320
# Calibrated on the live corpus (2026-11-30): real queries' useful hits sit
# at 0.43-0.72; nonsense strings reach 0.55 through subword noise, which the
# vocabulary-coverage rule in Index.search removes instead of this floor.
MIN_SIMILARITY = 0.40
INDEX_FORMAT = 2  # 2: chunks carry a content hash for deduplication


def content_hash(text: str) -> str:
    """Identical text in two files (a lecture and a combined deck) hashes alike."""
    return hashlib.sha1(" ".join(text.lower().split()).encode()).hexdigest()[:16]


def confidence(similarity: float) -> str:
    return "high" if similarity >= 0.6 else "medium" if similarity >= 0.5 else "low"


def ensure_model(model_dir: Path) -> None:
    """Download the pinned model files once; refuse anything with another digest."""
    model_dir.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        target = model_dir / name
        if target.exists() and _sha256(target) == digest:
            continue
        url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}"
        partial = target.with_name(name + ".part")
        with (
            urllib.request.urlopen(url, timeout=120) as response,
            partial.open("wb") as out,
        ):
            while chunk := response.read(1 << 20):
                out.write(chunk)
        if _sha256(partial) != digest:
            partial.unlink()
            raise RuntimeError(
                f"{name} from {REPO}@{REVISION[:12]} failed its digest check"
            )
        partial.replace(target)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _is_punctuation(char: str) -> bool:
    code = ord(char)
    if 33 <= code <= 47 or 58 <= code <= 64 or 91 <= code <= 96 or 123 <= code <= 126:
        return True
    return unicodedata.category(char).startswith("P")


def _is_cjk(code: int) -> bool:
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x20000 <= code <= 0x2A6DF
        or 0xF900 <= code <= 0xFAFF
        or 0x2F800 <= code <= 0x2FA1F
    )


class Tokenizer:
    """BERT uncased WordPiece, as the model's tokenizer.json configures it."""

    def __init__(self, spec: dict[str, Any]) -> None:
        model = spec["model"]
        if model.get("type") != "WordPiece":
            raise ValueError("expected a WordPiece tokenizer")
        self.vocab: dict[str, int] = model["vocab"]
        self.unk = self.vocab.get(model.get("unk_token", "[UNK]"))
        self.prefix = model.get("continuing_subword_prefix", "##")
        self.max_chars = int(model.get("max_input_chars_per_word", 100))

    def normalize(self, text: str) -> str:
        out = []
        for char in text:
            code = ord(char)
            if (
                code == 0
                or code == 0xFFFD
                or unicodedata.category(char) in {"Cc", "Cf"}
                and char not in "\t\n\r"
            ):
                continue
            if char in "\t\n\r" or unicodedata.category(char) == "Zs":
                out.append(" ")
            elif _is_cjk(code):
                out.append(f" {char} ")
            else:
                out.append(char)
        # Lowercasing with strip_accents unset strips accents, as BERT does.
        lowered = unicodedata.normalize("NFD", "".join(out).lower())
        return "".join(c for c in lowered if unicodedata.category(c) != "Mn")

    def words(self, text: str) -> Iterable[str]:
        for word in self.normalize(text).split():
            current = []
            for char in word:
                if _is_punctuation(char):
                    if current:
                        yield "".join(current)
                        current = []
                    yield char
                else:
                    current.append(char)
            if current:
                yield "".join(current)

    def ids(self, text: str) -> list[int]:
        out: list[int] = []
        for word in self.words(text):
            if len(word) > self.max_chars:
                continue
            start, pieces = 0, []
            while start < len(word):
                end = len(word)
                piece = None
                while start < end:
                    candidate = (
                        word[start:end] if start == 0 else self.prefix + word[start:end]
                    )
                    if candidate in self.vocab:
                        piece = self.vocab[candidate]
                        break
                    end -= 1
                if piece is None:
                    pieces = []  # an unknown word maps to [UNK], which is dropped
                    break
                pieces.append(piece)
                start = end
            out.extend(pieces)
        return out


class Model:
    """Static embeddings: the normalized mean of the tokens' rows."""

    def __init__(self, model_dir: Path, preload: bool = False) -> None:
        self.tokenizer = Tokenizer(
            json.loads((model_dir / "tokenizer.json").read_text())
        )
        self.path = model_dir / "model.safetensors"
        with self.path.open("rb") as handle:
            size = struct.unpack("<Q", handle.read(8))[0]
            header = json.loads(handle.read(size))
        tensor = header["embeddings"]
        if tensor["dtype"] != "F32":
            raise ValueError("expected float32 embeddings")
        self.rows, self.dims = tensor["shape"]
        self.offset = 8 + size + tensor["data_offsets"][0]
        self.table: array.array[float] | None = None
        if preload:
            with self.path.open("rb") as handle:
                handle.seek(self.offset)
                self.table = array.array("f")
                self.table.frombytes(handle.read(self.rows * self.dims * 4))

    def _row(self, handle: Any, token: int) -> array.array[float]:
        if self.table is not None:
            return self.table[token * self.dims : (token + 1) * self.dims]
        handle.seek(self.offset + token * self.dims * 4)
        row = array.array("f")
        row.frombytes(handle.read(self.dims * 4))
        return row

    def embed(self, text: str) -> array.array[float] | None:
        counts = Counter(self.tokenizer.ids(text))
        if not counts:
            return None
        with self.path.open("rb") as handle:
            rows = [
                (self._row(handle, token), weight) for token, weight in counts.items()
            ]
        total = [0.0] * self.dims
        for row, weight in rows:
            if weight == 1:
                total = [a + b for a, b in zip(total, row, strict=True)]
            else:
                total = [a + weight * b for a, b in zip(total, row, strict=True)]
        norm = math.sqrt(math.sumprod(total, total))
        if norm == 0:
            return None
        return array.array("f", (value / norm for value in total))


def chunks(text: str) -> list[str]:
    words = text.split()
    return [
        " ".join(words[i : i + CHUNK_WORDS]) for i in range(0, len(words), CHUNK_WORDS)
    ]


def _write(base: Path, meta: dict[str, Any], vectors: list[array.array[float]]) -> None:
    base.parent.mkdir(parents=True, exist_ok=True)
    blob = base.with_name(base.name + ".f32.tmp")
    with blob.open("wb") as out:
        for vector in vectors:
            vector.tofile(out)
    blob.replace(base.with_name(base.name + ".f32"))
    temporary = base.with_name(base.name + ".json.tmp")
    temporary.write_text(json.dumps(meta, separators=(",", ":")))
    temporary.replace(base.with_name(base.name + ".json"))


def _read(base: Path, dims: int) -> tuple[dict[str, Any], array.array[float]] | None:
    try:
        meta = json.loads(base.with_name(base.name + ".json").read_text())
        vectors = array.array("f")
        vectors.frombytes(base.with_name(base.name + ".f32").read_bytes())
    except (FileNotFoundError, ValueError):
        return None
    if len(vectors) != len(meta.get("chunks", [])) * dims:
        return None
    return meta, vectors


def _snapshot_documents(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    docs = []
    for course in snapshot.get("courses", []):
        for kind, title, text, reference in data.documents(snapshot, course, None):
            if (
                kind in {"file", "file text", "module item", "video"}
                or not text.strip()
            ):
                continue
            docs.append(
                {
                    "course_id": course["id"],
                    "kind": kind,
                    "title": title,
                    "text": text,
                    **reference,
                }
            )
    return docs


def build(data_dir: Path, snapshot: dict[str, Any], model_dir: Path) -> int:
    """Bring the index up to date; returns how many chunks were embedded."""
    ensure_model(model_dir)
    model = Model(model_dir, preload=True)
    index = data_dir / "vectors"
    embedded = 0
    loader = data.file_text_loader(data_dir)
    transcripts = data.transcript_loader(data_dir)
    for course in snapshot.get("courses", []):
        for entry in course.get("files", []):
            pages = loader(entry) or []
            transcript = transcripts(entry) or {}
            transcribed = transcript.get("pages", {})
            if not pages and not transcribed:
                continue
            base = index / "files" / str(entry["id"])
            existing = _read(base, model.dims)
            identity = data.file_cache_identity(entry)
            # Transcriptions arrive page by page, so they are part of the key.
            signature = [transcript.get("model"), sorted(transcribed)]
            if (
                existing
                and all(existing[0].get(k) == v for k, v in identity.items())
                and existing[0].get("format") == INDEX_FORMAT
                and existing[0].get("transcribed", [None, []]) == signature
            ):
                continue
            meta_chunks, vectors = [], []
            sources = [("text", n, page) for n, page in enumerate(pages, 1)] + [
                ("transcription", n, text) for n, text in sorted(transcribed.items())
            ]
            for source, number, page in sources:
                for piece in chunks(page):
                    vector = model.embed(piece)
                    if vector is None:
                        continue
                    meta_chunks.append(
                        {
                            "page_number": number,
                            "excerpt": piece[:EXCERPT_CHARS],
                            "hash": content_hash(piece),
                            **({"source": source} if source != "text" else {}),
                        }
                    )
                    vectors.append(vector)
                    embedded += 1
            _write(
                base,
                {
                    "course_id": course["id"],
                    "file_id": entry["id"],
                    "title": entry.get("display_name"),
                    **identity,
                    "format": INDEX_FORMAT,
                    "transcribed": signature,
                    "chunks": meta_chunks,
                },
                vectors,
            )
    captions = data.caption_loader(data_dir)
    indexed_videos = set()
    for course in snapshot.get("courses", []):
        for video in course.get("videos", []):
            record = captions(video)
            if not record:
                continue
            key = video.get("entry_id") or video["video_id"]
            base = index / "videos" / f"{course['id']}-{key}"
            indexed_videos.add(base.name)
            signature = [
                record.get("caption"),
                content_hash(json.dumps(record["cues"])),
                INDEX_FORMAT,
            ]
            existing = _read(base, model.dims)
            if existing and existing[0].get("signature") == signature:
                continue
            meta_chunks, vectors = [], []
            for start, end, text in data.caption_segments(record):
                vector = model.embed(text)
                if vector is None:
                    continue
                meta_chunks.append(
                    {
                        "start": data.clock(start),
                        "end": data.clock(end),
                        "excerpt": text[:EXCERPT_CHARS],
                        "hash": content_hash(text),
                    }
                )
                vectors.append(vector)
                embedded += 1
            _write(
                base,
                {
                    "course_id": course["id"],
                    "video_id": video["video_id"],
                    "title": data.video_title(video),
                    "url": video.get("url"),
                    "signature": signature,
                    "chunks": meta_chunks,
                },
                vectors,
            )
    for stale in (index / "videos").glob("*.json"):
        if stale.stem not in indexed_videos:
            stale.unlink(missing_ok=True)
            stale.with_suffix(".f32").unlink(missing_ok=True)
    # Syllabi, pages, assignments and announcements: reuse unchanged vectors.
    base = index / "snapshot"
    previous: dict[str, array.array[float]] = {}
    existing = _read(base, model.dims)
    if existing:
        meta, vectors = existing
        for i, chunk in enumerate(meta["chunks"]):
            previous[chunk["key"]] = vectors[i * model.dims : (i + 1) * model.dims]
    meta_chunks, vectors = [], []
    for doc in _snapshot_documents(snapshot):
        for piece in chunks(doc["text"]):
            key = hashlib.sha1(
                f"{doc['course_id']}|{doc['kind']}|{doc['title']}|{piece}".encode()
            ).hexdigest()
            vector = previous.get(key)
            if vector is None:
                vector = model.embed(piece)
                if vector is None:
                    continue
                embedded += 1
            meta_chunks.append(
                {
                    **{k: v for k, v in doc.items() if k != "text"},
                    "key": key,
                    "excerpt": piece[:EXCERPT_CHARS],
                    "hash": content_hash(piece),
                }
            )
            vectors.append(vector)
    _write(base, {"chunks": meta_chunks}, vectors)
    # Files no longer in the snapshot drop out of the index.
    known = {
        str(f["id"]) for c in snapshot.get("courses", []) for f in c.get("files", [])
    }
    for stale in (index / "files").glob("*.json"):
        if stale.stem not in known:
            stale.unlink(missing_ok=True)
            stale.with_suffix(".f32").unlink(missing_ok=True)
    return embedded


class Index:
    """Query side: loads the vectors once and reloads when the files change."""

    def __init__(self, data_dir: Path, model_dir: Path) -> None:
        self.data_dir = data_dir
        self.model_dir = model_dir
        self.model: Model | None = None
        self.stamp: tuple[Any, ...] | None = None
        self.entries: list[tuple[dict[str, Any], memoryview]] = []

    def available(self) -> bool:
        return (self.model_dir / "model.safetensors").exists() and (
            self.data_dir / "vectors" / "snapshot.json"
        ).exists()

    def _load(self) -> None:
        index = self.data_dir / "vectors"
        bases = [index / "snapshot"] + sorted(
            p.with_suffix("")
            for folder in ("files", "videos")
            for p in (index / folder).glob("*.json")
        )
        stamp = tuple(
            (str(b), b.with_name(b.name + ".json").stat().st_mtime_ns)
            for b in bases
            if b.with_name(b.name + ".json").exists()
        )
        if stamp == self.stamp:
            return
        if self.model is None:
            self.model = Model(self.model_dir)
        entries = []
        for base in bases:
            loaded = _read(base, self.model.dims)
            if not loaded:
                continue
            meta, vectors = loaded
            view = memoryview(vectors)
            for i, chunk in enumerate(meta["chunks"]):
                if base.name == "snapshot":
                    info = {k: v for k, v in chunk.items() if k not in {"key"}}
                elif base.parent.name == "videos":
                    info = {
                        "course_id": meta["course_id"],
                        "kind": "video",
                        "title": f"{meta.get('title')} @ {chunk['start']}",
                        "video_id": meta["video_id"],
                        "start": chunk["start"],
                        "end": chunk["end"],
                        "url": meta.get("url"),
                        "excerpt": chunk["excerpt"],
                        "hash": chunk.get("hash"),
                    }
                else:
                    info = {
                        "course_id": meta["course_id"],
                        "kind": "transcription"
                        if chunk.get("source") == "transcription"
                        else "file text",
                        "title": f"{meta.get('title')} p.{chunk['page_number']}",
                        "file_id": meta["file_id"],
                        "page_number": chunk["page_number"],
                        "excerpt": chunk["excerpt"],
                        "hash": chunk.get("hash"),
                    }
                entries.append(
                    (info, view[i * self.model.dims : (i + 1) * self.model.dims])
                )
        self.entries = entries
        self.stamp = stamp

    def search(
        self, query: str, course_ids: set[int], limit: int
    ) -> list[tuple[float, dict[str, Any]]]:
        self._load()
        assert self.model is not None
        if not self.covers(query):
            return []
        vector = self.model.embed(query)
        if vector is None:
            return []
        scored = [
            (math.sumprod(vector, view), info)
            for info, view in self.entries
            if info["course_id"] in course_ids
        ]
        scored = [item for item in scored if item[0] >= MIN_SIMILARITY]
        scored.sort(key=lambda item: item[0], reverse=True)
        # One hit per document page (the best chunk stands for it), and one
        # per distinct text: duplicates are listed under also_in.
        pages: set[tuple[Any, ...]] = set()
        by_text: dict[str, dict[str, Any]] = {}
        out: list[tuple[float, dict[str, Any]]] = []
        for score, info in scored:
            page = (
                info["course_id"],
                info["kind"],
                info["title"],
                info.get("url"),
                info.get("file_id"),
                info.get("page_number"),
            )
            if page in pages:
                continue
            pages.add(page)
            digest = info.get("hash")
            if digest and digest in by_text:
                first = by_text[digest]
                first.setdefault("also_in", []).append(
                    {
                        k: info[k]
                        for k in ("title", "file_id", "page_number", "page", "url")
                        if info.get(k) is not None
                    }
                )
                continue
            hit = {**info, "confidence": confidence(score)}
            if digest:
                by_text[digest] = hit
            out.append((score, hit))
            if len(out) >= limit:
                break
        return out

    def covers(self, query: str) -> bool:
        """Abstain on queries the model cannot read: no query word is a whole
        vocabulary token (random strings split into meaningless subwords)."""
        assert self.model is not None
        vocab = self.model.tokenizer.vocab
        words = [w for w in self.model.tokenizer.words(query) if w.isalnum()]
        return any(w in vocab for w in words)

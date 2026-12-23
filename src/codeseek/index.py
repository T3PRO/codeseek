"""The index: one SQLite file with symbols, words, vectors and calls."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import subprocess
import textwrap
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .embed import Embedder, Vectors
from .parse import GRAMMARS, Symbol, symbols

SKIP = {"node_modules", ".venv", "venv", "dist", "build", "vendor", "target", "__pycache__"}
MAX_BYTES = 1_000_000
VERSION = "2"
WEIGHT = 16.0
"""How much more a place in the list by meaning counts. Chosen with evals/run.py."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS about (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file (path TEXT PRIMARY KEY, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS symbol (
  id INTEGER PRIMARY KEY, file TEXT NOT NULL REFERENCES file ON DELETE CASCADE,
  name TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL, language TEXT NOT NULL,
  first INTEGER NOT NULL, last INTEGER NOT NULL, doc TEXT NOT NULL, code TEXT NOT NULL,
  vector BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS symbol_file ON symbol (file);
CREATE TABLE IF NOT EXISTS call (
  symbol_id INTEGER NOT NULL REFERENCES symbol ON DELETE CASCADE, name TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS call_name ON call (name);
CREATE INDEX IF NOT EXISTS call_symbol ON call (symbol_id);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5 (name, doc, code, tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS forget AFTER DELETE ON symbol
  BEGIN DELETE FROM words WHERE rowid = old.id; END;
"""


@dataclass(frozen=True)
class Hit:
    file: str
    path: str
    kind: str
    language: str
    start: int
    end: int
    doc: str
    code: str
    score: float


@dataclass(frozen=True)
class Changes:
    files: int
    symbols: int
    removed: int


def split_words(text: str) -> str:
    """parseHTTPDate and parse_http_date both become "parse http date"."""
    text = re.sub(r"([a-z0-9])([A-Z])|([A-Z])([A-Z][a-z])", r"\1\3 \2\4", text)
    return re.sub(r"[^A-Za-z0-9]+", " ", text).lower().strip()


def _describe(file: str, symbol: Symbol) -> str:
    """What the model reads. The start of a function says the most, so the end may be cut."""
    head = f"{symbol.language} {symbol.kind} {split_words(symbol.path)} in {split_words(file)}"
    return f"{head}\n{symbol.doc[:500]}\n{symbol.code[:1200]}"


def source_files(root: Path) -> Iterator[Path]:
    """In a git repository, everything that git does not ignore."""
    done = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=False,
    )
    names: Iterable[Path]
    if done.returncode == 0:
        names = (root / name for name in done.stdout.decode("utf-8", "replace").split("\0") if name)
    else:
        names = root.rglob("*")
    for path in sorted(set(names)):
        inside = path.relative_to(root).parts
        if path.suffix.lower() in GRAMMARS and not SKIP.intersection(inside) and path.is_file():
            # A link could lead out of the repository.
            if path.is_symlink() or path.stat().st_size > MAX_BYTES:
                continue
            yield path


class Index:
    def __init__(self, path: str | Path, embedder: Embedder) -> None:
        self.embedder = embedder
        self.weight = WEIGHT
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)
        self._matrix: tuple[Vectors, Vectors] | None = None
        made_with = f"{VERSION} {embedder.name}"
        row = self._db.execute("SELECT value FROM about WHERE key = 'made with'").fetchone()
        if row is None or row["value"] != made_with:
            # Vectors of two models cannot be compared, so everything is read again.
            with self._db:
                self._db.execute("DELETE FROM file")
                self._db.execute("REPLACE INTO about VALUES ('made with', ?)", (made_with,))

    def update(self, root: Path) -> Changes:
        """Read new and changed files, and forget deleted ones."""
        known = {row["path"]: row["hash"] for row in self._db.execute("SELECT * FROM file")}
        seen, changed = set(), []
        for path in source_files(root):
            name = path.relative_to(root).as_posix()
            source = path.read_bytes()
            key = hashlib.sha256(source).hexdigest()
            seen.add(name)
            if known.get(name) != key:
                changed.append((name, key, symbols(name, source)))
        gone = known.keys() - seen
        flat = [(name, symbol) for name, _, found in changed for symbol in found]
        texts = [_describe(name, symbol) for name, symbol in flat]
        vectors = self.embedder.documents(texts) if texts else np.zeros((0, 1), dtype=np.float32)
        with self._db:
            drop = [(name,) for name in gone] + [(name,) for name, _, _ in changed]
            self._db.executemany("DELETE FROM file WHERE path = ?", drop)
            self._db.executemany(
                "INSERT INTO file VALUES (?, ?)", [(name, key) for name, key, _ in changed]
            )
            for (name, symbol), vector in zip(flat, vectors, strict=True):
                self._insert(name, symbol, vector)
        self._matrix = None
        return Changes(len(changed), len(flat), len(gone))

    def _insert(self, file: str, s: Symbol, vector: Vectors) -> None:
        code = textwrap.dedent(s.indent + s.code)
        row = (file, s.name, s.path, s.kind, s.language, s.start, s.end, s.doc, code)
        done = self._db.execute(
            "INSERT INTO symbol (file, name, path, kind, language, first, last, doc, code, vector)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*row, vector.astype(np.float32).tobytes()),
        )
        self._db.execute(
            "INSERT INTO words (rowid, name, doc, code) VALUES (?, ?, ?, ?)",
            (done.lastrowid, split_words(s.path), s.doc, split_words(s.code)),
        )
        self._db.executemany(
            "INSERT INTO call VALUES (?, ?)", [(done.lastrowid, name) for name in s.calls]
        )

    def _by_words(self, query: str, limit: int) -> list[int]:
        words = dict.fromkeys(split_words(query).split())
        if not words:
            return []
        rows = self._db.execute(
            "SELECT rowid FROM words WHERE words MATCH ? ORDER BY bm25(words, 4, 2, 1) LIMIT ?",
            (" OR ".join(f'"{word}"' for word in words), limit),
        )
        return [row["rowid"] for row in rows]

    def _by_meaning(self, query: str, limit: int) -> list[int]:
        if self._matrix is None:
            rows = self._db.execute("SELECT id, vector FROM symbol").fetchall()
            if not rows:
                return []
            vectors = np.frombuffer(b"".join(row["vector"] for row in rows), dtype=np.float32)
            ids = np.array([row["id"] for row in rows], dtype=np.float32)
            self._matrix = ids, vectors.reshape(len(rows), -1)
        ids, matrix = self._matrix
        best = np.argsort(-(matrix @ self.embedder.query(query)))[:limit]
        return [int(ids[n]) for n in best]

    def search(
        self,
        query: str,
        limit: int = 10,
        language: str | None = None,
        folder: str = "",
        way: str = "both",
    ) -> list[Hit]:
        """Two lists, by words and by meaning, become one (reciprocal rank fusion).

        A function with exactly the name that was asked for always comes first.
        """
        depth = 1000 if language or folder else 100
        lists = []
        if way in ("both", "words"):
            lists.append((1.0, self._by_words(query, depth)))
        if way in ("both", "meaning"):
            lists.append((self.weight, self._by_meaning(query, depth)))
        scores: dict[int, float] = {}
        for weight, found in lists:
            for rank, id in enumerate(found):
                scores[id] = scores.get(id, 0) + weight / (60 + rank)
        if way == "both":
            for row in self._db.execute(
                "SELECT id FROM symbol WHERE name = ?1 OR path = ?1", (query.strip(),)
            ):
                scores[row["id"]] = scores.get(row["id"], 0) + 100
        hits: list[Hit] = []
        for id, score in sorted(scores.items(), key=lambda pair: -pair[1]):
            hit = self._hit(id, score)
            if language in (None, hit.language) and hit.file.startswith(folder):
                hits.append(hit)
            if len(hits) == limit:
                break
        return hits

    def _hit(self, id: int, score: float = 0) -> Hit:
        r = self._db.execute("SELECT * FROM symbol WHERE id = ?", (id,)).fetchone()
        place = (r["file"], r["path"], r["kind"], r["language"], r["first"], r["last"])
        return Hit(*place, r["doc"], r["code"], score)

    def callers(self, name: str) -> list[Hit]:
        """Functions that call something with this name. The name is compared, not the type."""
        rows = self._db.execute(
            "SELECT DISTINCT s.id FROM call c JOIN symbol s ON s.id = c.symbol_id"
            " WHERE c.name = ? ORDER BY s.file, s.first",
            (name.split(".")[-1],),
        ).fetchall()
        return [self._hit(row["id"]) for row in rows]

    def size(self) -> tuple[int, int]:
        row = self._db.execute(
            "SELECT (SELECT count(*) FROM file) files, (SELECT count(*) FROM symbol) symbols"
        ).fetchone()
        return row["files"], row["symbols"]

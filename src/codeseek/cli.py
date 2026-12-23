"""Command line. The index is updated before each search, which is fast when little has changed."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from .embed import Bge
from .index import Hit, Index


def index_file(root: Path) -> Path:
    """The index is in the cache folder of the user, and not in the repository."""
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "codeseek"
    base.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(str(root).encode()).hexdigest()[:12]
    return base / f"{root.name}-{key}.db"


def show(hits: Sequence[Hit], lines: int) -> str:
    parts = []
    for hit in hits:
        code = hit.code.splitlines()
        text = [f"{hit.file}:{hit.start}  {hit.path}", *(f"    {line}" for line in code[:lines])]
        if len(code) > lines > 0:
            text.append(f"    ... {len(code) - lines} more lines")
        parts.append("\n".join(text))
    return "\n\n".join(parts) or "nothing found"


def main(argv: Sequence[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", type=Path, default=Path(), help="the folder with the code")
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", action="store_true", help="for other programs")
    output.add_argument("--lines", type=int, default=6, help="lines of code for each result")
    parser = argparse.ArgumentParser(prog="codeseek", description="Search code by what it does.")
    commands = parser.add_subparsers(dest="command", required=True)
    find = commands.add_parser("find", parents=[common, output], help="search in plain words")
    find.add_argument("query", nargs="+")
    find.add_argument("--limit", type=int, default=5)
    find.add_argument("--language")
    find.add_argument("--folder", default="", help="only files whose path starts like this")
    callers = commands.add_parser("callers", parents=[common, output], help="who calls this?")
    callers.add_argument("name")
    serve = commands.add_parser("serve", parents=[common], help="start the web page")
    serve.add_argument("--port", type=int, default=8007)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        print(f"codeseek: {root} is not a folder", file=sys.stderr)
        return 2
    index = Index(index_file(root), Bge())
    changes = index.update(root)
    if changes.files or changes.removed:
        note = f"read {changes.files} files with {changes.symbols} symbols"
        print(f"{note}, removed {changes.removed}", file=sys.stderr)
    if args.command == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(index, root.name), host="127.0.0.1", port=args.port)
        return 0
    if args.command == "find":
        hits = index.search(" ".join(args.query), args.limit, args.language, args.folder)
    else:
        hits = index.callers(args.name)
    print(json.dumps([asdict(hit) for hit in hits]) if args.json else show(hits, args.lines))
    return int(not hits)


if __name__ == "__main__":
    raise SystemExit(main())

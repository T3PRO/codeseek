"""Finds functions of the Python standard library from the first sentence of their docstring.

The docstrings are removed before the code goes into the index, so only the code can match.

    uv run python evals/run.py
"""

from __future__ import annotations

import ast
import json
import random
import sysconfig
import tempfile
import time
from pathlib import Path

from codeseek import Index
from codeseek.embed import Bge

PACKAGES = "json http email urllib logging csv.py zipfile shutil.py tarfile.py sched.py smtplib.py ftplib.py calendar.py difflib.py textwrap.py heapq.py statistics.py fractions.py gzip.py configparser.py argparse.py mailbox.py imaplib.py ipaddress.py".split()  # fmt: skip # noqa: E501


def without_docs(source: str) -> tuple[str, list[tuple[str, str]]]:
    """The code without docstrings, and pairs of function name and first sentence."""
    lines, pairs = source.splitlines(), []
    remove = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.FunctionDef | ast.ClassDef | ast.AsyncFunctionDef | ast.Module):
            continue
        doc = ast.get_docstring(node)
        if doc is None:
            continue
        text = node.body[0]
        remove.append((text.lineno, text.end_lineno or text.lineno, text.col_offset))
        first = " ".join(doc.split("\n\n")[0].split()).split(". ")[0]
        long_enough = 5 <= len(first.split()) <= 30
        if isinstance(node, ast.FunctionDef) and long_enough and len(node.body) > 1:
            pairs.append((node.name, first))
    for start, end, column in remove:
        lines[start - 1 : end] = [" " * column + "pass"] + [""] * (end - start)
    return "\n".join(lines) + "\n", pairs


def measure(index: Index, questions: list[tuple[str, str, str]], way: str) -> dict[str, float]:
    ranks, times = [], []
    for file, name, text in questions:
        begin = time.perf_counter()
        hits = index.search(text, limit=10, way=way)
        times.append(time.perf_counter() - begin)
        found = [(hit.file, hit.path.split(".")[-1]) for hit in hits]
        ranks.append(found.index((file, name)) + 1 if (file, name) in found else 99)
    top = [sum(rank <= n for rank in ranks) / len(ranks) for n in (1, 5, 10)]
    mrr = round(sum(1 / rank for rank in ranks if rank < 99) / len(ranks), 3)
    middle = sorted(times)[len(times) // 2] * 1000
    return {"first": top[0], "five": top[1], "ten": top[2], "mrr": mrr, "ms": round(middle, 1)}


def main() -> None:
    library = Path(sysconfig.get_paths()["stdlib"])
    questions = []
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder) / "code"
        for name in PACKAGES:
            path = library / name
            for file in [path] if path.is_file() else sorted(path.rglob("*.py")):
                code, pairs = without_docs(file.read_text("utf-8"))
                target = root / file.relative_to(library)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(code)
                where = target.relative_to(root).as_posix()
                questions += [(where, name, text) for name, text in pairs]
        index = Index(Path(folder) / "index.db", Bge())
        started = time.perf_counter()
        changes = index.update(root)
        spent = time.perf_counter() - started
        again = time.perf_counter()
        index.update(root)
        again = time.perf_counter() - again
        # Half of the questions choose the mix. The other half never had an influence on anything.
        chosen = random.Random(1).sample(questions, 600)
        practice, exam = chosen[:300], chosen[300:]
        size = (Path(folder) / "index.db").stat().st_size / 1e6
        print(f"{changes.files} files, {changes.symbols} symbols in {spent:.0f} s, {size:.0f} MB")
        print(f"second run without changes: {again * 1000:.0f} ms\n")
        print("Practice questions, first place / MRR for each weight of the meaning:")
        practiced = {}
        for weight in (1, 2, 4, 8, 16):
            index.weight = weight
            practiced[weight] = measure(index, practice, "both")
            print(f"  {weight:2}: {practiced[weight]['first']:.0%} / {practiced[weight]['mrr']}")
        index.weight = max(practiced, key=lambda weight: practiced[weight]["mrr"])
        print(f"\nExam questions, weight {index.weight}:\n")
        print("| Way | First place | First five | First ten | MRR | Median time |")
        print("|---|---|---|---|---|---|")
        result: dict[str, object] = {"weight": index.weight, "practice": practiced}
        for way in ("words", "meaning", "both"):
            row = result[way] = measure(index, exam, way)
            cells = " | ".join(f"{row[name]:.0%}" for name in ("first", "five", "ten"))
            print(f"| {way} | {cells} | {row['mrr']:.2f} | {row['ms']:.0f} ms |")
    Path("evals/results/stdlib.json").write_text(json.dumps(result, indent=1) + "\n")


if __name__ == "__main__":
    main()

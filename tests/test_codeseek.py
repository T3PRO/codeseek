import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from codeseek import Index, symbols
from codeseek.api import create_app
from codeseek.cli import main
from codeseek.embed import WordHash
from codeseek.index import source_files, split_words

SHOP = '''
"""Prices."""

def total_price(items):
    """Adds up the basket."""
    return sum(price_of(item) for item in items)

class Basket:
    """Things that a customer wants."""

    limit = 10

    def add(self, item):
        self.items.append(item)
        return total_price(self.items)

    @property
    def size(self):
        def helper():
            return len(self.items)
        return helper()
'''


def names(path: str, code: str) -> list[tuple[str, str, str]]:
    return [(s.path, s.kind, s.doc) for s in symbols(path, code.encode())]


def test_python() -> None:
    found = {s.path: s for s in symbols("shop.py", SHOP.encode())}
    assert list(found) == ["total_price", "Basket", "Basket.add", "Basket.size"]
    assert found["total_price"].doc == "Adds up the basket."
    assert found["total_price"].calls == ("sum", "price_of")
    assert (found["total_price"].start, found["total_price"].end) == (4, 6)
    basket = found["Basket"]
    assert "limit = 10" in basket.code
    assert "def add(self, item):" in basket.code
    assert "append" not in basket.code


def test_other_languages() -> None:
    typescript = """
/** Loads the user. */
export const load = async (id: string): Promise<User> => { return get<User>(id).json() }

// far away

export class Store extends Base {
  // Saves one row.
  save(row: Row) { this.db.write(new Entry(row)) }
}
const five = 5
interface Row { id: string }
"""
    assert names("a.ts", typescript) == [
        ("load", "function", "Loads the user."),
        ("Store", "type", ""),
        ("Store.save", "function", "Saves one row."),
        ("Row", "type", ""),
    ]
    found = {s.path: s.calls for s in symbols("a.ts", typescript.encode())}
    assert found["load"] == ("json", "get")
    assert found["Store.save"] == ("write", "Entry")
    go = """package a
// Get finds
// a value.
func (s *Store) Get(k string) int { return s.find(k) }
// Store keeps.
type Store struct { a int }"""
    assert names("a.go", go) == [
        ("Store.Get", "function", "Get finds\na value."),
        ("Store", "type", "Store keeps."),
    ]
    java = """/** A lamp. */
class Lamp {
  Lamp() {}
  /** Turns on. */
  void on() { bulb.light(); }
}"""
    assert names("Lamp.java", java) == [
        ("Lamp", "type", "A lamp."),
        ("Lamp.Lamp", "function", ""),
        ("Lamp.on", "function", "Turns on."),
    ]
    assert names("a.jsx", "function App() { return <p>hi</p> }") == [("App", "function", "")]


def test_broken_and_strange_code() -> None:
    assert next(s.path for s in symbols("a.py", b"def ok(): pass\ndef broken(:\n")) == "ok"
    assert symbols("a.py", b"") == []
    assert symbols("a.py", b"\xff\xfe\x00") == []
    deep = b"x = " + b"(" * 3000 + b"1" + b")" * 3000 + b"\ndef after(): pass\n"
    assert [s.path for s in symbols("a.py", deep)] == ["after"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("parseHTTPDate", "parse http date"),
        ("parse_http_date", "parse http date"),
        ("Store.getById2", "store get by id2"),
        ("--", ""),
    ],
)
def test_split_words(text: str, expected: str) -> None:
    assert split_words(text) == expected


@pytest.fixture
def code(tmp_path: Path) -> Path:
    root = tmp_path / "code"
    (root / "web").mkdir(parents=True)
    (root / "shop.py").write_text(SHOP)
    (root / "web" / "send.ts").write_text(
        "// Sends a letter.\nfunction sendMail() { total_price() }"
    )
    (root / "notes.txt").write_text("total price")
    return root


def test_search(code: Path) -> None:
    index = Index(":memory:", WordHash())
    changes = index.update(code)
    assert (changes.files, changes.symbols, changes.removed) == (2, 5, 0)
    assert index.size() == (2, 5)
    for way in ("both", "words", "meaning"):
        assert index.search("send mail", way=way)[0].path == "sendMail"
    assert index.search("adds up the basket")[0].path == "total_price"
    assert {h.language for h in index.search("total price", language="typescript")} == {
        "typescript"
    }
    assert {h.file for h in index.search("total price", folder="web/")} == {"web/send.ts"}
    assert len(index.search("total price", limit=1)) == 1
    assert index.search('"quotes" AND (', way="words") == []
    assert index.search("?!", way="words") == []
    assert [h.path for h in index.callers("total_price")] == ["Basket.add", "sendMail"]
    assert index.callers("nobody") == []


def test_methods_are_shown_without_the_indent_of_the_class(code: Path) -> None:
    (code / "deep.py").write_text(
        "class A:\n    class B:\n        def deep(self):\n            return 1\n"
    )
    index = Index(":memory:", WordHash())
    index.update(code)
    assert index.search("deep")[0].code == "def deep(self):\n    return 1"


def test_the_exact_name_comes_first(code: Path) -> None:
    (code / "more.py").write_text("\n".join(f"def size_{n}(): return size" for n in range(20)))
    index = Index(":memory:", WordHash())
    index.update(code)
    assert index.search("size")[0].path == "Basket.size"
    assert index.search("Basket.size")[0].path == "Basket.size"


def test_only_changes_are_read_again(code: Path, tmp_path: Path) -> None:
    file = tmp_path / "index.db"
    Index(file, WordHash()).update(code)
    index = Index(file, WordHash())
    assert index.update(code).files == 0
    (code / "shop.py").write_text("def new_name(): return 1")
    changes = index.update(code)
    assert (changes.files, changes.symbols) == (1, 1)
    assert index.search("basket", way="words") == []
    (code / "web" / "send.ts").unlink()
    assert index.update(code).removed == 1
    assert index.size() == (1, 1)
    assert index.callers("total_price") == []
    assert [h.path for h in index.search("send new name", way="meaning")] == ["new_name"]


def test_another_model_means_a_new_index(code: Path, tmp_path: Path) -> None:
    file = tmp_path / "index.db"
    Index(file, WordHash()).update(code)
    other = WordHash()
    other.name = "other"
    index = Index(file, other)
    assert index.size() == (0, 0)
    assert index.search("price") == []
    assert index.update(code).files == 2


def test_which_files(code: Path) -> None:
    (code / "node_modules").mkdir()
    (code / "node_modules" / "a.js").write_text("function a() {}")
    (code / "link.py").symlink_to("/etc/hostname")
    (code / "big.py").write_text("#" * 1_000_001)
    (code / "ignored.py").write_text("def secret(): pass")

    def found() -> list[str]:
        return [path.relative_to(code).as_posix() for path in source_files(code)]

    assert found() == ["ignored.py", "shop.py", "web/send.ts"]
    subprocess.run(["git", "init", "-q", str(code)], check=True)
    (code / ".gitignore").write_text("ignored.py\n")
    assert found() == ["shop.py", "web/send.ts"]


def test_page(code: Path) -> None:
    index = Index(":memory:", WordHash())
    index.update(code)
    client = TestClient(create_app(index, "shop"), base_url="http://localhost")
    assert client.get("/about").json() == {"title": "shop", "files": 2, "symbols": 5}
    assert client.get("/search", params={"q": "send mail"}).json()[0]["path"] == "sendMail"
    assert len(client.get("/callers", params={"name": "total_price"}).json()) == 2
    assert client.get("/search", params={"q": ""}).status_code == 422
    assert "<title>codeseek" in client.get("/").text
    assert client.get("/about", headers={"Host": "evil.example"}).status_code == 400


def test_cli(code: Path, tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr("codeseek.cli.Bge", WordHash)
    assert main(["find", "--root", str(code), "--lines", "1", "adds", "up", "the", "basket"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith(
        "shop.py:4  total_price\n    def total_price(items):\n    ... 2 more lines"
    )
    assert err == "read 2 files with 5 symbols, removed 0\n"
    assert main(["callers", "--root", str(code), "--json", "total_price"]) == 0
    out, err = capsys.readouterr()
    assert [hit["path"] for hit in json.loads(out)] == ["Basket.add", "sendMail"]
    assert err == ""
    assert main(["callers", "--root", str(code), "nobody"]) == 1
    assert main(["callers", "--root", str(code / "none"), "x"]) == 2
    assert not (code / ".codeseek").exists()


def test_word_hash() -> None:
    model = WordHash()
    assert np.allclose(model.documents(["a b"])[0], model.query("b a"))
    assert model.documents([""]).shape == (1, 256)

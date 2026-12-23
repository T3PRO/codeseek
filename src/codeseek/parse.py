"""Splits a source file into functions, methods and types with tree-sitter."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import PurePath

import tree_sitter_go
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser


@dataclass(frozen=True)
class Grammar:
    name: str
    load: Callable[[], object]
    functions: frozenset[str]
    types: frozenset[str]


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_JS_FUNCTIONS = _words(
    "function_declaration generator_function_declaration method_definition variable_declarator"
)
_JAVASCRIPT = Grammar(
    "javascript", tree_sitter_javascript.language, _JS_FUNCTIONS, _words("class_declaration")
)
_TS_TYPES = _words(
    "class_declaration abstract_class_declaration interface_declaration enum_declaration"
)
_PYTHON = Grammar(
    "python", tree_sitter_python.language, _words("function_definition"), _words("class_definition")
)
GRAMMARS = {
    ".py": _PYTHON,
    ".pyi": _PYTHON,
    ".js": _JAVASCRIPT,
    ".jsx": _JAVASCRIPT,
    ".mjs": _JAVASCRIPT,
    ".ts": Grammar(
        "typescript", tree_sitter_typescript.language_typescript, _JS_FUNCTIONS, _TS_TYPES
    ),
    ".tsx": Grammar("typescript", tree_sitter_typescript.language_tsx, _JS_FUNCTIONS, _TS_TYPES),
    ".go": Grammar(
        "go",
        tree_sitter_go.language,
        _words("function_declaration method_declaration"),
        _words("type_spec"),
    ),
    ".java": Grammar(
        "java",
        tree_sitter_java.language,
        _words("method_declaration constructor_declaration"),
        _words("class_declaration interface_declaration enum_declaration record_declaration"),
    ),
}
WRAPPERS = {"export_statement", "lexical_declaration", "variable_declaration", "type_declaration"}
CALLS = {
    "call": "function",
    "call_expression": "function",
    "method_invocation": "name",
    "new_expression": "constructor",
    "object_creation_expression": "type",
}


@dataclass(frozen=True)
class Symbol:
    name: str
    path: str
    """With the types around it, such as "Store.get"."""
    kind: str
    """function or type"""
    language: str
    start: int
    end: int
    doc: str
    code: str
    indent: str
    """The spaces before the first line, which are not a part of the code."""
    calls: tuple[str, ...]


@cache
def _parser(suffix: str) -> Parser:
    return Parser(Language(GRAMMARS[suffix].load()))


def _text(node: Node | None) -> str:
    return (node.text or b"").decode("utf-8", "replace") if node else ""


def _name(node: Node) -> str:
    name = _text(node.child_by_field_name("name"))
    receiver = node.child_by_field_name("receiver")  # func (s *Store) Get in Go
    for child in _inside(receiver) if receiver else ():
        if child.type == "type_identifier":
            return f"{_text(child)}.{name}"
    return name


def _inside(node: Node) -> Iterator[Node]:
    # A loop and not recursion: generated files can be nested very deep.
    todo = list(reversed(node.children))
    while todo:
        child = todo.pop()
        yield child
        todo.extend(reversed(child.children))


def _clean(comment: str) -> str:
    lines = (line.strip().lstrip("/*#").rstrip("*/").strip() for line in comment.splitlines())
    return "\n".join(lines).strip()


def _doc(node: Node, language: str) -> str:
    if language == "python":
        body = node.child_by_field_name("body")
        first = body.named_children[0] if body and body.named_children else None
        if first and first.type == "expression_statement" and first.named_children:
            first = first.named_children[0]
        if first is None or first.type != "string":
            return ""
        parts = [_text(child) for child in first.children if child.type == "string_content"]
        return "\n".join(line.strip() for line in "".join(parts).strip().splitlines())
    # In the other languages, the comment stands above, and above words such as "export".
    while node.parent and node.parent.type in WRAPPERS:
        node = node.parent
    comments: list[str] = []
    row, before = node.start_point.row, node.prev_sibling
    while before and "comment" in before.type and row - before.end_point.row <= 1:
        comments.insert(0, _clean(_text(before)))
        row, before = before.start_point.row, before.prev_sibling
    return "\n".join(comments)


def _calls(node: Node) -> tuple[str, ...]:
    found: dict[str, None] = {}
    for child in _inside(node):
        if field := CALLS.get(child.type):
            # The last part of "self.store.get" or "find(x).get" is the name that is called.
            text = re.sub(r"<[^()]*>$", "", _text(child.child_by_field_name(field)))
            if name := re.search(r"[^\W\d]\w*$", text):
                found[name[0]] = None
    return tuple(found)


def _is_function(node: Node, grammar: Grammar) -> bool:
    if node.type != "variable_declarator":
        return node.type in grammar.functions
    value = node.child_by_field_name("value")
    return value is not None and value.type in ("arrow_function", "function_expression")


def _outline(node: Node, grammar: Grammar) -> str:
    """A type without the bodies of its functions. They are symbols of their own."""
    source, start = node.text or b"", node.start_byte
    parts, position = [], 0
    for child in _inside(node):
        body = child.child_by_field_name("body") if _is_function(child, grammar) else None
        if body and body.start_byte - start >= position:
            parts.append(source[position : body.start_byte - start] + b"...")
            position = body.end_byte - start
    return b"".join([*parts, source[position:]]).decode("utf-8", "replace")


def _indent(source: bytes, node: Node) -> str:
    before = source[node.start_byte - node.start_point.column : node.start_byte]
    return "" if before.strip() else before.decode()


def symbols(path: str, source: bytes) -> list[Symbol]:
    suffix = PurePath(path).suffix.lower()
    grammar = GRAMMARS[suffix]
    found: list[Symbol] = []
    todo: list[tuple[Node, str, bool]] = [(_parser(suffix).parse(source).root_node, "", False)]
    while todo:
        node, around, in_function = todo.pop()
        is_type, is_function = node.type in grammar.types, _is_function(node, grammar)
        if (is_type or is_function) and (name := _name(node)) and not (in_function and is_function):
            full = f"{around}.{name}" if around else name
            found.append(
                Symbol(
                    name=name.split(".")[-1],
                    path=full,
                    kind="type" if is_type else "function",
                    language=grammar.name,
                    start=node.start_point.row + 1,
                    end=node.end_point.row + 1,
                    doc=_doc(node, grammar.name),
                    code=_outline(node, grammar) if is_type else _text(node),
                    indent=_indent(source, node),
                    calls=() if is_type else _calls(node),
                )
            )
            around, in_function = full, is_function
        # Small functions inside a function belong to it and are not listed.
        todo.extend((child, around, in_function) for child in reversed(node.named_children))
    return found

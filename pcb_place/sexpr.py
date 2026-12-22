"""Minimal S-expression reader for KiCad files that keeps source offsets.

Offsets let the writer patch the original text in place instead of
re-serialising the whole board, so everything it does not touch stays
byte-identical.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_TOKEN = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+', re.S)


class QStr(str):
    """A quoted string atom (as opposed to a bare symbol or number)."""


@dataclass
class Node:
    name: str
    start: int
    end: int = -1
    items: list = field(default_factory=list)

    def children(self, name: str | None = None) -> list["Node"]:
        return [c for c in self.items if isinstance(c, Node) and (name is None or c.name == name)]

    def child(self, name: str) -> "Node | None":
        for c in self.items:
            if isinstance(c, Node) and c.name == name:
                return c
        return None

    def atoms(self) -> list[str]:
        return [a for a in self.items if not isinstance(a, Node)]

    def walk(self):
        yield self
        for c in self.children():
            yield from c.walk()


def _unquote(tok: str) -> QStr:
    body = tok[1:-1]
    body = re.sub(r'\\(.)', lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), body)
    return QStr(body)


def parse(text: str) -> Node:
    stack: list[Node] = []
    root: Node | None = None
    expect_name = False
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if tok == "(":
            node = Node(name="", start=m.start())
            if stack:
                stack[-1].items.append(node)
            stack.append(node)
            expect_name = True
            continue
        if tok == ")":
            if not stack:
                raise ValueError(f"unbalanced ')' at offset {m.start()}")
            node = stack.pop()
            node.end = m.end()
            if not stack:
                root = node
                break
            continue
        if not stack:
            raise ValueError(f"atom outside any list at offset {m.start()}")
        atom = _unquote(tok) if tok.startswith('"') else tok
        if expect_name:
            stack[-1].name = str(atom)
            expect_name = False
        else:
            stack[-1].items.append(atom)
    if root is None:
        raise ValueError("no complete S-expression found")
    return root


def fnum(s: str) -> float:
    return float(s)


def fmt_num(v: float) -> str:
    """Format a number the way KiCad does: shortest form, no trailing zeros."""
    v = round(v, 6)
    if v == 0:
        return "0"
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s

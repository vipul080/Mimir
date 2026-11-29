"""Structural edits: change code by naming the function/class to replace,
not by matching exact text. An edit that would break the file's syntax is
refused before anything is written."""
from __future__ import annotations

import textwrap

from .codemap import CodeMap
from .lang import backend_for


class EditError(Exception):
    pass


def replace_symbol(cm: CodeMap, name: str, new_source: str) -> str:
    """Replace the full definition of `name` (decorators/annotations included)
    with `new_source`. Indentation is adjusted automatically. Returns the file path."""
    hits = cm.find(name)
    if not hits:
        raise EditError(f"No symbol named '{name}'.")
    if len(hits) > 1:
        options = ", ".join(f"{h.file}:{h.qualname}@{h.start}" for h in hits)
        raise EditError(f"'{name}' matches {len(hits)} symbols: {options}. "
                        f"Pick one with 'file:Qual.name' or 'Qual.name@line'.")
    sym = hits[0]
    backend = backend_for(sym.file)

    info = cm.file_info(sym.file)
    new_block = textwrap.indent(textwrap.dedent(new_source).strip("\n"), " " * sym.col).splitlines()
    # the symbol may start mid-line (e.g. Java annotation on the same line); keep what precedes it
    first = info.lines[sym.start - 1]
    prefix = first[:sym.col] if first[:sym.col].strip() else ""
    if prefix and new_block:
        new_block[0] = prefix + new_block[0].lstrip()
    new_lines = info.lines[: sym.start - 1] + new_block + info.lines[sym.end:]
    new_text = "\n".join(new_lines) + "\n"

    before = backend.syntax_error("\n".join(info.lines))
    after = backend.syntax_error(new_text)
    if after and not before:
        raise EditError(f"Rejected: the edit would cause a syntax error at {after}. Nothing was written.")

    _write_keeping_eol(cm.root / sym.file, new_text)
    return sym.file


MAX_NEW_FILE = 200_000  # characters


def _write_keeping_eol(path, text: str) -> None:
    eol = "\r\n" if path.exists() and b"\r\n" in path.read_bytes() else "\n"
    with open(path, "w", encoding="utf-8", newline=eol) as f:
        f.write(text)


def create_file(cm: CodeMap, path: str, content: str) -> str:
    """Create a new file inside the project. Refuses to overwrite, to write
    outside the project or into hidden folders (.git, .mimir, ...), and, for
    supported languages, to write code that does not parse. Returns the path."""
    rel = cm.rel(path)  # raises if outside the project
    parts = rel.split("/")
    if any(p.startswith(".") for p in parts[:-1]):
        raise EditError(f"Refused: {rel} is inside a hidden folder.")
    target = cm.root / rel
    if target.exists():
        raise EditError(f"{rel} already exists. Use replace_symbol or insert_symbol to change it.")
    if len(content) > MAX_NEW_FILE:
        raise EditError(f"Refused: content is over {MAX_NEW_FILE} characters.")
    text = content if content.endswith("\n") else content + "\n"
    backend = backend_for(rel)
    if backend and (err := backend.syntax_error(text)):
        raise EditError(f"Rejected: the new file would have a syntax error at {err}. Nothing was written.")
    target.parent.mkdir(parents=True, exist_ok=True)
    _write_keeping_eol(target, text)
    return rel


def insert_symbol(cm: CodeMap, file: str, new_source: str,
                  after: str | None = None, into: str | None = None) -> tuple[str, int, int]:
    """Add a new function/method/class to an existing file:
      into="Class"   at the end of that class's body
      after="Name"   right after that symbol, at the same indentation
      neither        at the end of the file
    Indentation and blank lines are handled. Refused if it would break syntax.
    Returns (path, first line, last line) of the inserted code."""
    if after and into:
        raise EditError("Give either 'after' or 'into', not both.")
    rel = cm.rel(file)
    if not (cm.root / rel).is_file():
        raise EditError(f"No file {rel}. Use create_file to make it.")
    backend = backend_for(rel)
    if backend is None:
        raise EditError(f"{rel} is not a supported source file.")
    info = cm.file_info(rel)
    lines = list(info.lines)
    java = backend.name == "java"

    def pick(name: str, want_class: bool = False):
        hits = cm.find(f"{rel}:{name}")
        if want_class and len(hits) > 1:
            # a Java constructor has the same name as its class; prefer the class
            classes = [h for h in hits if h.kind == "class"]
            hits = classes if len(classes) == 1 else hits
        if not hits:
            raise EditError(f"No symbol '{name}' in {rel}.")
        if len(hits) > 1:
            raise EditError(f"'{name}' matches {len(hits)} symbols in {rel}: "
                            f"{', '.join(f'{h.qualname}@{h.start}' for h in hits)}. Add '@line'.")
        return hits[0]

    if into:
        cls = pick(into, want_class=True)
        if cls.kind != "class":
            raise EditError(f"'{into}' is a {cls.kind}, not a class.")
        depth = cls.qualname.count(".") + 1
        members = [s for s in info.symbols if s.qualname.startswith(cls.qualname + ".")
                   and s.qualname.count(".") == depth]
        indent = members[0].col if members else cls.col + 4
        insert_at = cls.end - 1 if java else cls.end   # Java: before the closing brace
    elif after:
        sym = pick(after)
        indent, insert_at = sym.col, sym.end
    else:
        indent = 0
        while lines and not lines[-1].strip():
            lines.pop()
        insert_at = len(lines)

    block = textwrap.indent(textwrap.dedent(new_source).strip("\n"), " " * indent).splitlines()
    if not block:
        raise EditError("Nothing to insert.")
    gap = 2 if (not java and indent == 0) else 1
    blank_before = 0
    while blank_before < insert_at and not lines[insert_at - 1 - blank_before].strip():
        blank_before += 1
    pad = [""] * max(0, gap - blank_before) if insert_at > 0 else []
    following = lines[insert_at:]
    pad_after = [""] if following and following[0].strip() and not (java and into) else []
    new_lines = lines[:insert_at] + pad + block + pad_after + following
    new_text = "\n".join(new_lines) + "\n"

    if (err := backend.syntax_error(new_text)) and not backend.syntax_error("\n".join(info.lines)):
        raise EditError(f"Rejected: the insert would cause a syntax error at {err}. Nothing was written.")
    _write_keeping_eol(cm.root / rel, new_text)
    start = insert_at + len(pad) + 1
    return rel, start, start + len(block) - 1

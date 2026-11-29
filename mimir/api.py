"""The single set of operations behind every way of using Mimir: the MCP
server, the command line and the dashboard all call these methods, so they
always behave the same. Every call is written to the activity log.

Mimir never contacts an AI provider and never reads credentials. The AI
calls Mimir, not the other way round."""
from __future__ import annotations

import difflib
import time
from pathlib import Path

from . import activity
from .checkpoints import Checkpoints
from .codemap import CodeMap
from .edits import EditError, create_file as _create_file, insert_symbol as _insert_symbol
from .edits import replace_symbol as _replace_symbol
from .lang import backend_for
from .feedback import check as _check

GUIDE = """Mimir gives you a structural view of the project{where}.
Use it to read only what you need instead of whole files:
1. repo_map            see the project's shape (files, classes, methods)
2. outline FILE        a file's signatures without bodies
3. get_symbol NAME     one function/method/class with line numbers
                       NAME: 'func', 'Class.method', 'path/File.java:Class.method',
                       add '@LINE' to pick one overload ('Cart.add@27')
4. who_calls NAME      every call site, before changing behaviour or a signature
5. checkpoint LABEL    save the project before a risky change; restore ID to undo,
                       list_checkpoints to see them, diff_since ID to review changes
6. check [FILES]       syntax, lint and related tests after every edit
7. insert_symbol FILE  add a new function/method/class: into CLASS (end of its
                       body), after NAME, or at the end of the file
8. create_file PATH    start a new file (never overwrites; code must parse)
9. replace_symbol      rewrite a whole function/class by name; refuses edits
                       that break syntax and returns related test results
For small edits (a few lines), use your own edit tool and then run check:
replace_symbol makes you write out the whole function, which costs more.
Supported languages: Python, Java."""

MAX_DIFF = 8000  # characters of each edit's diff kept in the activity log


class Mimir:
    def __init__(self, root: str | Path, actor: str = "ai"):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise NotADirectoryError(f"Project folder not found: {self.root}")
        self.actor = actor
        self.cm = CodeMap(self.root)
        self.cps = Checkpoints(self.root)

    def _logged(self, tool: str, args: dict, fn) -> str:
        """Run fn, log it, return its text. fn may return (text, extra) to add
        details for the dashboard (files touched, diffs, sizes)."""
        t = time.perf_counter()
        extra = None
        try:
            result = fn()
            if isinstance(result, tuple):
                result, extra = result
        except (EditError, ValueError, FileNotFoundError, NotADirectoryError) as e:
            result = f"ERROR: {e}"
        activity.write(self.root, tool, args, result, int((time.perf_counter() - t) * 1000),
                       by=self.actor, extra=extra)
        return result

    def _chars(self, rel: str) -> int:
        try:
            return len((self.root / rel).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return 0

    def guide(self) -> str:
        return GUIDE.format(where=f" at {self.root}")

    def repo_map(self) -> str:
        return self._logged("repo_map", {}, self.cm.repo_map)

    def outline(self, file: str) -> str:
        def run():
            text = self.cm.outline(file)
            rel = self.cm.rel(file)
            return text, {"files": [{"path": rel, "kind": "read"}], "full_chars": self._chars(rel)}
        return self._logged("outline", {"file": file}, run)

    def get_symbol(self, name: str) -> str:
        def run():
            hits = self.cm.find(name)
            if not hits:
                return f"No symbol named '{name}'. Try repo_map or outline FILE."
            text = "\n\n".join(self.cm.source(h) for h in hits)
            files = [{"path": h.file, "start": h.start, "end": h.end, "kind": "read"} for h in hits]
            return text, {"files": files, "full_chars": sum(self._chars(f) for f in {h.file for h in hits})}
        return self._logged("get_symbol", {"name": name}, run)

    def who_calls(self, name: str) -> str:
        def run():
            calls = self.cm.callers(name)
            if not calls:
                return f"No calls to '{name}' found."
            return "\n".join([f"{len(calls)} call(s) to '{name}' (matched by name):"] +
                             [f"  {c.file}:{c.line}  in {c.caller}  |  {c.text}" for c in calls])
        return self._logged("who_calls", {"name": name}, run)

    def replace_symbol(self, name: str, new_source: str) -> str:
        def run():
            hits = self.cm.find(name)
            before = (self.root / hits[0].file).read_text(encoding="utf-8", errors="replace") \
                if len(hits) == 1 else None
            rel = _replace_symbol(self.cm, name, new_source)
            after = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            diff = self._diff(rel, before, after)
            new = [s for s in self.cm.file_info(rel).symbols if s.qualname == hits[0].qualname
                   and abs(s.start - hits[0].start) < 5]
            span = {"start": new[0].start, "end": new[0].end} if new else {}
            text = f"Replaced {name} in {rel}.\n" + _check(self.cm, [rel])
            return text, {"files": [{"path": rel, "kind": "edit", **span}], "diff": diff}
        return self._logged("replace_symbol", {"name": name, "new_source": new_source}, run)

    def _diff(self, rel: str, before: str, after: str) -> str:
        diff = "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                              f"a/{rel}", f"b/{rel}", lineterm="", n=2))
        return diff[:MAX_DIFF]

    def create_file(self, path: str, content: str) -> str:
        def run():
            rel = _create_file(self.cm, path, content)
            n = len(content.splitlines()) or 1
            text = f"Created {rel} ({n} lines)."
            if backend_for(rel):
                text += "\n" + _check(self.cm, [rel])
            # no line range: highlighting a whole new file would hide the edits made to it later
            return text, {"files": [{"path": rel, "kind": "edit"}],
                          "diff": self._diff(rel, "", (self.root / rel).read_text(encoding="utf-8"))}
        return self._logged("create_file", {"path": path, "content": content}, run)

    def insert_symbol(self, file: str, new_source: str, after: str | None = None,
                      into: str | None = None) -> str:
        def run():
            rel = self.cm.rel(file)
            before = (self.root / rel).read_text(encoding="utf-8", errors="replace") \
                if (self.root / rel).is_file() else ""
            rel, start, end = _insert_symbol(self.cm, file, new_source, after=after, into=into)
            after_text = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            where = f"into {into}" if into else f"after {after}" if after else "at the end"
            text = f"Inserted {where} in {rel} at L{start}-{end}.\n" + _check(self.cm, [rel])
            return text, {"files": [{"path": rel, "kind": "edit", "start": start, "end": end}],
                          "diff": self._diff(rel, before, after_text)}
        args = {"file": file, "new_source": new_source, **({"after": after} if after else {}),
                **({"into": into} if into else {})}
        return self._logged("insert_symbol", args, run)

    def check(self, files: list[str] | None = None) -> str:
        return self._logged("check", {"files": files} if files else {}, lambda: _check(self.cm, files or None))

    def checkpoint(self, label: str = "") -> str:
        return self._logged("checkpoint", {"label": label}, lambda: f"Checkpoint {self.cps.create(label)} saved.")

    def list_checkpoints(self) -> str:
        def run():
            items = self.cps.list()
            if not items:
                return "No checkpoints yet."
            return "\n".join(f"{c['id']}  {c['time']}  {c['files']} files  {c['label']}" for c in items)
        return self._logged("list_checkpoints", {}, run)

    def diff_since(self, checkpoint_id: str) -> str:
        return self._logged("diff_since", {"checkpoint_id": checkpoint_id}, lambda: self.cps.diff(checkpoint_id))

    def restore(self, checkpoint_id: str) -> str:
        def run():
            r = self.cps.restore(checkpoint_id)
            if r["safety_checkpoint"] is None:
                return f"Already identical to {checkpoint_id}; nothing to do."
            text = (f"Restored to {checkpoint_id} (undo with restore {r['safety_checkpoint']}).\n"
                    f"modified: {r['modified']}\nre-created: {r['deleted']}\nremoved: {r['added']}")
            touched = r["modified"] + r["deleted"]
            return text, {"files": [{"path": f, "kind": "edit"} for f in touched]}
        return self._logged("restore", {"checkpoint_id": checkpoint_id}, run)

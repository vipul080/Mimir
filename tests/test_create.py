"""create_file and insert_symbol: what an AI needs to build code, not just change it."""
import ast
import shutil
from pathlib import Path

import pytest

from mimir import activity
from mimir.api import Mimir
from mimir.codemap import CodeMap
from mimir.edits import EditError, create_file, insert_symbol

DEMO_PY = Path(__file__).parent.parent / "demo_shop"
DEMO_JAVA = Path(__file__).parent.parent / "demo_shop_java"


@pytest.fixture
def py(tmp_path):
    shutil.copytree(DEMO_PY, tmp_path / "p")
    return tmp_path / "p"


@pytest.fixture
def java(tmp_path):
    shutil.copytree(DEMO_JAVA, tmp_path / "j", ignore=shutil.ignore_patterns("target"))
    return tmp_path / "j"


# ---------- create_file ----------

def test_create_file_makes_folders_and_runs_checks(tmp_path):
    out = Mimir(tmp_path).create_file("pkg/util.py", "def twice(x):\n    return 2 * x\n")
    assert out.startswith("Created pkg/util.py (2 lines).") and "RESULT: ok" in out
    assert (tmp_path / "pkg/util.py").read_text() == "def twice(x):\n    return 2 * x\n"
    entry = activity.read(tmp_path)[-1]
    assert entry["tool"] == "create_file" and "+def twice(x):" in entry["diff"]
    assert entry["files"] == [{"path": "pkg/util.py", "kind": "edit"}]  # no line highlight for a new file


def test_create_file_allows_non_code_files(tmp_path):
    out = Mimir(tmp_path).create_file("README.md", "# Hello")
    assert out == "Created README.md (1 lines)."
    assert (tmp_path / "README.md").read_text() == "# Hello\n"


@pytest.mark.parametrize("path,msg", [
    ("../outside.py", "outside the project"),
    (".git/hooks/pre-commit.py", "hidden folder"),
    (".mimir/activity.jsonl", "hidden folder"),
])
def test_create_file_refuses_dangerous_paths(tmp_path, path, msg):
    out = Mimir(tmp_path).create_file(path, "x = 1\n")
    assert out.startswith("ERROR") and msg in out
    assert not (tmp_path.parent / "outside.py").exists()


def test_create_file_never_overwrites(py):
    before = (py / "shop/cart.py").read_text()
    with pytest.raises(EditError, match="already exists"):
        create_file(CodeMap(py), "shop/cart.py", "x = 1\n")
    assert (py / "shop/cart.py").read_text() == before


def test_create_file_refuses_broken_code(tmp_path):
    with pytest.raises(EditError, match="syntax error"):
        create_file(CodeMap(tmp_path), "bad.py", "def f(:\n    pass\n")
    with pytest.raises(EditError, match="syntax error"):
        create_file(CodeMap(tmp_path), "Bad.java", "class Bad { void f( { }")
    assert not (tmp_path / "bad.py").exists() and not (tmp_path / "Bad.java").exists()


# ---------- insert_symbol: Python ----------

def test_insert_method_into_python_class(py):
    rel, start, end = insert_symbol(CodeMap(py), "shop/cart.py",
                                    "def count(self) -> int:\n    return sum(i.qty for i in self.items)\n",
                                    into="Cart")
    text = (py / rel).read_text()
    ast.parse(text)
    assert "\n\n    def count(self) -> int:\n        return sum(i.qty for i in self.items)\n" in text
    assert CodeMap(py).find("Cart.count")[0].start == start and end == start + 1


def test_insert_function_after_another_uses_two_blank_lines(py):
    insert_symbol(CodeMap(py), "shop/pricing.py", "def half(price):\n    return price / 2\n",
                  after="apply_discount")
    text = (py / "shop/pricing.py").read_text()
    assert "percent is 0-100, not 0-1\n\n\ndef half(price):\n    return price / 2\n\n\ndef add_tax" in text


def test_insert_at_end_of_file(py):
    insert_symbol(CodeMap(py), "shop/pricing.py", "def zero():\n    return 0")
    assert (py / "shop/pricing.py").read_text().endswith("2)\n\n\ndef zero():\n    return 0\n")


def test_insert_refuses_broken_code_and_bad_targets(py):
    cm = CodeMap(py)
    before = (py / "shop/cart.py").read_text()
    with pytest.raises(EditError, match="syntax error"):
        insert_symbol(cm, "shop/cart.py", "def broken(:\n    pass", into="Cart")
    with pytest.raises(EditError, match="not a class"):
        insert_symbol(cm, "shop/cart.py", "def x(self): pass", into="Cart.total")
    with pytest.raises(EditError, match="No symbol"):
        insert_symbol(cm, "shop/cart.py", "def x(self): pass", into="Nope")
    with pytest.raises(EditError, match="create_file"):
        insert_symbol(cm, "shop/missing.py", "def x(): pass")
    with pytest.raises(EditError, match="either"):
        insert_symbol(cm, "shop/cart.py", "def x(self): pass", into="Cart", after="Item")
    assert (py / "shop/cart.py").read_text() == before


# ---------- insert_symbol: Java ----------

def test_insert_method_into_java_class_before_closing_brace(java):
    rel = "src/main/java/shop/Pricing.java"
    insert_symbol(CodeMap(java), rel,
                  "/** Half price. */\npublic static double half(double price) {\n    return price / 2;\n}",
                  into="Pricing")
    text = (java / rel).read_text()
    assert text.rstrip().endswith(
        "    /** Half price. */\n    public static double half(double price) {\n        return price / 2;\n    }\n}")
    assert CodeMap(java).find("Pricing.half")


def test_insert_into_java_nested_record_owner(java):
    rel = "src/main/java/shop/Cart.java"
    insert_symbol(CodeMap(java), rel, "public int size() {\n    return items.size();\n}", after="total")
    assert "    public int size() {\n        return items.size();\n    }" in (java / rel).read_text()


def test_api_logs_insert_with_diff_and_lines(py):
    out = Mimir(py).insert_symbol("shop/cart.py", "def empty(self):\n    return not self.items\n", into="Cart")
    assert out.startswith("Inserted into Cart in shop/cart.py at L") and "RESULT:" in out
    entry = activity.read(py)[-1]
    assert entry["files"][0]["kind"] == "edit" and entry["files"][0]["start"] > 1
    assert "+    def empty(self):" in entry["diff"]

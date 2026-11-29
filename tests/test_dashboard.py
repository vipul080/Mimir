import json
import shutil
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from mimir import activity
from mimir.api import Mimir
from mimir.dashboard import App, make_handler

DEMO = Path(__file__).parent.parent / "demo_shop"
FIX = "def apply_discount(price, percent):\n    return price - price * percent / 100\n"


@pytest.fixture
def proj(tmp_path):
    dst = tmp_path / "demo_shop"
    shutil.copytree(DEMO, dst)
    return dst


@pytest.fixture
def server(proj):
    app = App(proj)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, 0))
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(app, port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}"
    httpd.shutdown()


def get(url):
    try:
        with urllib.request.urlopen(url) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_reads_are_logged_with_files_lines_and_sizes(proj):
    m = Mimir(proj)
    m.get_symbol("Cart.total")
    m.outline("shop/pricing.py")
    sym, out = activity.read(proj)
    assert sym["files"][0]["path"] == "shop/cart.py" and sym["files"][0]["start"] > 0
    assert sym["full_chars"] > sym["result_chars"]
    assert out["files"] == [{"path": "shop/pricing.py", "kind": "read"}]


def test_edits_are_logged_with_their_diff(proj):
    Mimir(proj).replace_symbol("apply_discount", FIX)
    [entry] = activity.read(proj)
    assert entry["files"][0]["kind"] == "edit"
    assert "-    return price - price * percent  # bug" in entry["diff"]
    assert "+    return price - price * percent / 100" in entry["diff"]


def test_refused_edit_has_no_diff(proj):
    Mimir(proj).replace_symbol("apply_discount", "def apply_discount(:\n  pass")
    [entry] = activity.read(proj)
    assert entry["result_head"].startswith("ERROR") and "diff" not in entry


def test_state_reports_touched_files_context_and_history(proj):
    m = Mimir(proj)
    m.get_symbol("apply_discount")
    m.check()
    m.replace_symbol("apply_discount", FIX)
    s = App(proj).state(0)
    t = s["touched"]["shop/pricing.py"]
    assert t["read"] and t["edit"] and {r["kind"] for r in t["ranges"]} == {"read", "edit"}
    assert s["context"]["lookups"] == 1 and s["context"]["saved"] > 0
    assert [h["ok"] for h in s["check_history"]] == [False, True]


def test_human_actions_do_not_count_as_ai_touches(proj):
    App(proj).m.get_symbol("apply_discount")  # dashboard API runs as 'human'
    assert App(proj).state(0)["touched"] == {}


def test_tree_and_file_endpoints(server):
    code, tree = get(server + "/api/tree")
    assert code == 200 and {"path": "shop/cart.py", "lang": "python"} in tree["files"]
    code, f = get(server + "/api/file?path=shop/cart.py")
    assert code == 200 and f["lang"] == "python"
    assert any(s["qualname"] == "Cart.total" for s in f["symbols"])
    assert f["lines"][0].startswith('"""')


@pytest.mark.parametrize("bad", ["../../etc/passwd", "..%2F..%2Fsecret.py", "C:/Windows/win.ini",
                                 "/etc/passwd", "conftest.py/../../x.py", ".mimir/activity.jsonl"])
def test_file_endpoint_only_serves_project_source_files(server, bad):
    code, body = get(server + "/api/file?path=" + bad)
    assert code == 400 and "lines" not in body


def test_requests_from_other_hosts_are_refused(server):
    req = urllib.request.Request(server + "/api/file?path=shop/cart.py", headers={"Host": "evil.example:80"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403

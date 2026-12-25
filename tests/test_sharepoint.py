import pytest

from costing_agent import sharepoint
from costing_agent.sharepoint import GRAPH, Graph, load_env


class FakeResp:
    def __init__(self, data, status=200, content=b""):
        self._d, self.status_code, self.content, self.text = data, status, content, str(data)

    def json(self):
        return self._d


class FakeSession:
    """Answers GETs from a dict {url: response}; records every call. Only .get exists: read-only."""
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append((url, params, headers))
        return self.pages[url]


def test_paging_follows_next_link():
    s = FakeSession({
        GRAPH + "/sites/S/drives": FakeResp({"value": [{"id": "d1"}], "@odata.nextLink": "https://next/page2"}),
        "https://next/page2": FakeResp({"value": [{"id": "d2"}]}),
    })
    g = Graph(lambda: "tok", s)
    assert [d["id"] for d in g.drives("S")] == ["d1", "d2"]
    assert s.calls[0][2] == {"Authorization": "Bearer tok"}


def test_children_path_is_quoted_and_walk_recurses():
    s = FakeSession({
        GRAPH + "/drives/D/root:/Inquiries%202024:/children":
            FakeResp({"value": [{"name": "12686 X", "folder": {}}, {"name": "a.xlsx", "size": 1}]}),
        GRAPH + "/drives/D/root:/Inquiries%202024/12686%20X:/children":
            FakeResp({"value": [{"name": "Costing.xlsx", "size": 5}]}),
    })
    g = Graph(lambda: "t", s)
    got = [p for p, _ in g.walk("D", "/Inquiries 2024/")]
    assert got == ["Inquiries 2024/12686 X", "Inquiries 2024/12686 X/Costing.xlsx", "Inquiries 2024/a.xlsx"]


def test_site_by_url():
    s = FakeSession({GRAPH + "/sites/uem.sharepoint.com:/sites/Estimation": FakeResp({"id": "site1"})})
    assert Graph(lambda: "t", s).site_by_url(
        "https://uem.sharepoint.com/sites/Estimation/Shared%20Documents/Forms/AllItems.aspx")["id"] == "site1"


def test_http_error_is_raised():
    s = FakeSession({GRAPH + "/me": FakeResp({"error": "denied"}, status=403)})
    with pytest.raises(RuntimeError, match="403"):
        Graph(lambda: "t", s).get("/me")


def test_download_skips_unchanged(tmp_path):
    dest = tmp_path / "f.xlsx"
    item = {"id": "i1", "name": "f.xlsx", "size": 3, "lastModifiedDateTime": "2020-01-01T00:00:00Z"}
    s = FakeSession({GRAPH + "/drives/D/items/i1/content": FakeResp(None, content=b"abc")})
    g = Graph(lambda: "t", s)
    assert g.download("D", item, dest) is True and dest.read_bytes() == b"abc"
    assert g.download("D", item, dest) is False          # same size, local copy newer
    assert len(s.calls) == 1


def test_load_env(tmp_path, monkeypatch):
    monkeypatch.delenv("TENANT_ID", raising=False)
    monkeypatch.delenv("CLIENT_ID", raising=False)
    env = tmp_path / ".env"
    env.write_text("# ids\nTENANT_ID=abc\nCLIENT_ID='def'\n", encoding="utf-8")
    assert load_env(env) == {"TENANT_ID": "abc", "CLIENT_ID": "def"}
    monkeypatch.setenv("TENANT_ID", "x")
    with pytest.raises(SystemExit, match="CLIENT_ID"):
        load_env(tmp_path / "missing.env")


def test_pull_only_inquiry_folders_and_useful_files(tmp_path):
    from costing_agent.sharepoint import pull
    ch = lambda p: GRAPH + f"/drives/D/root:/{p}:/children"
    s = FakeSession({
        ch("Lib"): FakeResp({"value": [{"name": "2024", "folder": {}}, {"name": "readme.pdf", "size": 1}]}),
        ch("Lib/2024"): FakeResp({"value": [{"name": "12686 Client", "folder": {}}]}),
        ch("Lib/2024/12686%20Client"): FakeResp({"value": [
            {"id": "a", "name": "UEM_12686_R0 - Costing Sheet.xlsx", "size": 3, "lastModifiedDateTime": "2020-01-01T00:00:00Z"},
            {"id": "b", "name": "frame.dwg", "size": 3},
            {"id": "c", "name": "huge.pdf", "size": 900 * 2**20},
            {"name": "RFQ", "folder": {}}]}),
        ch("Lib/2024/12686%20Client/RFQ"): FakeResp({"value": [
            {"id": "d", "name": "spec.pdf", "size": 3, "lastModifiedDateTime": "2020-01-01T00:00:00Z"}]}),
        GRAPH + "/drives/D/items/a/content": FakeResp(None, content=b"abc"),
        GRAPH + "/drives/D/items/d/content": FakeResp(None, content=b"xyz"),
    })
    g = Graph(lambda: "t", s)
    assert pull(g, "D", "Lib", tmp_path, dry_run=True)["files"] == 2
    n = pull(g, "D", "Lib", tmp_path)
    assert n["downloaded"] == 2
    assert (tmp_path / "2024" / "12686 Client" / "RFQ" / "spec.pdf").read_bytes() == b"xyz"
    assert pull(g, "D", "Lib", tmp_path)["unchanged"] == 2


def test_plan_pull_order_folders_and_only_filter():
    from costing_agent.sharepoint import plan_pull
    ch = lambda p: GRAPH + f"/drives/D/root:/{p}:/children"
    s = FakeSession({
        ch("PM"): FakeResp({"value": [{"name": "1706", "folder": {}}, {"name": "1708", "folder": {}},
                                      {"name": "12686 inquiry", "folder": {}}]}),
        ch("PM/1706"): FakeResp({"value": [{"id": "a", "name": "BOM.xlsx", "size": 3}]}),
    })
    seen = []
    todo = plan_pull(Graph(lambda: "t", s), "D", "PM", digits=4, only={"1706"}, progress=seen.append)
    assert [p for p, _ in todo] == ["PM/1706/BOM.xlsx"] and seen == ["1706"]
    assert not any("1708" in c[0] or "12686" in c[0] for c in s.calls)      # skipped folders never opened


def test_retries_on_drop_and_throttle():
    class ConnectionError(Exception):          # same name as requests' error
        pass

    class Flaky:
        def __init__(self):
            self.n = 0

        def get(self, url, headers=None, params=None, timeout=None):
            self.n += 1
            if self.n == 1:
                raise ConnectionError("Remote end closed connection")
            if self.n == 2:
                r = FakeResp({}, status=429)
                r.headers = {"Retry-After": "3"}
                return r
            return FakeResp({"ok": 1})

    waits = []
    g = Graph(lambda: "t", Flaky())
    r = g._send(GRAPH + "/me", sleep=waits.append)
    assert r.json() == {"ok": 1} and waits == [2, 3.0]


def test_module_never_writes_to_graph():
    import inspect
    src = inspect.getsource(sharepoint)
    for verb in (".post(", ".put(", ".patch(", ".delete("):
        assert verb not in src


def test_401_refreshes_token_once_and_retries():
    tokens = iter(["old", "new"])
    cur = {"t": next(tokens)}

    class S:
        def __init__(self):
            self.seen = []

        def get(self, url, headers=None, params=None, timeout=None):
            self.seen.append(headers["Authorization"])
            return FakeResp({"ok": 1}) if headers["Authorization"] == "Bearer new" else FakeResp({}, status=401)

    s = S()
    g = Graph(lambda: cur["t"], s, refresh_fn=lambda: cur.update(t=next(tokens)))
    assert g.get("/me") == {"ok": 1} and s.seen == ["Bearer old", "Bearer new"]


def test_pull_continues_after_a_failed_file(tmp_path):
    from costing_agent.sharepoint import pull
    ch = lambda p: GRAPH + f"/drives/D/root:/{p}:/children"
    s = FakeSession({
        ch("Lib"): FakeResp({"value": [{"name": "12686", "folder": {}}]}),
        ch("Lib/12686"): FakeResp({"value": [
            {"id": "a", "name": "a.xlsx", "size": 3}, {"id": "b", "name": "b.xlsx", "size": 3}]}),
        GRAPH + "/drives/D/items/a/content": FakeResp(None, status=403),
        GRAPH + "/drives/D/items/b/content": FakeResp(None, content=b"abc"),
    })
    n = pull(Graph(lambda: "t", s), "D", "Lib", tmp_path)
    assert n["failed"] == 1 and n["downloaded"] == 1


def test_pull_saves_list_and_resume_skips_listing(tmp_path):
    from costing_agent.sharepoint import pull
    ch = lambda p: GRAPH + f"/drives/D/root:/{p}:/children"
    s = FakeSession({
        ch("Lib"): FakeResp({"value": [{"name": "12686", "folder": {}}]}),
        ch("Lib/12686"): FakeResp({"value": [{"id": "a", "name": "a.xlsx", "size": 3}]}),
        GRAPH + "/drives/D/items/a/content": FakeResp(None, content=b"abc"),
    })
    g = Graph(lambda: "t", s)
    assert pull(g, "D", "Lib", tmp_path)["downloaded"] == 1
    s.calls.clear()
    n = pull(g, "D", "Lib", tmp_path, reuse_list=True)
    assert n["unchanged"] == 1 and not any("children" in c[0] for c in s.calls)
    assert not list(tmp_path.rglob("*.part"))
    s.calls.clear()                      # another job selection: the saved list is not reused
    pull(g, "D", "Lib", tmp_path, reuse_list=True, only={"12686"})
    assert any("children" in c[0] for c in s.calls)


def test_empty_download_is_an_error(tmp_path):
    s = FakeSession({GRAPH + "/drives/D/items/a/content": FakeResp(None, content=b"")})
    import pytest
    with pytest.raises(RuntimeError, match="0 bytes"):
        Graph(lambda: "t", s).download("D", {"id": "a", "name": "x.pdf", "size": 10}, tmp_path / "x.pdf")

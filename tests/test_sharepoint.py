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


def test_module_never_writes_to_graph():
    import inspect
    src = inspect.getsource(sharepoint)
    for verb in (".post(", ".put(", ".patch(", ".delete("):
        assert verb not in src

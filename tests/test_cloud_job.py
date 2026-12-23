import pytest

from costing_agent import cloud_job
from costing_agent.cloud_job import BadMessage, parse_message, run_job, summary_line
from costing_agent.shared_ledger import merge, shared_ledgers


class FakeResp:
    def __init__(self, status=201, text=""):
        self.status_code, self.text = status, text


class FakeSession:
    def __init__(self, statuses=()):
        self.puts, self.statuses = [], list(statuses)

    def put(self, url, data=None, headers=None, timeout=None):
        self.puts.append((url, data))
        return FakeResp(self.statuses.pop(0) if self.statuses else 201)


class FakeGraph:
    def __init__(self, files, statuses=()):
        self.files, self._s = files, FakeSession(statuses)       # files: {rel path: (bytes, item extras)}

    def _headers(self):
        return {"Authorization": "Bearer t"}

    def walk(self, drive_id, path, max_depth=3):
        seen = set()
        for rel, (data, extra) in self.files.items():
            parts = rel.split("/")
            for i in range(3, len(parts)):
                d = "/".join(parts[:i])
                if d not in seen:
                    seen.add(d)
                    yield d, {"name": parts[i - 1], "folder": {}}
            yield rel, {"name": parts[-1], "size": len(data), "id": rel, **extra}

    def download(self, drive_id, item, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.files[item["id"]][0])
        return True


def test_message_must_point_at_an_inquiry_folder():
    assert parse_message('{"path": "/Shared Documents/Inquiries/14085/", "package": "8"}') == \
        {"path": "Inquiries/14085", "inquiry": "14085", "package": 8}
    assert parse_message("Inquiries/14085 MICHA solar")["inquiry"] == "14085"
    for bad in ('{"path": "Inquiries/../HR/12345"}', '{"path": "Finance/14085"}', '{"path": "Inquiries"}',
                '{"path": "Inquiries/14085", "package": 14}', '{"path": "Inquiries/14085/sub"}'):
        with pytest.raises(BadMessage):
            parse_message(bad)


def test_job_reads_folder_runs_draft_and_writes_only_into_ai_draft(tmp_path):
    files = {"Inquiries/14085/RFQ/drawing.pdf": (b"%PDF", {}),
             "Inquiries/14085/RFQ/model.dwg": (b"cad", {}),
             "Inquiries/14085/AI Draft/14085_takeoff.xlsx": (b"old", {"lastModifiedBy": {"application": {"id": "x"}}})}
    g = FakeGraph(files)
    lib = tmp_path / "lib"
    seen = {}

    def fake_draft(argv):
        seen["argv"] = argv
        assert (tmp_path / "job/in/14085/RFQ/drawing.pdf").read_bytes() == b"%PDF"
        assert not (tmp_path / "job/in/14085/RFQ/model.dwg").exists()
        (lib / "outputs/drafts").mkdir(parents=True)
        (lib / "outputs/drafts/14085_draft.xlsx").write_bytes(b"xlsx")
        print("  19 items, 108,857 kg, draft total AED 1,274,194 (11.71 AED/kg), 36 points to check")

    lib.mkdir()
    r = run_job({"path": "Inquiries/14085", "inquiry": "14085", "package": 8, "sets": "4-Module=100"},
                g, "drive", lib, tmp_path / "job", draft=fake_draft)
    assert r["ok"] and r["summary"] == "AI draft for 14085 ready: 108,857 kg, AED 1,274,194, 36 points to check"
    assert seen["argv"][:2] == ["draft-rfq", str(tmp_path / "job/in/14085")]
    assert "--takeoff" not in seen["argv"]                    # the take-off there was written by the tool itself
    assert seen["argv"][-2:] == ["--sets", "4-Module=100"]
    urls = [u for u, _ in g._s.puts]
    assert all("/root:/Inquiries/14085/AI%20Draft/" in u for u in urls)
    assert urls[-1].endswith("README.txt:/content")           # last: flow B posts to Teams when it appears
    readme = g._s.puts[-1][1].decode()
    assert "model.dwg (file type not read)" in readme and "Package: 8" in readme


def test_corrected_takeoff_is_priced_and_errors_land_in_readme(tmp_path):
    files = {"Inquiries/12027/mail.msg": (b"m", {}),
             "Inquiries/12027/AI Draft/12027_takeoff.xlsx": (b"edited", {"lastModifiedBy": {"user": {"id": "u"}}})}
    g = FakeGraph(files)
    seen = {}

    def boom(argv):
        seen["argv"] = argv
        raise SystemExit("inquiry 12027 is package None")
    (tmp_path / "lib").mkdir()
    r = run_job(parse_message('{"path": "Inquiries/12027"}'), g, "d", tmp_path / "lib", tmp_path / "job", draft=boom)
    i = seen["argv"].index("--takeoff")
    assert open(seen["argv"][i + 1], "rb").read() == b"edited"
    assert not r["ok"] and "not made: inquiry 12027 is package None" in r["summary"]
    assert len(g._s.puts) == 1 and g._s.puts[0][0].endswith("README.txt:/content")


def test_file_open_in_excel_gets_another_name():
    g = FakeGraph({}, statuses=[423, 201])
    name = cloud_job.upload(g, "d", "Inquiries/14085/AI Draft/14085_draft.xlsx", b"x", sleep=lambda s: None)
    assert name.startswith("14085_draft_") and name.endswith(".xlsx")


def test_summary_for_takeoff_only():
    assert "take-off sheet" in summary_line("12027", "...\noutputs\\takeoff\\12027_takeoff.xlsx", True)


def test_ledger_merge_keeps_every_booking_once():
    h = "date,file,pages,usd"
    local = "\n".join([h, "2026-12-01,a.pdf,1,0.016", "2026-12-23,page.pdf,1,0.016", "2026-12-23,page.pdf,1,0.016"])
    cloud = "\r\n".join([h, "2026-12-01,a.pdf,1,0.016", "2026-12-23,page.pdf,1,0.016", "2026-12-23,f.pdf,2,0.032"])
    rows = merge(local, cloud).splitlines()
    assert rows[0] == h and len(rows) == 5
    assert rows.count("2026-12-23,page.pdf,1,0.016") == 2 and "2026-12-23,f.pdf,2,0.032" in rows
    assert merge(merge(local, cloud), cloud) == merge(local, cloud)


class FakeBlob:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def upload_blob(self, data, overwrite=False):
        from azure.core.exceptions import ResourceExistsError
        if self.name in self.store and not overwrite:
            raise ResourceExistsError("exists")
        self.store[self.name] = data

    def acquire_lease(self, lease_duration=60):
        from azure.core.exceptions import HttpResponseError
        if self.store.get("_leased"):
            raise HttpResponseError("LeaseAlreadyPresent")
        self.store["_leased"] = True
        store = self.store

        class Lease:
            def renew(self):
                pass

            def release(self):
                store["_leased"] = False
        return Lease()

    def download_blob(self):
        from azure.core.exceptions import ResourceNotFoundError
        if self.name not in self.store:
            raise ResourceNotFoundError("missing")
        data = self.store[self.name]

        class D:
            def readall(self):
                return data
        return D()


class FakeContainer:
    def __init__(self):
        self.store = {}

    def get_blob_client(self, name):
        return FakeBlob(self.store, name)


def test_shared_ledger_round_trip_and_lock(tmp_path, monkeypatch):
    monkeypatch.delenv("COSTING_LEDGER_HELD", raising=False)
    c = FakeContainer()
    c.store["azure_spend.csv"] = b"date,file,pages,usd\n2026-12-20,cloud.pdf,1,0.016\n"
    led = tmp_path / "azure_spend.csv"
    led.write_text("date,file,pages,usd\n2026-12-21,laptop.pdf,1,0.016\n", encoding="utf-8")
    with shared_ledgers(container=c, ledgers=(led,)) as on:
        assert on and "cloud.pdf" in led.read_text() and "laptop.pdf" in led.read_text()
        with pytest.raises(RuntimeError, match="holds the spending ledger"):
            with shared_ledgers(container=c, ledgers=(led,), wait_s=0, sleep=lambda s: None):
                pass
        with open(led, "a", encoding="utf-8") as fh:
            fh.write("2026-12-23,new.pdf,2,0.032\n")
    up = c.store["azure_spend.csv"].decode()
    assert all(x in up for x in ("cloud.pdf", "laptop.pdf", "new.pdf")) and c.store["_leased"] is False


def test_no_account_means_local_only(monkeypatch, tmp_path):
    monkeypatch.delenv("COSTING_LEDGER_ACCOUNT", raising=False)
    monkeypatch.delenv("COSTING_LEDGER_HELD", raising=False)
    monkeypatch.chdir(tmp_path)
    with shared_ledgers() as on:
        assert on is False

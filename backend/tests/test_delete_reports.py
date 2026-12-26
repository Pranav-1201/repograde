"""The operator's command that deletes all the server keeps about a repository."""

import contextlib
import sqlite3
from pathlib import Path

import pytest

import backend.app.services.scan_manager as sm
from backend.app import paths
from backend.app.services import cache_manager, incremental
from scripts import delete_reports

REPO = "https://github.com/acme/app"
OTHER = "https://github.com/acme/app-two"


@pytest.fixture(autouse=True)
def server(monkeypatch, tmp_path):
    monkeypatch.setattr(sm, "_DB_PATH", str(tmp_path / "scan_states.db"))
    monkeypatch.setattr(sm, "_conn", None)
    monkeypatch.setattr(paths, "clone_dir", lambda: tmp_path / "clones")
    monkeypatch.setattr(cache_manager, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(incremental, "CACHE_DIR", str(tmp_path / "cache" / "incremental"))
    yield
    if sm._conn is not None:
        sm._conn.close()


def _scan(repo, owner="anon:visitor"):
    scan_id = sm.create_scan(repo)
    with sm._lock:
        sm._give(sm._get_connection(), scan_id, owner)
        sm._get_connection().commit()
    sm.complete_scan(scan_id, {"file_reports": [
        {"file_path": "a.py", "issues": [], "original_code": "secret = 1"}]})
    clone = paths.clone_dir() / incremental.repo_key(repo)
    clone.mkdir(parents=True, exist_ok=True)
    (clone / "a.py").write_text("secret = 1", encoding="utf-8")
    incremental.save_prior(repo, "a" * 40, [{"original_code": "secret = 1"}])
    (Path(cache_manager.CACHE_DIR) / f"{scan_id}.json").write_text("{}", encoding="utf-8")
    return scan_id


def _traces(repo):
    key = incremental.repo_key(repo)
    return [bool(sm.scans_of(repo)), (paths.clone_dir() / key).exists(),
            (Path(incremental.CACHE_DIR) / f"{key}.json").exists()]


def _rows(table):
    return sm._get_connection().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_it_only_lists_without_yes(capsys):
    scan_id = _scan(REPO)
    assert delete_reports.main([REPO]) == 0
    assert scan_id in capsys.readouterr().out
    assert _traces(REPO) == [True, True, True]


def test_the_link_of_one_report_deletes_all_of_the_repository_and_no_other():
    first = _scan(REPO, "anon:one")
    _scan("https://github.com/Acme/App", "user:7")
    _scan(OTHER)
    assert delete_reports.main([f"https://example.org/r/{first}", "--yes"]) == 0
    assert _traces(REPO) == _traces("https://github.com/Acme/App") == [False] * 3
    assert _traces(OTHER) == [True, True, True]
    assert _rows("scan_files") == _rows("scan_owners") == _rows("scan_states") == 1
    assert list(Path(cache_manager.CACHE_DIR).glob("*.json")) == []


def _stored(name="scan_states.db*"):
    files = Path(sm._DB_PATH).parent.glob(name)
    return b"".join(file.read_bytes() for file in files).replace(OTHER.encode(), b"")


def test_no_text_of_it_stays_in_the_files_of_the_database():
    _scan(REPO)
    _scan(OTHER)
    assert REPO.encode() in _stored()
    # The API has the database open all the time.
    api = sqlite3.connect(sm._DB_PATH)
    try:
        assert api.execute("SELECT COUNT(*) FROM scan_states").fetchone() == (2,)
        assert delete_reports.main([REPO, "--yes"]) == 0
        assert REPO.encode() not in _stored()
    finally:
        api.close()


def test_no_text_of_a_scan_that_a_visitor_deletes_gets_into_a_backup(tmp_path):
    scan_id = _scan(REPO, "user:7")
    _scan(OTHER)
    assert sm.delete_scan(scan_id, "user:7")
    with contextlib.closing(sqlite3.connect(tmp_path / "backup.db")) as backup:
        sm._get_connection().backup(backup)
    assert REPO.encode() not in _stored("backup.db")


def test_a_database_in_use_asks_to_run_it_again(monkeypatch, capsys):
    _scan(REPO)

    def in_use(_repository):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(sm, "erase_repository", in_use)
    assert delete_reports.main([REPO, "--yes"]) == 1
    assert "Run the command again" in capsys.readouterr().out


def test_a_download_goes_when_its_reports_are_gone_already():
    _scan(REPO)
    sm.erase_repository(REPO)
    assert delete_reports.main([REPO + ".git", "--yes"]) == 0
    assert _traces(REPO) == [False] * 3


def test_a_download_is_found_under_another_spelling():
    typed = "https://github.com/Acme/App"
    _scan(typed)
    config = paths.clone_dir() / incremental.repo_key(typed) / ".git" / "config"
    config.parent.mkdir()
    config.write_text(f'[remote "origin"]\n\turl = {typed}\n', encoding="utf-8")
    sm.erase_repository(REPO)
    assert delete_reports.main([REPO, "--yes"]) == 0
    assert _traces(typed) == [False] * 3


def test_nothing_goes_while_a_scan_of_the_repository_is_not_finished(capsys):
    _scan(REPO)
    sm.create_scan(REPO)
    assert delete_reports.main([REPO, "--yes"]) == 1
    assert "Nothing is deleted" in capsys.readouterr().out
    assert _traces(REPO) == [True, True, True]


@pytest.mark.parametrize("address", [
    "https://github.com/acme/{}", "https://github.com/r/{}", "https://github.com/{}/app"])
def test_an_address_with_the_number_of_a_report_in_it_is_an_address(address):
    scan_id = _scan(REPO)
    target = address.format(scan_id)
    assert delete_reports.find_repository(target) == target
    for link in (scan_id, f"/r/{scan_id}", f"https://example.org/r/{scan_id}"):
        assert delete_reports.find_repository(link) == REPO


def test_an_unknown_report_asks_for_the_address(capsys):
    assert delete_reports.main(["/r/00000000-0000-0000-0000-000000000000", "--yes"]) == 1
    assert "Use the address" in capsys.readouterr().out

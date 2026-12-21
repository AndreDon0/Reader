"""Offline probes of the chapter download registry and the staged page pipeline."""

from types import SimpleNamespace
from zipfile import ZipFile

from sites import downloads
from utils import cbz


def test_registry_tracks_progress_and_deduplicates():
    chapter_id = 999_001
    try:
        assert downloads.start_download(chapter_id) is True
        assert downloads.start_download(chapter_id) is False, "a running download must not be claimed twice"
        downloads.report_progress(chapter_id, 3, 10)
        status = downloads.download_status(chapter_id)
        assert status is not None
        assert status["state"] == "downloading"
        assert (status["pages_done"], status["pages_total"]) == (3, 10)
        downloads.finish_download(chapter_id)
        status = downloads.download_status(chapter_id)
        assert status is not None
        assert status["state"] == "ready"
        assert downloads.start_download(chapter_id) is True, "finished jobs can be claimed again"
        downloads.finish_download(chapter_id, failed=True)
        finished = downloads.download_status(chapter_id)
        assert finished is not None
        assert finished["state"] == "failed"
    finally:
        downloads._DOWNLOADS.pop(chapter_id, None)


class FakeResponse:
    def __init__(self, data: bytes, status_code: int = 200):
        self.content = data
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def test_download_pages_stages_then_packs(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        cbz, "request",
        lambda url, timeout=20, direct=True: FakeResponse(b"\xff\xd8\xff\xe0payload\xff\xd9"),
    )
    target = tmp_path / "42.cbz"
    cbz.download_pages(
        ["https://example.com/1.jpg", "https://example.com/2.jpg"], target, "TEST",
        lambda done, total: seen.append((done, total)),
    )
    assert seen == [(1, 2), (2, 2)]
    with ZipFile(target) as archive:
        assert sorted(archive.namelist()) == ["00001.jpg", "00002.jpg"]
    assert not (tmp_path / "42.partial").exists(), "staging must be cleaned up"


def test_download_pages_cleans_staging_on_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(cbz, "request", lambda url, timeout=20, direct=True: FakeResponse(b"", 404))
    try:
        cbz.download_pages(["https://example.com/1.jpg"], tmp_path / "42.cbz", "TEST")
    except ValueError as exc:
        assert "TEST page 1" in str(exc)
    else:
        raise AssertionError("a failed page must raise")
    assert not (tmp_path / "42.partial").exists(), "staging must be cleaned up"


def test_staged_page_skips_incomplete_files(tmp_path, monkeypatch):
    chapter = SimpleNamespace(id_book=7, id_chapter=42)
    monkeypatch.setattr(downloads, "FILES_PATH", tmp_path)
    staging = tmp_path / "3" / "7" / "42.partial"
    staging.mkdir(parents=True)
    (staging / "00001.jpg").write_bytes(b"x")
    (staging / "00002.jpg.part").write_bytes(b"x")
    landed = downloads.staged_page(chapter, 3, 1)
    assert landed is not None
    assert landed.name == "00001.jpg"
    assert downloads.staged_page(chapter, 3, 2) is None


def test_book_inventory_matches_cached_files(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    monkeypatch.setattr(downloads, "FILES_PATH", root)
    directory = root / "3/7"
    directory.mkdir(parents=True)
    for filename in ("1.txt", "2.cbz", "3", "extra.txt", "7.txt.part"):
        (directory / filename).write_bytes(b"saved")
    (directory / "5.txt").touch()
    (tmp_path / "outside.txt").write_bytes(b"outside")
    (directory / "6.txt").symlink_to(tmp_path / "outside.txt")
    names = ["1.txt", "2.cbz", None, "extra.txt", "5.txt", "6.txt", "7.txt", "8.txt"]
    chapters = [SimpleNamespace(id_book=7, id_chapter=i, file_path=f"3/7/{name}" if name else None)
                for i, name in enumerate(names, 1)]
    ready = downloads.cached_chapter_ids(chapters, 3, 7)
    assert ready == {row.id_chapter for row in chapters if downloads.cached_file(row, 3)} == {1, 2, 3, 4}

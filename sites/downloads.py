import logging
import threading
import time
from collections.abc import Callable
from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, flock
from functools import partial
from os import scandir
from pathlib import Path
from stat import S_ISREG
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from config import FILES_PATH
from database import SessionLocal
from models import Book, Chapter
from sites.baozi import Doubaomanhua, Nicemh
from sites.guazimanhua import Guazimanhua
from sites.kaixinman import Kaixinman
from sites.kkwebtoon import Kkwebtoon
from sites.novgo import Novgo
from sites.pigmh import Pigmh
from sites.uukan import Uukan
from utils.cbz import IMAGE_TYPES

logger = logging.getLogger(__name__)
LEGACY_CACHE = Path(__file__).resolve().parents[1] / "data"
CHAPTER_LOCK = 0x524452

# In-memory progress of downloads started by the web app (single process:
# `fastapi run` serves one worker). Finished jobs stay briefly so the reader
# can see how long a chapter took to load.
_DOWNLOADS: dict[int, dict] = {}
_DOWNLOADS_LOCK = threading.Lock()
_DOWNLOAD_MEMORY_SECONDS = 600


def start_download(chapter_id: int) -> bool:
    """Claim a chapter for a background download; False while one is running."""
    with _DOWNLOADS_LOCK:
        job = _DOWNLOADS.get(chapter_id)
        if job is not None and job["state"] == "downloading":
            return False
        now = time.monotonic()
        _DOWNLOADS[chapter_id] = {
            "state": "downloading", "started": now, "finished": None,
            "pages_done": 0, "pages_total": None,
        }
        stale = [
            known for known, entry in _DOWNLOADS.items()
            if entry["state"] != "downloading"
            and now - entry["finished"] > _DOWNLOAD_MEMORY_SECONDS
        ]
        for known in stale:
            del _DOWNLOADS[known]
        return True


def report_progress(chapter_id: int, pages_done: int, pages_total: int) -> None:
    with _DOWNLOADS_LOCK:
        job = _DOWNLOADS.get(chapter_id)
        if job is not None and job["state"] == "downloading":
            job["pages_done"] = pages_done
            job["pages_total"] = pages_total


def finish_download(chapter_id: int, failed: bool = False) -> None:
    with _DOWNLOADS_LOCK:
        job = _DOWNLOADS.get(chapter_id)
        if job is not None:
            job["state"] = "failed" if failed else "ready"
            job["finished"] = time.monotonic()


def _snapshot(job: dict) -> dict:
    end = job["finished"] or time.monotonic()
    return {
        "state": job["state"],
        "elapsed": round(end - job["started"], 1),
        "pages_done": job["pages_done"],
        "pages_total": job["pages_total"],
    }


def download_status(chapter_id: int) -> dict | None:
    """Progress snapshot for polling readers, or None when nothing is known."""
    with _DOWNLOADS_LOCK:
        job = _DOWNLOADS.get(chapter_id)
        return _snapshot(job) if job is not None else None


def download_statuses(chapter_ids) -> dict[int, dict]:
    with _DOWNLOADS_LOCK:
        cutoff = time.monotonic() - _DOWNLOAD_MEMORY_SECONDS
        return {chapter_id: _snapshot(job) for chapter_id in chapter_ids
                if (job := _DOWNLOADS.get(chapter_id)) and job["state"] != "ready"
                and (job["finished"] is None or job["finished"] > cutoff)}


def staging_dir(chapter, site_id) -> Path:
    """Directory comic pages land in while the chapter archive is downloading.

    Must stay in sync with the downloaders, which derive the same name from
    the final chapter path (`path.with_suffix(".partial")`).
    """
    return (FILES_PATH / chapter_location(chapter, site_id)).with_suffix(".partial")


def staged_page(chapter, site_id, page: int) -> Path | None:
    """A page file that already landed while the chapter archive is downloading."""
    for member in sorted(staging_dir(chapter, site_id).glob(f"{page:05d}.*")):
        if member.suffix.lower() in IMAGE_TYPES:
            return member
    return None

DOWNLOADERS = {
    "novgo.net": Novgo,
    "www.novgo.net": Novgo,
    "www.pigmh.com": Pigmh,
    "m.pigmh.com": Pigmh,
    "www.uukan.org": Uukan,
    "uukan.org": Uukan,
    "www.kaixinman.com": Kaixinman,
    "kaixinman.com": Kaixinman,
    "www.guazimanhua.com": Guazimanhua,
    "guazimanhua.com": Guazimanhua,
    "kkwebtoon.com": Kkwebtoon,
    "www.kkwebtoon.com": Kkwebtoon,
    "www.nicemh.com": Nicemh,
    "nicemh.com": Nicemh,
    "doubaomanhua.com": Doubaomanhua,
    "www.doubaomanhua.com": Doubaomanhua,
}


def can_download(site):
    return urlsplit(site.url).hostname in DOWNLOADERS


def chapter_location(chapter, site_id):
    return Path(str(site_id), str(chapter.id_book), str(chapter.id_chapter))


def cached_file(chapter, site_id):
    root = FILES_PATH.resolve()
    legacy = LEGACY_CACHE.resolve()
    candidates = [root / chapter_location(chapter, site_id)]
    if chapter.file_path:
        saved = Path(chapter.file_path)
        candidates.insert(0, root / saved)
        if saved.parts and saved.parts[0] == "data":
            candidates.insert(1, legacy.joinpath(*saved.parts[1:]))
    for candidate in candidates:
        path = candidate.resolve()
        if (path.is_relative_to(root) or path.is_relative_to(legacy)) and path.suffix.lower() in ("", ".txt", ".cbz"):
            try:
                info = path.stat()
            except FileNotFoundError:
                continue
            if S_ISREG(info.st_mode) and info.st_size:
                return path
    return None


def cached_chapter_ids(chapters, site_id, book_id):
    """Scan the current server's book directory once, including extensionless files."""
    root = FILES_PATH.resolve()
    prefix = f"{site_id}/{book_id}/"
    directory = (root / prefix).resolve()
    files, links = set(), set()
    if directory.is_relative_to(root):
        try:
            with scandir(directory) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        links.add(prefix + entry.name)
                    elif entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_size:
                        files.add(prefix + entry.name)
        except FileNotFoundError:
            pass

    ready = set()
    for chapter in chapters:
        base = prefix + str(chapter.id_chapter)
        saved = chapter.file_path
        # Legacy/custom paths still need the single-file containment checks.
        if base in links or saved in links or (saved and saved not in (base, base + ".txt", base + ".cbz")):
            found = cached_file(chapter, site_id) is not None
        else:
            found = base in files or saved in files
        if found:
            ready.add(chapter.id_chapter)
    return ready


def cache_chapter(session, chapter, site, on_progress: Callable[[int, int], None] | None = None):
    if path := cached_file(chapter, site.id_site):
        return path
    downloader = DOWNLOADERS.get(urlsplit(site.url).hostname)
    if downloader is None:
        return None
    session.execute(select(func.pg_advisory_xact_lock(CHAPTER_LOCK, chapter.id_chapter)))
    session.refresh(chapter, ["file_path", "name"])
    if path := cached_file(chapter, site.id_site):
        return path
    relative = chapter_location(chapter, site.id_site).with_suffix(downloader.chapter_suffix)
    root = FILES_PATH.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Chapter cache path is outside the storage directory")
    if name := downloader.download_chapter(chapter.url, path, on_progress):
        chapter.name = name
    chapter.file_path = str(relative)
    return path


def download_chapter_job(chapter_id: int) -> None:
    """Cache one chapter outside the request cycle, keeping the registry current."""
    try:
        with SessionLocal.begin() as session:
            chapter = session.get(Chapter, chapter_id)
            if chapter is None:
                finish_download(chapter_id, failed=True)
                return
            path = cache_chapter(
                session, chapter, chapter.book.site,
                on_progress=partial(report_progress, chapter_id),
            )
        finish_download(chapter_id, failed=path is None)
    except Exception:
        logger.exception("Could not cache chapter %s", chapter_id)
        finish_download(chapter_id, failed=True)


def cache_book(book_id):
    try:
        with SessionLocal() as session:
            book = session.get(Book, book_id, options=[joinedload(Book.site)])
            if not book or not book.download_new or not can_download(book.site):
                return
            site = book.site
            chapters = session.execute(
                select(Chapter.id_book, Chapter.id_chapter, Chapter.file_path)
                .where(Chapter.id_book == book_id).order_by(Chapter.number)
            ).all()
        ready = cached_chapter_ids(chapters, site.id_site, book_id)
        missing = [chapter.id_chapter for chapter in chapters if chapter.id_chapter not in ready]
        if not missing:
            return
        lock_path = FILES_PATH / str(site.id_site) / str(book_id) / ".backfill.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a") as lock:
            try:
                flock(lock, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                return
            for chapter_id in missing:
                claimed = False
                try:
                    with SessionLocal.begin() as session:
                        enabled = session.scalar(select(Book.download_new).where(Book.id_book == book_id))
                        if not enabled:
                            break
                        chapter = session.get(Chapter, chapter_id)
                        if not chapter or not start_download(chapter_id):
                            continue
                        claimed = True
                        cache_chapter(session, chapter, site, partial(report_progress, chapter_id))
                    finish_download(chapter_id)
                except Exception:
                    if claimed:
                        finish_download(chapter_id, failed=True)
                    logger.exception("Could not cache chapter %s", chapter_id)
    except Exception:
        logger.exception("Could not backfill book %s", book_id)


def backfill_active(site_id, book_id):
    """The updater and the web process share this lock, even across restarts."""
    try:
        with (FILES_PATH / str(site_id) / str(book_id) / ".backfill.lock").open("r") as lock:
            flock(lock, LOCK_SH | LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        pass
    return False


def cache_enabled_books():
    with SessionLocal() as session:
        book_ids = session.scalars(select(Book.id_book).where(Book.download_new).order_by(Book.id_book)).all()
    for book_id in book_ids:
        cache_book(book_id)

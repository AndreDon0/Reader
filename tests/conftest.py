"""Shared helpers for the source-site tests.

The suite probes the live source sites and the real database — the same code
paths the deployed services use. Destructive tests only touch books that no
user follows, nobody has read, and auto-download is off (see quiet_book).
"""

import sys
from pathlib import Path
from time import sleep
from urllib.parse import urlsplit

# Flat layout: the project modules live at the repo root, not in a package.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest
from sqlalchemy import func, select

from config import FILES_PATH
from database import SessionLocal
from models import Book, Chapter, Followed, ReadChapter
from sites.downloads import cached_file


def site_for(site_class):
    """Build a site instance against the real database."""
    return site_class(SessionLocal)


def site_host(site) -> str:
    return urlsplit(site.url).hostname


def assert_site_url(site, url: str) -> None:
    """Every link a source returns must stay on that source."""
    parts = urlsplit(url)
    assert parts.scheme == "https", f"{url}: expected https"
    assert parts.hostname == site_host(site), f"{url}: foreign host"
    assert parts.path.strip("/"), f"{url}: no path"


def smallest_book(site) -> dict | None:
    """The site's smallest book with chapters, as plain values."""
    with SessionLocal() as session:
        book = session.scalar(
            select(Book)
            .where(Book.id_site == site.id_site, Book.chapters_count > 0)
            .order_by(Book.chapters_count.asc(), Book.id_book)
            .limit(1)
        )
        if book is None:
            return None
        return {"id": book.id_book, "url": book.url, "title": book.title}


def quiet_book(site) -> dict | None:
    """A book no user follows or has read, with auto-download off.

    Destructive tests delete and re-create these, so they must stay clear of
    anyone's library. Ordered by fewest chapters to keep re-fetches small.
    """
    with SessionLocal() as session:
        candidates = session.scalars(
            select(Book.id_book)
            .outerjoin(Followed, Followed.id_book == Book.id_book)
            .where(
                Book.id_site == site.id_site,
                Book.download_new.is_(False),
                Book.chapters_count > 0,
                Followed.id_user.is_(None),
            )
            .order_by(Book.chapters_count.asc(), Book.id_book)
        ).all()
        for book_id in candidates:
            read = session.scalar(
                select(func.count())
                .select_from(ReadChapter)
                .join(Chapter, Chapter.id_chapter == ReadChapter.id_chapter)
                .where(Chapter.id_book == book_id)
            )
            if read:
                continue
            book = session.get(Book, book_id)
            return {"id": book.id_book, "url": book.url, "title": book.title}
    return None


def chapter_urls(site, book_id: int) -> list[str]:
    with SessionLocal() as session:
        return list(session.scalars(
            select(Chapter.url).where(Chapter.id_book == book_id).order_by(Chapter.number)
        ).all())


def first_chapter(site, book_url: str) -> str | None:
    """URL of a book's lowest-numbered chapter."""
    with SessionLocal() as session:
        return session.scalar(
            select(Chapter.url)
            .join(Book)
            .where(Book.url == book_url, Book.id_site == site.id_site)
            .order_by(Chapter.number.asc())
            .limit(1)
        )


def clear_cached(site, chapter_url: str) -> None:
    """Drop a chapter's cached file so the next run must download it again."""
    with SessionLocal.begin() as session:
        chapter = session.scalar(
            select(Chapter).join(Book).where(
                Chapter.url == chapter_url, Book.id_site == site.id_site
            )
        )
        if chapter is None:
            return
        path = cached_file(chapter, site.id_site)
        if path is not None:
            path.unlink(missing_ok=True)
        chapter.file_path = None


def process_book_complete(site, book_url: str, required_urls: set, attempts: int = 3):
    """Re-process a book until it exists and holds all required chapter URLs.

    Live sites drop requests intermittently; a single pass can recreate a
    book with a partial chapter set or not at all. Returns
    (book_id, title, chapter_urls) — book_id is None if it never appeared.
    """
    book_id, title, urls = None, None, set()
    for attempt in range(1, attempts + 1):
        site.process_book(book_url)
        with SessionLocal() as session:
            book = session.scalar(select(Book).where(Book.url == book_url))
            if book is not None:
                book_id = book.id_book
                title = book.title
                urls = set(session.scalars(
                    select(Chapter.url).where(Chapter.id_book == book_id)
                ).all())
        if book_id is not None and required_urls <= urls:
            break
        if attempt < attempts:
            sleep(5)
    return book_id, title, urls


def retry_flaky(fn, attempts: int = 3, delay: float = 5):
    """Live sites drop requests intermittently; give a flaky step a second chance."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except ValueError:
            if attempt == attempts:
                raise
            sleep(delay)


def assert_chapter_file(site, path) -> None:
    """The cached file must exist, be non-empty, and hold real content."""
    assert path.is_file(), f"{path} was not written"
    assert path.stat().st_size > 0, f"{path} is empty"
    if site.chapter_suffix == ".cbz":
        from zipfile import ZipFile

        with ZipFile(path) as archive:
            assert archive.testzip() is None, f"{path} is not a valid zip"
            assert archive.namelist(), f"{path} has no pages"
    else:
        assert path.read_text(encoding="utf-8").strip(), f"{path} has no text"


# Load-time results, printed as a table after the run (tests/test_load_times.py).
TIMINGS: list[dict] = []


def record_timing(site_name: str, part: str, seconds: float, status) -> None:
    TIMINGS.append({"site": site_name, "part": part, "seconds": seconds, "status": status})


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:
    if not TIMINGS:
        return
    terminalreporter.write_sep("=", "Load times (seconds)")
    terminalreporter.write_line(f"{'SITE':<7}  {'PART':<8}  {'SECONDS':>7}  STATUS")
    for row in TIMINGS:
        status = row["status"] if row["status"] is not None else "unreachable"
        terminalreporter.write_line(f"{row['site']:<7}  {row['part']:<8}  {row['seconds']:>7.2f}  {status}")

"""Shared helpers for the source-site tests.

The suite probes the live source sites and the real database — the same code
paths the deployed services use. Destructive tests only touch books that no
user follows, nobody has read, and auto-download is off (see quiet_book).
"""

import sys
from pathlib import Path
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

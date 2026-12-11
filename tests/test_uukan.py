"""Live tests for the UUKAN source (https://www.uukan.org).

UUKAN is reachable directly, so its tests fetch pages the same way the
deployed updater does. UUKAN has no catalog() of its own — the tests pin the
BaseSite fallback until one is implemented.
"""

import logging
import shutil

import pytest
from sqlalchemy import select

from conftest import (
    assert_chapter_file,
    assert_site_url,
    chapter_urls,
    clear_cached,
    first_chapter,
    quiet_book,
    site_for,
    smallest_book,
)
from config import FILES_PATH
from database import SessionLocal
from models import Book, Chapter, SiteCheck
from sites.base_site import BaseSite
from sites.downloads import cached_file
from sites.uukan import Uukan

SITE = Uukan


def test_site_contract():
    assert len(SITE.name) <= 20
    assert SITE.url.startswith("https://")
    assert SITE.chapter_suffix in ("", ".cbz")
    for method in ("is_up", "new", "search", "process_book", "process_chapter"):
        assert callable(getattr(SITE, method)), f"{SITE.name}.{method} missing"
    assert callable(SITE.download_chapter)


def test_is_up():
    site = site_for(SITE)
    assert site.is_up() is True, f"{SITE.name} homepage not reachable"
    with SessionLocal() as session:
        check = session.scalar(
            select(SiteCheck).where(SiteCheck.id_site == site.id_site).limit(1)
        )
    assert check is not None, "is_up did not record a SiteCheck row"


def test_new():
    site = site_for(SITE)
    urls = site.new()
    assert isinstance(urls, list)
    assert urls, "new() returned no book URLs"
    assert len(urls) == len(set(urls)), "new() returned duplicates"
    for url in urls:
        assert_site_url(site, url)


def test_search():
    site = site_for(SITE)
    book = smallest_book(site)
    assert book is not None, "no book in the database to search for"
    urls = site.search(book["title"])
    for url in urls:
        assert_site_url(site, url)
    assert urls, f"search for {book['title']!r} found nothing"


def test_process_book_is_idempotent():
    site = site_for(SITE)
    book = smallest_book(site)
    assert book is not None

    site.process_book(book["url"])
    with SessionLocal() as session:
        row = session.scalar(select(Book).where(Book.url == book["url"]))
        assert row is not None
        assert row.id_site == site.id_site
        assert row.title, "process_book saved an empty title"
        book_id = row.id_book
        first_run = dict(session.execute(
            select(Chapter.url, Chapter.number).where(Chapter.id_book == book_id)
        ).all())
        assert first_run, "process_book saved no chapters"

    site.process_book(book["url"])
    with SessionLocal() as session:
        row = session.get(Book, book_id)
        assert row.chapters_count == len(row.chapters), "chapters_count is out of sync"
        second_run = dict(session.execute(
            select(Chapter.url, Chapter.number).where(Chapter.id_book == book_id)
        ).all())
    assert second_run == first_run, "second run renumbered or duplicated chapters"


def test_process_chapter_caches_and_serves_from_cache():
    site = site_for(SITE)
    book = smallest_book(site)
    chapter_url = first_chapter(site, book["url"])
    assert chapter_url

    clear_cached(site, chapter_url)
    site.process_chapter(chapter_url)

    with SessionLocal() as session:
        chapter = session.scalar(
            select(Chapter).join(Book).where(
                Chapter.url == chapter_url, Book.id_site == site.id_site
            )
        )
        assert chapter is not None
        assert chapter.file_path, "file_path was not committed"
        path = cached_file(chapter, site.id_site)
    assert path is not None
    expected = FILES_PATH / str(site.id_site) / str(chapter.id_book) / f"{chapter.id_chapter}{SITE.chapter_suffix}"
    assert path == expected.resolve()
    assert_chapter_file(site, path)

    before = path.stat().st_mtime_ns
    site.process_chapter(chapter_url)
    assert path.stat().st_mtime_ns == before, "second run re-downloaded the chapter"


def test_download_chapter(tmp_path):
    site = site_for(SITE)
    book = smallest_book(site)
    chapter_url = first_chapter(site, book["url"])
    target = tmp_path / "chapter"
    name = SITE.download_chapter(chapter_url, target)
    assert isinstance(name, str)
    assert_chapter_file(site, target)


def test_delete_book_and_redownload():
    site = site_for(SITE)
    book = quiet_book(site)
    if book is None:
        pytest.skip("no quiet book available for this site")

    old_urls = set(chapter_urls(site, book["id"]))
    assert old_urls, "quiet book has no chapters"

    # Drop the book's cache directory, then its rows (chapters cascade).
    shutil.rmtree(FILES_PATH / str(site.id_site) / str(book["id"]), ignore_errors=True)
    with SessionLocal.begin() as session:
        session.delete(session.get(Book, book["id"]))
    with SessionLocal() as session:
        assert session.get(Book, book["id"]) is None

    # The source must rebuild the book from the site alone.
    site.process_book(book["url"])
    with SessionLocal() as session:
        rebuilt = session.scalar(select(Book).where(Book.url == book["url"]))
        assert rebuilt is not None, "process_book did not recreate the book"
        assert rebuilt.id_book != book["id"]
        assert rebuilt.title
        new_urls = set(session.scalars(
            select(Chapter.url).where(Chapter.id_book == rebuilt.id_book)
        ).all())
        assert old_urls <= new_urls, "recreation lost chapters"
        chapter = session.scalar(
            select(Chapter).where(Chapter.id_book == rebuilt.id_book)
            .order_by(Chapter.number).limit(1)
        )

    # Re-download one chapter through the real cache pipeline.
    site.process_chapter(chapter.url)
    with SessionLocal() as session:
        cached = session.get(Chapter, chapter.id_chapter)
        path = cached_file(cached, site.id_site)
    assert path is not None, "chapter was not cached after re-download"
    assert_chapter_file(site, path)


def test_catalog_is_not_implemented(caplog):
    site = site_for(SITE)
    assert Uukan.catalog is BaseSite.catalog, "UUKAN grew a catalog(); update this test"
    with caplog.at_level(logging.WARNING, logger="sites.base_site"):
        assert site.catalog() == []
    assert "not implemented" in caplog.text


def test_process_catalog_is_not_implemented(caplog):
    site = site_for(SITE)
    with caplog.at_level(logging.WARNING, logger="sites.base_site"):
        assert site.process_catalog() is None
    assert "not implemented" in caplog.text

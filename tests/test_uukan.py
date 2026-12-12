"""Live tests for the UUKAN source (https://www.uukan.org).

UUKAN is reachable directly, so its tests fetch pages the same way the
deployed updater does. catalog() walks the site's categories and the
completed-books list; the tests parse it from offline fixtures.
"""

import shutil

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import func, select

from conftest import (
    assert_chapter_file,
    assert_site_url,
    chapter_urls,
    clear_cached,
    first_chapter,
    process_book_complete,
    quiet_book,
    retry_flaky,
    site_for,
    smallest_book,
)
from config import FILES_PATH
from database import SessionLocal
from models import Book, Chapter, SiteCheck
from sites.downloads import cached_file
from sites.uukan import Uukan
from utils.custom_request import request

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
    with SessionLocal() as session:
        before = session.scalar(
            select(func.max(SiteCheck.checked_at)).where(SiteCheck.id_site == site.id_site)
        )
    assert site.is_up() is True, f"{SITE.name} homepage not reachable"
    with SessionLocal() as session:
        latest = session.scalar(
            select(SiteCheck)
            .where(SiteCheck.id_site == site.id_site)
            .order_by(SiteCheck.checked_at.desc())
            .limit(1)
        )
    assert latest is not None
    assert latest.is_up is True
    assert before is None or latest.checked_at > before, "is_up did not record a new check"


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

    # UUKAN syncs chapters through a catalogue page; when the site currently
    # drops that page, recreation could only ever be partial — skip instead.
    book_id = book["url"].rsplit("/", 1)[-1]
    if book_id.endswith(".html"):
        book_id = book_id[:-5]
    toc_url = f"{site.url}chapter/{book_id}.html"
    response = request(toc_url, timeout=20, direct=True)
    reachable = response is not None and response.status_code == 200
    if response is not None:
        response.close()
    if not reachable:
        pytest.skip(f"{toc_url} is not reachable from this host right now; site window, not a code failure")

    old_urls = set(chapter_urls(site, book["id"]))
    assert old_urls, "quiet book has no chapters"

    # Drop the book's cache directory, then its rows (chapters cascade).
    shutil.rmtree(FILES_PATH / str(site.id_site) / str(book["id"]), ignore_errors=True)
    with SessionLocal.begin() as session:
        session.delete(session.get(Book, book["id"]))
    with SessionLocal() as session:
        assert session.get(Book, book["id"]) is None

    # The source must rebuild the book from the site alone.
    book_id, title, new_urls = process_book_complete(site, book["url"], old_urls)
    assert book_id is not None, "process_book did not recreate the book"
    assert book_id != book["id"]
    assert title
    assert old_urls <= new_urls, "recreation lost chapters"
    with SessionLocal() as session:
        chapter = session.scalar(
            select(Chapter).where(Chapter.id_book == book_id)
            .order_by(Chapter.number).limit(1)
        )

    # Re-download one chapter through the real cache pipeline.
    retry_flaky(lambda: site.process_chapter(chapter.url))
    with SessionLocal() as session:
        cached = session.get(Chapter, chapter.id_chapter)
        path = cached_file(cached, site.id_site)
    assert path is not None, "chapter was not cached after re-download"
    assert_chapter_file(site, path)


def test_catalog_collects_every_listed_book(monkeypatch):
    """catalog() walks homepage, categories, and the completed-books list — offline fixtures."""
    site = site_for(SITE)
    pages = {
        site.url: (
            '<html><body>'
            '<a href="/book/home1.html">h</a>'
            '<a href="/library/catA.html">A</a><a href="/library/catB.html">B</a>'
            '</body></html>'
        ),
        f"{site.url}library.html": (
            '<html><body><a href="/library/catA.html">A</a><a href="/library/catC.html">C</a></body></html>'
        ),
        # Category A spans two pages; the bar advertises the last one.
        f"{site.url}library/catA.html": (
            '<html><body><a href="/book/a1.html">1</a><a href="/book/a2.html">2</a>'
            '<a href="/library/catA/2.html">next</a></body></html>'
        ),
        f"{site.url}library/catA/2.html": '<html><body><a href="/book/a3.html">3</a></body></html>',
        # Category B is a single page with no pagination bar.
        f"{site.url}library/catB.html": '<html><body><a href="/book/b1.html">b</a></body></html>',
        # Category C appears only in the library.html navigation.
        f"{site.url}library/catC.html": '<html><body><a href="/book/c1.html">c</a></body></html>',
        # Completed books: the bar advertises page 2.
        f"{site.url}full.html": (
            '<html><body><a href="/book/f1.html">f</a><a href="/full/2.html">next</a></body></html>'
        ),
        f"{site.url}full/2.html": '<html><body><a href="/book/f2.html">f</a></body></html>',
    }

    def fake_page(url, attempts=3):
        return BeautifulSoup(pages.get(url, "<html><body></body></html>"), "lxml")

    monkeypatch.setattr(site, "_page", fake_page)
    links = site.catalog()

    def book(name: str) -> str:
        return f"{site.url}book/{name}.html"

    expected = {book(n) for n in ("home1", "a1", "a2", "a3", "b1", "c1", "f1", "f2")}
    assert set(links) == expected, f"catalog missed or invented books: {set(links) ^ expected}"
    assert len(links) == len(set(links)), "catalog() returned duplicates"
    for url in links:
        assert_site_url(site, url)


def test_catalog_raises_when_the_site_lists_nothing(monkeypatch):
    """A fully blocked crawl must fail loudly instead of caching an empty list."""
    site = site_for(SITE)
    monkeypatch.setattr(site, "_page", lambda url, attempts=3: BeautifulSoup("", "lxml"))
    with pytest.raises(RuntimeError, match="no categories"):
        site.catalog()


def test_catalog_raises_when_a_listing_page_fails(monkeypatch):
    """A blocked listing page must fail the crawl instead of caching a partial list."""
    site = site_for(SITE)
    pages = {
        site.url: (
            '<html><body><a href="/book/home1.html">h</a>'
            '<a href="/library/catA.html">A</a></body></html>'
        ),
        f"{site.url}library.html": '<html><body><a href="/library/catA.html">A</a></body></html>',
        f"{site.url}library/catA.html": (
            '<html><body><a href="/book/a1.html">1</a>'
            '<a href="/library/catA/2.html">next</a></body></html>'
        ),
        # Page 2 of category A is missing from the map: the site blocks it.
        f"{site.url}full.html": '<html><body><a href="/book/f1.html">f</a></body></html>',
    }

    def fake_page(url, attempts=3):
        return BeautifulSoup(pages.get(url, "<html><body></body></html>"), "lxml")

    monkeypatch.setattr(site, "_page", fake_page)
    with pytest.raises(RuntimeError, match="incomplete"):
        site.catalog()


def test_process_catalog_refuses_to_cache_an_empty_list(tmp_path, monkeypatch):
    site = site_for(SITE)
    monkeypatch.setattr(site, "catalog", lambda: [])
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError, match="empty"):
        site.process_catalog()
    assert not (tmp_path / "tmp" / "uukan_catalog.json").exists()

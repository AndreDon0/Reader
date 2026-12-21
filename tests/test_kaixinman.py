"""Live tests for the KAIXINMAN source (https://www.kaixinman.com).

KAIXINMAN runs the same 包子漫画-family CMS as PIGMH, but its WAF answers 403
for the homepage, /update, /category and /search from this host, and plain
requests are blocked by Cloudflare's TLS fingerprint check — the source fetches
pages through curl_cffi browser impersonation. Tests probe pages the same way
and skip when the site blocks them, instead of failing on a site-side block.
"""

import shutil
from urllib.parse import quote, urljoin

import pytest
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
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
from sites.kaixinman import Kaixinman

SITE = Kaixinman


def skip_if_blocked(url: str) -> None:
    """Skip when KAIXINMAN's WAF rejects the page from this host."""
    try:
        response = cffi_requests.get(url, impersonate=SITE.IMPERSONATE, timeout=15)
    except Exception:
        pytest.skip(f"{url} is unreachable from this host")
    status = response.status_code
    response.close()
    if status != 200:
        pytest.skip(f"{url} returned HTTP {status}; site-side block, not a code failure")


def test_site_contract():
    assert len(SITE.name) <= 20
    assert SITE.url.startswith("https://")
    assert SITE.chapter_suffix in ("", ".cbz")
    for method in ("is_up", "new", "search", "catalog", "process_book", "process_chapter"):
        assert callable(getattr(SITE, method)), f"{SITE.name}.{method} missing"
    assert callable(SITE.download_chapter)


@pytest.mark.live
def test_is_up():
    site = site_for(SITE)
    # The health probe uses robots.txt; the homepage is WAF-blocked.
    skip_if_blocked(urljoin(site.url, SITE.health_path))
    with SessionLocal() as session:
        before = session.scalar(
            select(func.max(SiteCheck.checked_at)).where(SiteCheck.id_site == site.id_site)
        )
    assert site.is_up() is True, f"{SITE.name} health probe not reachable"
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


@pytest.mark.live
def test_new():
    site = site_for(SITE)
    skip_if_blocked(urljoin(site.url, "update"))
    urls = site.new()
    assert isinstance(urls, list)
    assert urls, "new() returned no book URLs"
    assert len(urls) == len(set(urls)), "new() returned duplicates"
    for url in urls:
        assert_site_url(site, url)


@pytest.mark.live
def test_search():
    site = site_for(SITE)
    book = smallest_book(site)
    assert book is not None
    skip_if_blocked(f"{site.url}search?q={quote(book['title'])}")
    urls = site.search(book["title"])
    for url in urls:
        assert_site_url(site, url)
    assert urls, f"search for {book['title']!r} found nothing"


@pytest.mark.live
def test_process_book_is_idempotent():
    site = site_for(SITE)
    book = smallest_book(site)
    assert book is not None
    skip_if_blocked(book["url"])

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


@pytest.mark.live
def test_process_chapter_caches_and_serves_from_cache():
    site = site_for(SITE)
    book = smallest_book(site)
    chapter_url = first_chapter(site, book["url"])
    assert chapter_url
    skip_if_blocked(chapter_url)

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


@pytest.mark.live
def test_download_chapter(tmp_path):
    site = site_for(SITE)
    book = smallest_book(site)
    chapter_url = first_chapter(site, book["url"])
    skip_if_blocked(chapter_url)
    target = tmp_path / "chapter"
    name = SITE.download_chapter(chapter_url, target)
    assert isinstance(name, str)
    assert_chapter_file(site, target)


@pytest.mark.live
def test_delete_book_and_redownload():
    site = site_for(SITE)
    book = quiet_book(site)
    if book is None:
        pytest.skip("no quiet book available for this site")
    skip_if_blocked(book["url"])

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
    skip_if_blocked(chapter.url)
    retry_flaky(lambda: site.process_chapter(chapter.url))
    with SessionLocal() as session:
        cached = session.get(Chapter, chapter.id_chapter)
        path = cached_file(cached, site.id_site)
    assert path is not None, "chapter was not cached after re-download"
    assert_chapter_file(site, path)


@pytest.mark.db
def test_catalog_parses_every_page_and_dedupes(monkeypatch):
    site = site_for(SITE)
    pages = {
        urljoin(site.url, "category"): (
            '<html><body><a href="/category/page/2">2</a>'
            '<a href="/comic/aaa">a</a></body></html>'
        ),
        urljoin(site.url, "category/page/2"): (
            '<html><body><a href="/comic/bbb">b</a><a href="/comic/aaa">a</a></body></html>'
        ),
    }

    def fake_soup(url, params=None, attempts=3):
        return BeautifulSoup(pages.get(url, "<html><body></body></html>"), "lxml")

    monkeypatch.setattr(site, "_page_soup", fake_soup)
    links = site.catalog()

    assert links == [f"{site.url}comic/aaa", f"{site.url}comic/bbb"]


@pytest.mark.db
def test_catalog_raises_when_a_category_page_is_blocked(monkeypatch):
    site = site_for(SITE)
    pages = {
        urljoin(site.url, "category"): (
            '<html><body><a href="/category/page/2">2</a></body></html>'
        ),
    }

    def fake_soup(url, params=None, attempts=3):
        return BeautifulSoup(pages.get(url, "<html><body></body></html>"), "lxml")

    monkeypatch.setattr(site, "_page_soup", fake_soup)
    with pytest.raises(RuntimeError, match="incomplete"):
        site.catalog()


@pytest.mark.db
def test_process_catalog_refuses_to_cache_an_empty_list(tmp_path, monkeypatch):
    site = site_for(SITE)
    monkeypatch.setattr(site, "catalog", lambda: [])
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError, match="empty"):
        site.process_catalog()
    assert not (tmp_path / "tmp" / "kaixinman_catalog.json").exists()


@pytest.mark.slow
def test_catalog():
    """Full category crawl. Run with: pytest -m slow"""
    site = site_for(SITE)
    skip_if_blocked(urljoin(site.url, "category"))
    links = site.catalog()
    assert links, "catalog() returned no links"
    assert len(links) == len(set(links)), "catalog() returned duplicates"
    for url in links:
        assert_site_url(site, url)
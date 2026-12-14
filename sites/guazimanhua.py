"""Source for 瓜子漫画 (https://www.guazimanhua.com).

Book pages carry a schema.org ComicStory block with the title, author, genre,
cover and description, plus a full chapter grid (`.all-chapter-grid`, newest
first). Chapter pages render every page image as a `.reading-image` element.

Pages are reachable directly from this host; the image CDN (img.guazicdn.com)
refuses direct connections, so chapter images go through the VPN pool.
"""

import json
import logging
import re
from pathlib import Path
from time import sleep
from urllib.parse import urljoin, urlsplit, parse_qs

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Author, Book, BookStatus, BookType, Chapter, Language, Tag
from sites.base_site import BaseSite
from utils.cbz import download_pages
from utils.custom_request import request_soup
from utils.db import get_or_create, transactional

logger = logging.getLogger(__name__)

HOSTS = {"www.guazimanhua.com", "guazimanhua.com"}
IMAGE_DOMAINS = ("guazicdn.com",)
STATUS_MAP = {
    "连载": BookStatus.ONGOING,
    "完结": BookStatus.COMPLETED,
    "已完结": BookStatus.COMPLETED,
    "全本": BookStatus.COMPLETED,
}


def _site_id(url: str, page: str) -> str | None:
    """Return the numeric id of a comic.php/chapter.php URL, or None if invalid."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in HOSTS or parts.path != f"/{page}.php":
        return None
    ids = parse_qs(parts.query).get("id")
    if ids and ids[0].isdigit():
        return ids[0]
    return None


def _ld_graph(soup) -> list[dict]:
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "")
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            return data.get("@graph") or [data]
    return []


def _ld_field(node: dict, key: str) -> str:
    value = node.get(key)
    if isinstance(value, dict):
        return str(value.get("name") or value.get("url") or "")
    return str(value or "")


def _ld_list(node: dict, key: str) -> list[str]:
    value = node.get(key)
    if isinstance(value, list):
        return [str(item.get("name") if isinstance(item, dict) else item) for item in value]
    if isinstance(value, str):
        return [value]
    return []


class Guazimanhua(BaseSite):
    name = "GUAZIMANHUA"
    url = "https://www.guazimanhua.com/"
    language = Language.CHINESE
    chapter_suffix = ".cbz"
    # Pages are reachable directly; only the image CDN needs the VPN pool.
    direct = True

    def _page_soup(self, url: str, timeout: float = 10, attempts: int = 3) -> BeautifulSoup:
        soup = request_soup(url, timeout=timeout, direct=True)
        for attempt in range(2, attempts + 1):
            if soup.select_one("h1") is not None:
                return soup
            logger.warning("Retrying %s (attempt %d of %d)", url, attempt, attempts)
            sleep(2 * (attempt - 1))
            soup = request_soup(url, timeout=timeout, direct=True)
        return soup

    @transactional
    def process_book(self, book_url: str, session: Session) -> None:
        comic_id = _site_id(book_url, "comic")
        if comic_id is None:
            logger.warning("Unexpected GUAZIMANHUA book URL: %s", book_url)
            return
        book_url = f"{self.url}comic.php?id={comic_id}"
        soup = self._page_soup(book_url)

        title_el = soup.select_one("h1")
        title = title_el.get_text(strip=True) if title_el else ""
        if not title:
            logger.warning("Book title missing for %s", book_url)
            return

        story = next((node for node in _ld_graph(soup) if node.get("@type") == "ComicStory"), {})
        description = _ld_field(story, "description")
        cover_url = _ld_field(story, "image")
        if not cover_url:
            cover_el = soup.select_one("img.mobile-comic-cover")
            cover_src = (cover_el.get("src") or cover_el.get("data-src")) if cover_el else ""
            cover_url = urljoin(book_url, cover_src) if cover_src else ""

        author_name = _ld_field(story, "author")
        tag_names = _ld_list(story, "genre")
        if not tag_names:
            tag_names = [t.get_text(strip=True) for t in soup.select(".mobile-comic-tags")
                         if "作者" not in t.get_text()]
        if not author_name:
            for el in soup.select(".mobile-comic-tags"):
                text = el.get_text(strip=True)
                if text.startswith("作者"):
                    author_name = text.split("：", 1)[-1].split(":", 1)[-1].strip()

        status = BookStatus.UNKNOWN
        meta = soup.select_one(".meta")
        meta_text = meta.get_text(" ", strip=True) if meta else ""
        for word, mapped in STATUS_MAP.items():
            if word in meta_text:
                status = mapped
                break

        chapters = []
        seen = set()
        grid = soup.select(".all-chapter-grid a[href*='chapter.php']")
        for link in reversed(grid):  # the grid is newest first
            chapter_id = _site_id(urljoin(self.url, link["href"]), "chapter")
            name = link.get_text(" ", strip=True)
            if chapter_id is None or not name:
                continue
            chapter_url = f"{self.url}chapter.php?id={chapter_id}"
            if chapter_url not in seen:
                seen.add(chapter_url)
                chapters.append((chapter_url, name))
        if not chapters:
            logger.warning("Chapter list missing for %s", book_url)
            return

        book = get_or_create(
            session,
            Book,
            defaults={
                "title": title,
                "description": description,
                "cover_url": cover_url,
                "language": self.language,
                "type": BookType.MANHUA,
                "status": status,
                "id_site": self.id_site,
                "chapters_count": 0,
            },
            url=book_url,
        )
        book.title = title
        book.description = description
        book.cover_url = cover_url
        book.status = status

        if author_name and len(author_name) <= 50:
            book.author = get_or_create(session, Author, nickname=author_name)
        names = dict.fromkeys(name for name in tag_names if 0 < len(name) <= 20)
        if names:
            book.tags = [get_or_create(session, Tag, name=name) for name in names]

        saved = {chapter.url: chapter for chapter in book.chapters}
        used = {chapter.number for chapter in saved.values()}
        next_number = max(used, default=0) + 1
        for position, (chapter_url, name) in enumerate(chapters, start=1):
            if chapter_url in saved:
                saved[chapter_url].name = name
                continue
            if position not in used:
                number = position
            else:
                while next_number in used:
                    next_number += 1
                number = next_number
            used.add(number)
            book.chapters.append(Chapter(url=chapter_url, name=name, number=number))
        book.chapters_count = len(book.chapters)
        logger.debug("Book %s processed", book_url)

    @transactional
    def process_chapter(self, chapter_url: str, session: Session) -> None:
        from sites.downloads import cache_chapter

        chapter = session.scalar(
            select(Chapter).join(Chapter.book)
            .where(Chapter.url == chapter_url, Book.id_site == self.id_site)
        )
        if chapter is None:
            logger.warning("Chapter not found in database: %s", chapter_url)
            return
        cache_chapter(session, chapter, chapter.book.site)

    @staticmethod
    def download_chapter(chapter_url: str, path: Path, on_progress=None) -> str:
        if _site_id(chapter_url, "chapter") is None:
            raise ValueError("Unexpected GUAZIMANHUA chapter URL")

        soup = request_soup(chapter_url, timeout=15, direct=True)
        urls = []
        for img in soup.select(".reading-image"):
            src = img.get("src") or img.get("data-src") or ""
            if not src:
                continue
            url = urlsplit(urljoin(chapter_url, src))
            host = url.hostname or ""
            if url.scheme != "https" or not any(
                host == domain or host.endswith("." + domain) for domain in IMAGE_DOMAINS
            ):
                raise ValueError("Unexpected GUAZIMANHUA image host")
            urls.append(url.geturl())
        if not urls:
            raise ValueError("GUAZIMANHUA chapter image list is empty")

        # The image CDN refuses direct connections from this host.
        download_pages(urls, path, "GUAZIMANHUA", on_progress, direct=False)
        title_el = soup.select_one("h1")
        return title_el.get_text(strip=True) if title_el else ""
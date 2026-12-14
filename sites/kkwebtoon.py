"""Source for KK酷看漫画 (https://kkwebtoon.com).

Book pages list the chapters in reading order (oldest first) as links of the
form /chapter/<comic>/<chapter>; the chapter page renders every page image
inside `li.comic-page`. Pages are reachable directly from this host; the image
CDN (s3-tbu-og.kkwebtoon.com) refuses direct connections, so chapter images go
through the VPN pool.
"""

import logging
import re
from pathlib import Path
from time import sleep
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Author, Book, BookStatus, BookType, Chapter, Language, Tag
from sites.base_site import BaseSite
from utils.cbz import download_pages
from utils.custom_request import request_soup
from utils.db import get_or_create, transactional

logger = logging.getLogger(__name__)

HOSTS = {"kkwebtoon.com", "www.kkwebtoon.com"}
IMAGE_DOMAINS = ("kkwebtoon.com",)
BOOK_PATH = re.compile(r"/comic/(\d+)/?$")
CHAPTER_PATH = re.compile(r"/chapter/(\d+)/(\d+)/?$")
STATUS_MAP = {
    "连载中": BookStatus.ONGOING,
    "连载": BookStatus.ONGOING,
    "完结": BookStatus.COMPLETED,
    "已完结": BookStatus.COMPLETED,
}


def _clean_chapter_name(text: str) -> str:
    text = re.sub(r"\d{4}-\d{2}-\d{2}", " ", text)
    text = re.sub(r"免费|VIP专属|限时免费|会员免费|限费", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class Kkwebtoon(BaseSite):
    name = "KKWEBTOON"
    url = "https://kkwebtoon.com/"
    language = Language.CHINESE
    chapter_suffix = ".cbz"
    # Pages are reachable directly; only the image CDN needs the VPN pool.
    direct = True

    def _site_path(self, href: str, pattern: re.Pattern) -> re.Match | None:
        parsed = urlsplit(urljoin(self.url, href))
        if parsed.scheme == "https" and parsed.netloc in HOSTS:
            return pattern.fullmatch(parsed.path)
        return None

    def _page_soup(self, url: str, timeout: float = 10, attempts: int = 3) -> BeautifulSoup:
        soup = request_soup(url, timeout=timeout, direct=True)
        for attempt in range(2, attempts + 1):
            if soup.select_one("h1") is not None or soup.select_one("li.comic-page") is not None:
                return soup
            logger.warning("Retrying %s (attempt %d of %d)", url, attempt, attempts)
            sleep(2 * (attempt - 1))
            soup = request_soup(url, timeout=timeout, direct=True)
        return soup

    @transactional
    def process_book(self, book_url: str, session: Session) -> None:
        match = self._site_path(book_url, BOOK_PATH)
        if match is None:
            logger.warning("Unexpected KKWEBTOON book URL: %s", book_url)
            return
        comic_id = match[1]
        book_url = urljoin(self.url, f"/comic/{comic_id}")
        soup = self._page_soup(book_url)

        title_el = soup.select_one("h1")
        title = title_el.get_text(strip=True) if title_el else ""
        if not title:
            logger.warning("Book title missing for %s", book_url)
            return

        cover_el = soup.select_one("img")
        cover_src = (cover_el.get("src") or cover_el.get("data-src")) if cover_el else ""
        cover_url = urljoin(book_url, cover_src) if cover_src else ""

        author_name = ""
        if author_el := soup.select_one(".lz-detail-author em"):
            author_name = author_el.get_text(strip=True)
        tag_names = [t.get_text(strip=True).lstrip("#") for t in soup.select(".lz-detail-tags .lz-tag")]

        status = BookStatus.UNKNOWN
        for el in soup.select("span"):
            text = el.get_text(strip=True)
            if text in STATUS_MAP:
                status = STATUS_MAP[text]
                break

        chapters = []
        seen = set()
        for link in soup.select("a[href*='/chapter/']"):
            chapter = self._site_path(link["href"], CHAPTER_PATH)
            name = _clean_chapter_name(link.get_text(" ", strip=True))
            if chapter is None or chapter[1] != comic_id or not name:
                continue
            chapter_url = urljoin(self.url, f"/chapter/{comic_id}/{chapter[2]}")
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
                "description": "",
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
        source = urlsplit(chapter_url)
        if (
            source.scheme not in {"http", "https"}
            or source.hostname not in HOSTS
            or not CHAPTER_PATH.fullmatch(source.path)
        ):
            raise ValueError("Unexpected KKWEBTOON chapter URL")

        soup = request_soup(chapter_url, timeout=15, direct=True)
        urls = []
        for img in soup.select("li.comic-page img"):
            src = img.get("src") or img.get("data-src") or img.get("data-original") or ""
            if not src:
                continue
            url = urlsplit(urljoin(chapter_url, src))
            host = url.hostname or ""
            if url.scheme != "https" or not any(
                host == domain or host.endswith("." + domain) for domain in IMAGE_DOMAINS
            ):
                raise ValueError("Unexpected KKWEBTOON image host")
            urls.append(url.geturl())
        if not urls:
            raise ValueError("KKWEBTOON chapter image list is empty")

        # The image CDN refuses direct connections from this host.
        download_pages(urls, path, "KKWEBTOON", on_progress, direct=False)
        return ""
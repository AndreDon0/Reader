import logging
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import quote, urljoin, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Author, Book, BookStatus, BookType, Chapter, SiteCheck, Tag, Language
from sites.base_site import BaseSite
from utils.custom_request import request, request_soup
from utils.db import get_or_create, transactional

logger = logging.getLogger(__name__)

HOSTS = {"www.uukan.org", "uukan.org"}
BOOK_PATH = re.compile(r"/book/[A-Za-z0-9]+\.html$")
CHAPTER_PATH = re.compile(r"/chapter/[A-Za-z0-9]+/[A-Za-z0-9]+\.html$")
STATUS_MAP = {"连载中": BookStatus.ONGOING, "已完结": BookStatus.COMPLETED, "全本": BookStatus.COMPLETED}


def _parse_number(name: str) -> int | None:
    """Extract the chapter number from a name like '第780章 摊牌'."""
    match = re.search(r"第\s*(\d+)", name)
    return int(match.group(1)) if match else None


class Uukan(BaseSite):
    name = "UUKAN"
    url = "https://www.uukan.org/"
    language = Language.CHINESE
    chapter_suffix = ""

    def is_up(self) -> bool:
        # The site is reachable directly; the VPN pool is degraded on this host.
        response = request(self.url, timeout=10, direct=True)
        up = response is not None and response.status_code == 200
        with self.session_factory.begin() as session:
            get_or_create(session, SiteCheck, defaults={"is_up": up}, id_site=self.id_site)
        return up

    def _valid(self, url: str, pattern: re.Pattern) -> bool:
        parts = urlsplit(url)
        return (
            parts.scheme in {"http", "https"}
            and parts.hostname in HOSTS
            and pattern.match(parts.path) is not None
        )

    def _page(self, url: str, attempts: int = 3):
        """Fetch and parse a page, retrying the site's intermittent failures."""
        soup = None
        for attempt in range(1, attempts + 1):
            soup = request_soup(url, timeout=15, direct=True)
            if soup is not None and len(soup.get_text(strip=True)) > 50:
                return soup
            if attempt < attempts:
                sleep(2 * attempt)
        return soup

    def new(self) -> list[str]:
        soup = self._page(self.url)
        found: list[str] = []
        for link in soup.select('a[href^="/book/"]'):
            book_url = urljoin(self.url, link["href"])
            if self._valid(book_url, BOOK_PATH) and book_url not in found:
                found.append(book_url)
        return found

    def search(self, title: str) -> list[str]:
        soup = self._page(f"{self.url}search/{quote(title)}.html")
        found: list[str] = []
        for link in soup.select('a[href^="/book/"]'):
            book_url = urljoin(self.url, link["href"])
            if self._valid(book_url, BOOK_PATH) and book_url not in found:
                found.append(book_url)
        return found

    @transactional
    def process_book(self, book_url: str, session: Session) -> None:
        if not self._valid(book_url, BOOK_PATH):
            logger.warning("Unexpected UUKAN book URL: %s", book_url)
            return

        soup = self._page(book_url)
        title_el = soup.select_one("h1.booktitle")
        if title_el is None or not title_el.get_text(strip=True):
            logger.warning("UUKAN book title missing for %s", book_url)
            return
        title = title_el.get_text(strip=True)

        author_el = soup.select_one(".booktag a.red")
        nickname = (author_el.get_text(strip=True) if author_el else "No author")[:50]
        author = get_or_create(session, Author, nickname=nickname)

        tags = []
        for link in soup.select(".booktag a.blue"):
            tag_name = link.get_text(strip=True)
            if tag_name and len(tag_name) <= 20:
                tags.append(get_or_create(session, Tag, name=tag_name))

        status_el = soup.select_one(".booktag span.red")
        status = STATUS_MAP.get(
            status_el.get_text(strip=True) if status_el else "", BookStatus.UNKNOWN
        )

        intro_el = soup.select_one("p.bookintro")
        description = intro_el.get_text("\n", strip=True) if intro_el else ""

        cover_el = soup.select_one(".bookcover img")
        cover_src = cover_el.get("src") if cover_el else ""
        cover_url = urljoin(book_url, cover_src) if cover_src else ""

        book = get_or_create(
            session,
            Book,
            defaults={
                "title": title,
                "description": description,
                "cover_url": cover_url,
                "language": self.language,
                "type": BookType.NOVEL,
                "status": status,
                "chapters_count": 0,
                "id_site": self.id_site,
                "author": author,
                "tags": tags,
            },
            url=book_url,
        )
        book.title = title
        book.description = description
        book.cover_url = cover_url
        book.status = status
        book.author = author
        book.tags = tags

        self._sync_chapters(session, book, book_url, soup)

    def _sync_chapters(self, session: Session, book: Book, book_url: str, book_soup) -> None:
        book_id = book_url.rsplit("/", 1)[-1]
        if book_id.endswith(".html"):
            book_id = book_id[:-5]
        toc_url = f"{self.url}chapter/{book_id}.html"
        toc_soup = self._page(toc_url)

        # (chapter_url, name, preferred_number)
        items: list[tuple[str, str, int | None]] = []
        for entry in toc_soup.select("#allchapter dd[data-num]"):
            link = entry.find("a")
            if link is None or not link.get("href"):
                continue
            chapter_url = urljoin(toc_url, link["href"])
            if not self._valid(chapter_url, CHAPTER_PATH):
                continue
            name = link.get("title") or link.get_text(strip=True)
            try:
                number = int(entry["data-num"])
            except (KeyError, ValueError):
                number = None
            items.append((chapter_url, name, number))

        # The book page also lists the newest chapters; for books with more
        # chapters than the catalogue window those are the only place they appear.
        for link in book_soup.select("#allchapter dd a[href]"):
            chapter_url = urljoin(book_url, link["href"])
            if not self._valid(chapter_url, CHAPTER_PATH):
                continue
            if any(item[0] == chapter_url for item in items):
                continue
            name = link.get("title") or link.get_text(strip=True)
            items.append((chapter_url, name, _parse_number(name)))

        saved = session.execute(
            select(Chapter.url, Chapter.number).where(Chapter.book == book)
        ).all()
        saved_urls = {url for url, _ in saved}
        used_numbers = {number for _, number in saved}

        added = 0
        for chapter_url, name, number in items:
            if chapter_url in saved_urls:
                continue
            if number is None or number in used_numbers:
                number = _parse_number(name)
            if number is None or number in used_numbers:
                number = max(used_numbers, default=0) + 1
                while number in used_numbers:
                    number += 1
            session.add(Chapter(number=number, url=chapter_url, name=name, book=book))
            saved_urls.add(chapter_url)
            used_numbers.add(number)
            added += 1

        book.chapters_count = len(saved) + added
        if not items:
            logger.warning("UUKAN chapter list missing for %s", book_url)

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
    def download_chapter(chapter_url: str, path: Path) -> str:
        parts = urlsplit(chapter_url)
        if (
            parts.scheme not in {"http", "https"}
            or parts.hostname not in HOSTS
            or not CHAPTER_PATH.match(parts.path)
        ):
            raise ValueError("Unexpected UUKAN chapter URL")

        soup = None
        for attempt in range(1, 4):
            soup = request_soup(chapter_url, timeout=15, direct=True)
            if soup is not None and soup.select_one(".readcontent") is not None:
                break
            if attempt < 3:
                sleep(2 * attempt)

        content_el = soup.select_one(".readcontent") if soup is not None else None
        if content_el is None:
            raise ValueError("UUKAN chapter content missing")

        name_el = soup.select_one("h1.pt10")
        name = name_el.get_text(strip=True) if name_el else ""
        if not name:
            hidden = soup.select_one("#chName")
            if hidden is not None:
                name = hidden.get("value", "")

        content = content_el.get_text("\n", strip=True)
        if not content:
            raise ValueError("UUKAN returned no chapter text")

        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
            tmp_path = Path(temporary.name)
            try:
                temporary.write(f"{name}\n\n{content}\n" if name else f"{content}\n")
                temporary.close()
                tmp_path.replace(path)
            finally:
                tmp_path.unlink(missing_ok=True)
        return name
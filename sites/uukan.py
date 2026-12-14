import json
import logging
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import quote, urljoin, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session
from tqdm import tqdm

from models import Author, Book, BookStatus, BookType, Chapter, Tag, Language
from sites.base_site import BaseSite
from utils.checkpoint import load_checkpoint, save_checkpoint
from utils.custom_request import request, request_soup
from utils.db import get_or_create, transactional

logger = logging.getLogger(__name__)

HOSTS = {"www.uukan.org", "uukan.org"}
BOOK_PATH = re.compile(r"/book/[A-Za-z0-9]+\.html$")
CHAPTER_PATH = re.compile(r"/chapter/[A-Za-z0-9]+/[A-Za-z0-9]+\.html$")
# Later pages of a book's chapter list: /chapter/<book>/<page>.html
TOC_PAGE_PATH = re.compile(r"/chapter/[A-Za-z0-9]+/(\d+)\.html$")
CATEGORY_PATH = re.compile(r"/library/[A-Za-z0-9]+\.html$")
CATEGORY_PAGE_PATH = re.compile(r"/library/[A-Za-z0-9]+/(\d+)\.html$")
FULL_PAGE_PATH = re.compile(r"/full/(\d+)\.html$")
STATUS_MAP = {"连载中": BookStatus.ONGOING, "已完结": BookStatus.COMPLETED, "全本": BookStatus.COMPLETED}
# Runaway guard: 60 pages x 500 chapters is far past any book on the site.
MAX_TOC_PAGES = 60


def _parse_number(name: str) -> int | None:
    """Extract the chapter number from a name like '第780章 摊牌'."""
    match = re.search(r"第\s*(\d+)", name)
    return int(match.group(1)) if match else None


class Uukan(BaseSite):
    name = "UUKAN"
    url = "https://www.uukan.org/"
    language = Language.CHINESE
    chapter_suffix = ""
    # Small pages are reachable directly; the VPN pool is degraded on this
    # host. The chapter-list pages are the exception: Cloudflare truncates
    # them on direct connections, so they go through the pool instead.
    direct = True

    def _valid(self, url: str, pattern: re.Pattern) -> bool:
        parts = urlsplit(url)
        return (
            parts.scheme in {"http", "https"}
            and parts.hostname in HOSTS
            and pattern.match(parts.path) is not None
        )

    def _page(self, url: str, attempts: int = 3):
        """Fetch and parse a page, retrying the site's intermittent failures.

        Returns an empty soup when every attempt fails.
        """
        soup = request_soup(url, timeout=15, direct=True)
        for attempt in range(2, attempts + 1):
            if len(soup.get_text(strip=True)) > 50:
                return soup
            logger.warning("Retrying %s (attempt %d of %d)", url, attempt, attempts)
            sleep(2 * (attempt - 1))
            soup = request_soup(url, timeout=15, direct=True)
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

    def _book_links(self, soup) -> list[str]:
        links = []
        for link in soup.select('a[href^="/book/"]'):
            book_url = urljoin(self.url, link["href"])
            if self._valid(book_url, BOOK_PATH) and book_url not in links:
                links.append(book_url)
        return links

    @staticmethod
    def _last_page(soup, page_pattern: re.Pattern) -> int:
        """The highest page a pagination bar advertises; deeper pages repeat the last one."""
        pages = {1}
        for link in soup.select("a[href]"):
            match = page_pattern.fullmatch(urlsplit(link["href"]).path)
            if match:
                pages.add(int(match[1]))
        return max(pages)

    def catalog(self) -> list[str]:
        """Every book the site lists: homepage, all categories, and completed books."""
        home_url, library_url = self.url, f"{self.url}library.html"
        home = self._page(home_url)
        library = self._page(library_url)

        categories: list[str] = []
        links = self._book_links(home)
        for soup in (home, library):
            for link in soup.select('a[href^="/library/"]'):
                category_url = urljoin(self.url, link["href"])
                if CATEGORY_PATH.fullmatch(urlsplit(category_url).path) and category_url not in categories:
                    categories.append(category_url)
        if not categories:
            raise RuntimeError(
                "UUKAN catalog found no categories — the site blocks the crawl or the structure changed"
            )

        # A blocked listing page must fail the whole crawl: caching a partial
        # link list would silently miss the books on the pages that failed.
        failed = [url for url, soup in ((home_url, home), (library_url, library))
                  if not soup.get_text(strip=True)]
        for category_url in categories:
            soup = self._page(category_url)
            if not soup.get_text(strip=True):
                failed.append(category_url)
                continue
            before = len(links)
            links.extend(self._book_links(soup))
            for page in range(2, self._last_page(soup, CATEGORY_PAGE_PATH) + 1):
                page_url = f"{category_url[:-5]}/{page}.html"
                page_soup = self._page(page_url)
                if not page_soup.get_text(strip=True):
                    failed.append(page_url)
                    continue
                links.extend(self._book_links(page_soup))
            if len(links) == before:
                logger.warning("UUKAN category yielded no books: %s", category_url)

        full_url = f"{self.url}full.html"
        full = self._page(full_url)
        if not full.get_text(strip=True):
            failed.append(full_url)
        else:
            links.extend(self._book_links(full))
            for page in range(2, self._last_page(full, FULL_PAGE_PATH) + 1):
                page_url = f"{self.url}full/{page}.html"
                page_soup = self._page(page_url)
                if not page_soup.get_text(strip=True):
                    failed.append(page_url)
                    continue
                links.extend(self._book_links(page_soup))

        if failed:
            raise RuntimeError(
                f"UUKAN catalog crawl incomplete: {len(failed)} listing pages failed; "
                "retry later — caching a partial list would silently miss books"
            )
        return list(dict.fromkeys(links))

    def process_catalog(self) -> None:
        path = Path("tmp/uukan_catalog.json")
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                links = json.load(f)
        else:
            links = self.catalog()

        # A blocked crawl must not cache an empty link list.
        if not links:
            raise RuntimeError(
                "UUKAN catalog is empty — the site blocks the crawl or the structure changed; "
                "delete tmp/uukan_catalog.json and retry"
            )
        if not path.exists():
            with open(path, "w", encoding="utf-8") as f:
                json.dump(links, f)

        state = load_checkpoint("uukan", 0)
        for i in tqdm(range(state, len(links)), desc="Processing catalog"):
            try:
                self.process_book(links[i])
            except Exception as e:
                e.add_note(f"Failed to process book: {links[i]}")
                raise
            save_checkpoint("uukan", i + 1)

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

    def _toc_soup(self, toc_url: str, attempts: int = 3):
        """Fetch a chapter-list page through the VPN pool, retrying failures.

        Cloudflare truncates these large pages on direct connections from
        this host (the response stalls after a few kilobytes), so the pool
        route is the only one that delivers them whole. Returns an empty
        soup when every attempt fails.
        """
        soup = request_soup(toc_url, timeout=20, direct=False)
        for attempt in range(2, attempts + 1):
            if soup.select_one("#allchapter dd[data-num]") is not None:
                return soup
            logger.warning("Retrying %s (attempt %d of %d)", toc_url, attempt, attempts)
            sleep(2 * (attempt - 1))
            soup = request_soup(toc_url, timeout=20, direct=False)
        return soup

    @staticmethod
    def _toc_whole(soup) -> bool:
        """True when the first chapter-list page arrived complete.

        A truncated page still carries entries, so compare them with what
        the page's own jump selector advertises: a list spanning several
        pages must arrive with its full first page; a single-page list only
        needs one entry.
        """
        entries = soup.select("#allchapter dd[data-num]")
        if not entries:
            return False
        return len(soup.select("#linkIndex option")) <= 1 or len(entries) >= 100

    def _chapter_entries(self, soup, page_url: str) -> list[tuple[str, str, int | None]]:
        """(chapter_url, name, number) for every chapter listed on one page."""
        entries: list[tuple[str, str, int | None]] = []
        for entry in soup.select("#allchapter dd[data-num]"):
            link = entry.find("a")
            if link is None or not link.get("href"):
                continue
            chapter_url = urljoin(page_url, link["href"])
            if not self._valid(chapter_url, CHAPTER_PATH):
                continue
            name = link.get("title") or link.get_text(strip=True)
            try:
                number = int(entry["data-num"])
            except (KeyError, ValueError):
                number = None
            entries.append((chapter_url, name, number))
        return entries

    def _toc_pages(self, toc_soup, toc_url: str) -> list[tuple[int, str]]:
        """The remaining pages of the chapter list, as (number, url).

        The jump selector advertises every page; page 1 is the page already
        fetched. Pages beyond the runaway guard are skipped with a warning.
        """
        pages: dict[int, str] = {}
        for option in toc_soup.select("#linkIndex option"):
            page_url = urljoin(toc_url, option.get("value", ""))
            if not self._valid(page_url, TOC_PAGE_PATH):
                continue
            number = int(TOC_PAGE_PATH.match(urlsplit(page_url).path)[1])
            if number > MAX_TOC_PAGES:
                logger.warning("UUKAN chapter list page %d exceeds the guard; skipping", number)
                continue
            if number > 1:
                pages.setdefault(number, page_url)
        return sorted(pages.items())

    def _sync_chapters(self, session: Session, book: Book, book_url: str, book_soup) -> None:
        book_id = book_url.rsplit("/", 1)[-1]
        if book_id.endswith(".html"):
            book_id = book_id[:-5]
        toc_url = f"{self.url}chapter/{book_id}.html"

        # (chapter_url, name, preferred_number)
        items: list[tuple[str, str, int | None]] = []
        toc_soup = self._toc_soup(toc_url)
        if not self._toc_whole(toc_soup):
            # Unreachable or truncated: the book keeps whatever it already
            # has, and the next run fills the gap once the page arrives whole.
            logger.warning("UUKAN chapter list unavailable for %s", book_url)
        else:
            items.extend(self._chapter_entries(toc_soup, toc_url))
            pages = self._toc_pages(toc_soup, toc_url)
            last_number = pages[-1][0] if pages else 1
            for number, page_url in pages:
                page_soup = self._toc_soup(page_url, attempts=2)
                entries = self._chapter_entries(page_soup, page_url)
                # Every page but the last must arrive whole; the last one
                # carries the remainder of the list.
                if len(entries) < (1 if number == last_number else 100):
                    logger.warning(
                        "UUKAN chapter list page %d incomplete (%d entries): %s",
                        number, len(entries), page_url,
                    )
                    continue
                items.extend(entries)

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
    def download_chapter(chapter_url: str, path: Path, on_progress=None) -> str:
        # Text chapters arrive as one piece, so there are no page events to report.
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
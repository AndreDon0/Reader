"""Source for 开心漫 (https://www.kaixinman.com), the same 包子漫画-family CMS as PIGMH.

Chapter pages embed the image list in the encrypted params blob (utils.bzcms);
images live on the bzcdn CDN and download directly. The site's WAF answers 403
for the homepage, /update, /category and /search from this host, and plain
requests are blocked by Cloudflare's TLS fingerprint check — pages go through
curl_cffi browser impersonation instead, and the health probe uses robots.txt
because the homepage is blocked. Discovery (new/search/catalog) returns nothing
while the WAF window holds.
"""

import json
import logging
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
from sqlalchemy import select
from sqlalchemy.orm import Session
from tqdm import tqdm

from models import Author, Book, BookStatus, BookType, Chapter, Language, Tag
from sites.base_site import BaseSite
from utils.bzcms import PAGE_KEY, PARAMS_SCRIPT, decrypt_params, image_urls
from utils.cbz import image_suffix
from utils.checkpoint import load_checkpoint, save_checkpoint
from utils.custom_request import request
from utils.db import get_or_create, transactional

logger = logging.getLogger(__name__)


class Kaixinman(BaseSite):
    name = "KAIXINMAN"
    url = "https://www.kaixinman.com/"
    language = Language.CHINESE
    chapter_suffix = ".cbz"
    # Cloudflare's TLS fingerprint check blocks plain requests from this
    # host; browser impersonation gets the pages through.
    IMPERSONATE = "safari18_0"
    # The homepage is WAF-blocked from this host, so health probes use a
    # path the origin serves.
    health_path = "robots.txt"
    direct = True

    HOSTS = {"www.kaixinman.com", "kaixinman.com"}
    IMAGE_DOMAINS = ("bzcdn.net", "baozimh.com", "baozimhcn.com", "kaixinman.com")
    BOOK_PATH = re.compile(r"/comic/([A-Za-z0-9]+)/?$")
    CHAPTER_PATH = re.compile(r"/chapter/([A-Za-z0-9]+)/?$")
    STATUS_MAP = {
        "连载中": BookStatus.ONGOING,
        "连载": BookStatus.ONGOING,
        "完结": BookStatus.COMPLETED,
        "已完结": BookStatus.COMPLETED,
        "全本": BookStatus.COMPLETED,
    }

    def _site_path(self, href: str, pattern: re.Pattern) -> re.Match | None:
        parsed = urlsplit(urljoin(self.url, href))
        if parsed.scheme == "https" and parsed.netloc in self.HOSTS:
            return pattern.fullmatch(parsed.path)
        return None

    def _page(self, url: str, params: dict | None = None, attempts: int = 3, timeout: float = 15):
        """GET a page through curl_cffi impersonation, retrying the WAF's
        intermittent 403s. Returns None when every attempt fails.

        Plain requests are blocked by Cloudflare's TLS fingerprint check from
        this host, so pages do not go through the shared request() helper.
        """
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                sleep(2 * (attempt - 1))
            try:
                response = cffi_requests.get(
                    url, params=params, impersonate=self.IMPERSONATE, timeout=timeout,
                )
            except Exception:
                response = None
            if response is not None and response.status_code == 200:
                return response
            status = response.status_code if response is not None else "unreachable"
            if response is not None:
                response.close()
            if attempt < attempts:
                logger.warning("Retrying %s (attempt %d of %d, %s)", url, attempt + 1, attempts, status)
        return None

    def _page_soup(self, url: str, params: dict | None = None, attempts: int = 3) -> BeautifulSoup:
        """Fetch and parse a page; an empty soup when every attempt fails."""
        response = self._page(url, params=params, attempts=attempts)
        if response is None:
            return BeautifulSoup("", "lxml")
        try:
            return BeautifulSoup(response.content, "lxml")
        finally:
            response.close()

    def _comic_links(self, soup) -> list[str]:
        links = []
        for link in soup.select('a[href*="/comic/"]'):
            match = self._site_path(link["href"], self.BOOK_PATH)
            if match:
                links.append(urljoin(self.url, f"/comic/{match[1]}"))
        return list(dict.fromkeys(links))

    def new(self) -> list[str]:
        soup = self._page_soup(urljoin(self.url, "update"))
        links = self._comic_links(soup)
        if not links:
            logger.warning("KAIXINMAN update feed yielded no books (WAF block or empty page)")
        return links

    def search(self, title: str) -> list[str]:
        soup = self._page_soup(urljoin(self.url, "search"), params={"q": title})
        return self._comic_links(soup)

    def catalog(self) -> list[str]:
        soup = self._page_soup(urljoin(self.url, "category"))
        pages = set()
        for link in soup.select('a[href*="/category/page/"]'):
            match = re.fullmatch(r"/category/page/(\d+)", urlsplit(link["href"]).path)
            if match:
                pages.add(int(match[1]))
        last_page = max(pages, default=1)

        links = []
        failed = []
        for page in range(1, last_page + 1):
            page_url = (
                urljoin(self.url, "category") if page == 1
                else urljoin(self.url, f"category/page/{page}")
            )
            page_soup = self._page_soup(page_url)
            if not page_soup.select('a[href*="/comic/"]'):
                failed.append(page_url)
                continue
            links.extend(self._comic_links(page_soup))
        if failed:
            raise RuntimeError(
                f"KAIXINMAN catalog crawl incomplete: {len(failed)} of {last_page} category pages "
                "are blocked; retry later — caching a partial list would silently miss books"
            )
        return list(dict.fromkeys(links))

    @transactional
    def process_book(self, book_url: str, session: Session) -> None:
        match = self._site_path(book_url, self.BOOK_PATH)
        if match is None:
            logger.warning("Unexpected KAIXINMAN book URL: %s", book_url)
            return
        book_url = urljoin(self.url, f"/comic/{match[1]}")
        soup = self._page_soup(book_url)

        title_el = soup.select_one("h1.title span") or soup.select_one("h1.title")
        if title_el is None or not title_el.get_text(strip=True):
            logger.warning("Book title missing for %s", book_url)
            return
        title = title_el.get_text(strip=True)

        cover_el = soup.select_one("img.lazy")
        cover_src = (cover_el.get("data-original") or cover_el.get("src")) if cover_el else ""
        cover_url = urljoin(book_url, cover_src) if cover_src else ""

        description = ""
        if desc_el := soup.select_one("p.desc"):
            description = re.sub(r"^简介[：:]\s*", "", desc_el.get_text(" ", strip=True))

        author_name = ""
        tag_names = []
        for el in soup.select("p.data span.text-muted"):
            text = el.get_text(strip=True)
            if text.startswith(("作者：", "作者:")):
                author_name = text.split("：", 1)[-1].split(":", 1)[-1].strip()
            elif text.startswith(("类型：", "类型:")):
                tag_names = [anchor.get_text(strip=True) for anchor in el.select("a")]

        # The status badge sits next to the cover image; the same class also
        # appears on other books listed on the page, so walk from the cover.
        status = BookStatus.UNKNOWN
        status_el = cover_el.find_next_sibling("span") if cover_el is not None else None
        if status_el is not None:
            status = self.STATUS_MAP.get(status_el.get_text(strip=True), BookStatus.UNKNOWN)

        chapters = []
        seen = set()
        for link in soup.select("ul.chapter-list a[href]"):
            chapter = self._site_path(link["href"], self.CHAPTER_PATH)
            name = link.get_text(" ", strip=True)
            if chapter is None or not name:
                continue
            chapter_url = urljoin(self.url, f"/chapter/{chapter[1]}")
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
    def download_chapter(chapter_url: str, path: Path) -> str:
        source = urlsplit(chapter_url)
        if (
            source.scheme not in {"http", "https"}
            or source.hostname not in Kaixinman.HOSTS
            or not Kaixinman.CHAPTER_PATH.fullmatch(source.path)
        ):
            raise ValueError("Unexpected KAIXINMAN chapter URL")

        payload = None
        last_error: Exception = ValueError("KAIXINMAN chapter image list missing")
        for attempt in range(3):
            if attempt:
                sleep(2 * attempt)
            try:
                response = cffi_requests.get(
                    chapter_url, impersonate=Kaixinman.IMPERSONATE, timeout=15,
                )
            except Exception:
                response = None
            if response is None:
                last_error = ValueError("KAIXINMAN chapter page unreachable")
                continue
            if response.status_code != 200:
                status = response.status_code
                response.close()
                last_error = ValueError(f"KAIXINMAN chapter page HTTP {status}")
                continue
            soup = BeautifulSoup(response.content, "lxml")
            response.close()
            blob = next(
                (
                    match[1]
                    for script in soup.select("script:not([src])")
                    if (match := PARAMS_SCRIPT.search(script.string or ""))
                ),
                None,
            )
            if blob is None:
                last_error = ValueError("KAIXINMAN chapter image list missing")
                continue
            try:
                payload = decrypt_params(blob, chapter_url, Kaixinman.HOSTS, PAGE_KEY)
                break
            except ValueError as exc:
                last_error = exc
        if payload is None:
            raise last_error
        urls = image_urls(payload, chapter_url, Kaixinman.IMAGE_DOMAINS)

        # The image CDN is reachable without impersonation; plain requests it is.
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as temporary:
            tmp_path = Path(temporary.name)
        try:
            with ZipFile(tmp_path, "w") as archive:
                for number, url in enumerate(urls, start=1):
                    image, status = None, None
                    for attempt in range(2):
                        response = request(url, timeout=20, direct=True)
                        if response is None:
                            continue
                        with response:
                            status = response.status_code
                            if status == 200:
                                image = response.content
                        if image is not None or status not in (429, 500, 502, 503, 504):
                            break
                        sleep(2)
                    if image is None:
                        detail = f" (HTTP {status})" if status else ""
                        raise ValueError(f"Could not download KAIXINMAN page {number}{detail}")
                    suffix = image_suffix(image)
                    if suffix is None:
                        raise ValueError(f"Invalid image for KAIXINMAN page {number}")
                    archive.writestr(f"{number:05d}{suffix}", image)
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)
        logger.debug("Chapter %s cached (%d pages)", chapter_url, len(urls))
        return str(payload.get("chapter_title", ""))

    def process_catalog(self) -> None:
        path = Path("tmp/kaixinman_catalog.json")
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                links = json.load(f)
        else:
            links = self.catalog()

        # A blocked crawl must not cache an empty link list.
        if not links:
            raise RuntimeError(
                "KAIXINMAN catalog is empty — the site blocks the crawl or the structure changed; "
                "delete tmp/kaixinman_catalog.json and retry"
            )
        if not path.exists():
            with open(path, "w", encoding="utf-8") as f:
                json.dump(links, f)

        state = load_checkpoint("kaixinman", 0)
        for i in tqdm(range(state, len(links)), desc="Processing catalog"):
            try:
                self.process_book(links[i])
            except Exception as e:
                e.add_note(f"Failed to process book: {links[i]}")
                raise
            save_checkpoint("kaixinman", i + 1)
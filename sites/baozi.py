"""Sources for the 包子漫画-family CMS sites 奈斯漫画 (nicemh.com) and 豆包漫画
(doubaomanhua.com), the same machinery PIGMH and KAIXINMAN use.

Chapter pages embed the image list in the encrypted params blob (utils.bzcms,
shared PAGE_KEY); images live on the bzcdn CDN and download directly. The site
pages themselves are blocked from this host on direct connections, so page
fetches go through the VPN pool.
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
from utils.bzcms import PAGE_KEY, PARAMS_SCRIPT, decrypt_params, image_urls
from utils.cbz import download_pages
from utils.custom_request import request
from utils.db import get_or_create, transactional

logger = logging.getLogger(__name__)

STATUS_MAP = {
    "连载中": BookStatus.ONGOING,
    "连载": BookStatus.ONGOING,
    "完结": BookStatus.COMPLETED,
    "已完结": BookStatus.COMPLETED,
    "全本": BookStatus.COMPLETED,
}
# Labels that terminate a metadata value when scanning the page text.
_META_STOP = r"(?:作者|标签|题材|状态|更新|简介|介绍|同类|年份|地区|开始阅读|猜你喜欢|排行榜|$)"
# Some 包子-family WAFs reject the default python-requests User-Agent.
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def _meta(text: str, label: str) -> str:
    """Read a 'label: value' (or 'label value') field from flat page text."""
    match = re.search(label + r"[：:]?\s*(.+?)(?=\s*" + _META_STOP + r")", text)
    return match.group(1).strip(" ：:·,，") if match else ""


class BaoziSite(BaseSite):
    """Shared 包子-family behaviour; subclasses set the host and path shape."""

    HOSTS: set[str] = set()
    IMAGE_DOMAINS: tuple[str, ...] = ()
    BOOK_RE: re.Pattern = re.compile(r"()")
    CHAPTER_RE: re.Pattern = re.compile(r"()")
    BOOK_SEGMENT = ""
    TITLE_SELECTOR = ""
    COVER_SELECTOR = ""
    # Pages are WAF-blocked on direct connections; the pool reaches them.
    direct = False

    @staticmethod
    def _fetch_soup(url: str, *, referer: str | None = None,
                    attempts: int = 3, timeout: float = 15) -> BeautifulSoup | None:
        """GET a page through the VPN pool, retrying intermittent blocks."""
        headers = {"User-Agent": BROWSER_UA}
        if referer:
            headers["Referer"] = referer
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                sleep(2 * (attempt - 1))
            response = request(url, timeout=timeout, direct=False, headers=headers)
            if response is None:
                continue
            try:
                if response.status_code == 200:
                    return BeautifulSoup(response.content, "lxml")
                status = response.status_code
            finally:
                response.close()
            logger.warning("Retrying %s (attempt %d of %d, HTTP %s)", url, attempt + 1, attempts, status)
        return None

    @staticmethod
    def _params_blob(soup) -> str | None:
        return next(
            (match[1] for script in soup.select("script:not([src])")
             if (match := PARAMS_SCRIPT.search(script.string or ""))),
            None,
        )

    @transactional
    def process_book(self, book_url: str, session: Session) -> None:
        parsed = urlsplit(book_url)
        if parsed.scheme != "https" or parsed.netloc not in self.HOSTS:
            logger.warning("Unexpected %s book URL: %s", self.name, book_url)
            return
        match = self.BOOK_RE.fullmatch(parsed.path)
        if match is None:
            logger.warning("Unexpected %s book URL: %s", self.name, book_url)
            return
        book_url = urljoin(self.url, f"/{self.BOOK_SEGMENT}/{match[1]}")

        soup = self._fetch_soup(book_url)
        title_el = soup.select_one(self.TITLE_SELECTOR) if soup else None
        if title_el is None or not title_el.get_text(strip=True):
            logger.warning("Book title missing for %s", book_url)
            return
        title = title_el.get_text(strip=True)

        cover_el = soup.select_one(self.COVER_SELECTOR)
        cover_src = (cover_el.get("data-original") or cover_el.get("src")) if cover_el else ""
        cover_url = urljoin(book_url, cover_src) if cover_src else ""

        text = soup.get_text(" ", strip=True)
        description = _meta(text, "简介") or _meta(text, "介绍")
        author_name = _meta(text, "作者")
        status_text = _meta(text, "状态")
        tags_text = _meta(text, "标签") or _meta(text, "题材")
        status = next((mapped for word, mapped in STATUS_MAP.items() if word in status_text),
                      BookStatus.UNKNOWN)

        chapters = []
        seen = set()
        book_id = match[1]
        for link in soup.select("a[href]"):
            name = link.get_text(" ", strip=True)
            if not name or name == "开始阅读" or "j-read" in (link.get("class") or []):
                continue
            parsed = urlsplit(urljoin(self.url, link["href"]))
            if parsed.scheme != "https" or parsed.netloc not in self.HOSTS:
                continue
            chapter = self.CHAPTER_RE.fullmatch(parsed.path)
            if chapter is None or chapter.group(1) != book_id:
                continue
            chapter_url = urljoin(self.url, parsed.path)
            if chapter_url not in seen:
                seen.add(chapter_url)
                chapters.append((int(chapter.group(2)), chapter_url, name))
        if not chapters:
            logger.warning("Chapter list missing for %s", book_url)
            return
        # The page order is not reading order; the URL's chapter index is.
        chapters.sort(key=lambda item: item[0])
        chapters = [(chapter_url, name) for _, chapter_url, name in chapters]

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
        tag_names = [t for t in re.split(r"[·,，\s]+", tags_text) if t]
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

    @classmethod
    def download_chapter(cls, chapter_url: str, path: Path, on_progress=None) -> str:
        source = urlsplit(chapter_url)
        if (
            source.scheme not in {"http", "https"}
            or source.hostname not in cls.HOSTS
            or not cls.CHAPTER_RE.fullmatch(source.path)
        ):
            raise ValueError(f"Unexpected {cls.name} chapter URL")

        soup = cls._fetch_soup(chapter_url, referer=cls.url, attempts=3)
        if soup is None:
            raise ValueError(f"{cls.name} chapter page unreachable")
        blob = cls._params_blob(soup)
        if blob is None:
            raise ValueError(f"{cls.name} chapter image list missing")
        payload = decrypt_params(blob, chapter_url, cls.HOSTS, PAGE_KEY)
        urls = image_urls(payload, chapter_url, cls.IMAGE_DOMAINS)

        # The image CDN is reachable without the pool; pages were already
        # fetched through it above.
        download_pages(urls, path, cls.name, on_progress, direct=True)
        logger.debug("Chapter %s cached (%d pages)", chapter_url, len(urls))
        return str(payload.get("chapter_title", ""))


class Nicemh(BaoziSite):
    name = "NICEMH"
    url = "https://www.nicemh.com/"
    language = Language.CHINESE
    chapter_suffix = ".cbz"
    HOSTS = {"www.nicemh.com", "nicemh.com"}
    IMAGE_DOMAINS = ("bzcdn.net", "nicemh.com")
    BOOK_SEGMENT = "manhua"
    BOOK_RE = re.compile(r"/manhua/([A-Za-z0-9]+)/?")
    CHAPTER_RE = re.compile(r"/manhua/([A-Za-z0-9]+)/(\d+)\.html")
    TITLE_SELECTOR = ".comic-name"
    COVER_SELECTOR = "img.comic-thumb"


class Doubaomanhua(BaoziSite):
    name = "DOUBAOMANHUA"
    url = "https://doubaomanhua.com/"
    language = Language.CHINESE
    chapter_suffix = ".cbz"
    HOSTS = {"doubaomanhua.com", "www.doubaomanhua.com"}
    IMAGE_DOMAINS = ("bzcdn.net", "doubaomanhua.com")
    BOOK_SEGMENT = "detail"
    BOOK_RE = re.compile(r"/detail/([A-Za-z0-9]+)/?")
    CHAPTER_RE = re.compile(r"/detail/([A-Za-z0-9]+)/(\d+)\.html")
    TITLE_SELECTOR = "div.comic-info h3 a"
    COVER_SELECTOR = "img.lazy"
import json
import logging
import re
from base64 import b64decode
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from sqlalchemy import select
from sqlalchemy.orm import Session
from tqdm import tqdm

from models import Author, Book, BookStatus, BookType, Chapter, Language, Tag
from sites.base_site import BaseSite
from utils.cbz import image_suffix
from utils.checkpoint import load_checkpoint, save_checkpoint
from utils.custom_request import request, request_soup
from utils.db import get_or_create, transactional

logger = logging.getLogger(__name__)

BOOK_PATH = re.compile(r"/comic/([A-Za-z0-9]+)/?")
CHAPTER_PATH = re.compile(r"/chapter/([A-Za-z0-9]+)/?")
SITE_HOSTS = {"www.pigmh.com", "m.pigmh.com"}

# Chapter pages embed the image list in an inline script:
#   var config = {index_url: '/'}, params = '<blob>', comic_state = '1'
# The blob is a JS string with \u002b and \/ escapes; unescaped it is Base64 of
# an IV (16 bytes) followed by AES-128-CBC ciphertext (PKCS7 padded). The key is
# hardcoded in the site's obfuscated static/js/cms-2.0.1.min.js.
PARAMS_SCRIPT = re.compile(r"""params\s*=\s*'((?:\\.|[^'\\])*)'""")
PAGE_KEY=b"5V&RoR%Jf@pJPydF"
IMAGE_DOMAINS = ("bzcdn.net", "baozimh.com", "baozimhcn.com", "pigmh.com")

status_map = {
    "连载中": BookStatus.ONGOING,
    "连载": BookStatus.ONGOING,
    "完结": BookStatus.COMPLETED,
    "已完结": BookStatus.COMPLETED,
}


class Pigmh(BaseSite):
    name = "PIGMH"
    url = "https://www.pigmh.com/"
    language = Language.CHINESE
    chapter_suffix = ".cbz"
    # The site is reachable directly; the VPN pool is degraded on this host,
    # and every page fetch already goes direct — the health check should
    # exercise the same route the downloads use.
    direct = True

    @classmethod
    def _site_path(cls, href: str, pattern: re.Pattern[str]) -> re.Match[str] | None:
        parsed = urlsplit(urljoin(cls.url, href))
        if parsed.scheme == "https" and parsed.netloc in SITE_HOSTS:
            return pattern.fullmatch(parsed.path)
        return None

    def _comic_links(self, soup) -> list[str]:
        links = []
        for link in soup.select("main a[href]"):
            if match := self._site_path(link["href"], BOOK_PATH):
                links.append(urljoin(self.url, f"/comic/{match[1]}"))
        return list(dict.fromkeys(links))

    def _page_soup(self, url: str, timeout: float = 10, attempts: int = 3):
        """Fetch a page directly with retries.

        The site is reachable without the VPN pool, which is unreliable on this
        host, and it rejects request bursts — so go direct and back off on
        failures. Returns an empty soup when every attempt fails.
        """
        soup = request_soup(url, timeout=timeout, direct=True)
        for attempt in range(2, attempts + 1):
            if soup.select_one("main") is not None:
                return soup
            logger.warning("Retrying %s (attempt %d of %d)", url, attempt, attempts)
            sleep(2 * (attempt - 1))
            soup = request_soup(url, timeout=timeout, direct=True)
        return soup

    def new(self) -> list[str]:
        soup = self._page_soup(urljoin(self.url, "update"), timeout=10)
        return self._comic_links(soup)

    def search(self, title: str) -> list[str]:
        soup = request_soup(urljoin(self.url, "search"), params={"q": title}, timeout=10)
        return self._comic_links(soup)

    def catalog(self) -> list[str]:
        soup = self._page_soup(urljoin(self.url, "category"), timeout=10)
        pages = set()
        for link in soup.select('a[href*="/category/page/"]'):
            match = re.fullmatch(r"/category/page/(\d+)", urlsplit(link["href"]).path)
            if match:
                pages.add(int(match[1]))
        last_page = max(pages, default=1)

        links = []
        failed = []
        for page in range(1, last_page + 1):
            page_url = urljoin(self.url, "category") if page == 1 else urljoin(self.url, f"category/page/{page}")
            page_soup = self._page_soup(page_url, timeout=10)
            if page_soup.select_one("main") is None:
                failed.append(page_url)
                continue
            links.extend(self._comic_links(page_soup))
        if failed:
            raise RuntimeError(
                f"PIGMH catalog crawl incomplete: {len(failed)} of {last_page} category pages "
                "are blocked; retry later — caching a partial list would silently miss books"
            )
        return list(dict.fromkeys(links))

    @transactional
    def process_book(self, book_url: str, session: Session) -> None:
        match = self._site_path(book_url, BOOK_PATH)
        if match is None:
            logger.warning("Unexpected PIGMH book URL: %s", book_url)
            return
        book_url = urljoin(self.url, f"/comic/{match[1]}")
        soup = self._page_soup(book_url, timeout=10)

        title = soup.select_one("main h1")
        cover = soup.select_one("main figure img")
        if title is None or not title.get_text(strip=True):
            logger.warning("Book title missing for %s", book_url)
            return
        # Some books ship without a cover image; the UI falls back to a placeholder.
        cover_src = cover.get("src") if cover is not None else ""
        cover_url = urljoin(book_url, cover_src) if cover_src else ""

        chapters = []
        seen = set()
        grid = soup.select_one("#chapter-grid")
        if grid is not None:
            ordered_links = grid.select("a[href]")
        else:
            # Books without a full chapter grid list their chapters in the
            # "latest chapters" section, newest first — reverse to reading order.
            section = next(
                (candidate for candidate in soup.select("main section")
                 if any(heading.get_text(strip=True) == "最新章节" for heading in candidate.select("h2"))),
                None,
            )
            ordered_links = list(reversed(section.select("a[href]"))) if section is not None else []
        for link in ordered_links:
            chapter = self._site_path(link["href"], CHAPTER_PATH)
            name = link.get_text(" ", strip=True)
            if chapter and name:
                chapter_url = urljoin(self.url, chapter[0])
                if chapter_url not in seen:
                    seen.add(chapter_url)
                    chapters.append((chapter_url, name))
        if not chapters:
            logger.warning("Chapter list missing for %s", book_url)
            return

        description = ""
        if description_el := soup.select_one("main p.line-clamp-4"):
            description = re.sub(
                r"\[\+展开\]|\[-折叠\]", "",
                description_el.get_text("\n", strip=True),
            )

        author_name = ""
        tag_names = []
        status = BookStatus.UNKNOWN
        for row in soup.select("main .grid p"):
            label_el = row.select_one("strong")
            if label_el is None:
                continue
            label = label_el.get_text(strip=True)
            value = row.get_text(" ", strip=True).removeprefix(label).lstrip(":： ").strip()
            if label.startswith("作者"):
                author_name = value
            elif label.startswith("题材"):
                tag_names = [tag.get_text(strip=True) for tag in row.select("a")]
            elif label.startswith("状态"):
                status = status_map.get(value, BookStatus.UNKNOWN)

        book = get_or_create(
            session,
            Book,
            defaults={
                "title": title.get_text(strip=True),
                "description": description,
                "cover_url": cover_url,
                "language": self.language,
                "type": BookType.MANHUA,
                "status": status,
                "id_site": self.id_site,
                "chapters_count": len(chapters),
            },
            url=book_url,
        )
        book.title = title.get_text(strip=True)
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
    def _unescape_js(blob: str) -> str:
        """Resolve JS string escapes (\\uXXXX, \\/, \\\\, \\n...) left to right."""
        simple = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "/": "/", "\\": "\\"}

        def replace(match: re.Match[str]) -> str:
            sequence = match[1]
            if sequence[0] == "u":
                return chr(int(sequence[1:], 16))
            return simple.get(sequence, sequence)

        return re.sub(r"\\(u[0-9a-fA-F]{4}|.)", replace, blob)

    @staticmethod
    def _decrypt_params(blob: str, chapter_url: str) -> dict:
        try:
            unescaped = Pigmh._unescape_js(blob)
            raw = b64decode(unescaped, validate=True)
            cipher = AES.new(PAGE_KEY, AES.MODE_CBC, raw[:16])
            payload = json.loads(unpad(cipher.decrypt(raw[16:]), AES.block_size))
        except Exception as exc:
            raise ValueError("Cannot decrypt PIGMH chapter image list") from exc
        if not isinstance(payload, dict):
            raise ValueError("Unexpected PIGMH chapter payload")
        if payload.get("host") not in SITE_HOSTS:
            raise ValueError("Unexpected PIGMH chapter payload host")
        if urlsplit(str(payload.get("chapter_url", ""))).path != urlsplit(chapter_url).path:
            raise ValueError("PIGMH chapter payload does not match the chapter")
        return payload

    @staticmethod
    def _image_urls(payload: dict, chapter_url: str) -> list[str]:
        urls = []
        for href in payload.get("chapter_images") or []:
            if not isinstance(href, str) or not href.strip():
                raise ValueError("PIGMH chapter image URL missing")
            url = urlsplit(urljoin(chapter_url, href))
            host = url.hostname or ""
            if url.scheme != "https" or not any(
                host == domain or host.endswith("." + domain) for domain in IMAGE_DOMAINS
            ):
                raise ValueError("Unexpected PIGMH chapter image host")
            urls.append(url.geturl())
        if not urls:
            raise ValueError("PIGMH chapter image list is empty")
        return urls

    @staticmethod
    def download_chapter(chapter_url: str, path: Path) -> str:
        source = urlsplit(chapter_url)
        if (
            source.scheme not in {"http", "https"}
            or source.hostname not in SITE_HOSTS
            or not CHAPTER_PATH.fullmatch(source.path)
        ):
            raise ValueError("Unexpected PIGMH chapter URL")

        payload = None
        last_error: Exception = ValueError("PIGMH chapter image list missing")
        for attempt in range(3):
            if attempt:
                sleep(2 * attempt)
            soup = request_soup(chapter_url, timeout=10, direct=True)
            blob = next(
                (
                    match[1]
                    for script in soup.select("script:not([src])")
                    if (match := PARAMS_SCRIPT.search(script.string or ""))
                ),
                None,
            )
            if blob is None:
                last_error = ValueError("PIGMH chapter image list missing")
                continue
            try:
                payload = Pigmh._decrypt_params(blob, chapter_url)
                break
            except ValueError as exc:
                last_error = exc
        if payload is None:
            raise last_error
        urls = Pigmh._image_urls(payload, chapter_url)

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
                        raise ValueError(f"Could not download PIGMH page {number}{detail}")
                    suffix = image_suffix(image)
                    if suffix is None:
                        raise ValueError(f"Invalid image for PIGMH page {number}")
                    archive.writestr(f"{number:05d}{suffix}", image)
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)
        logger.debug("Chapter %s cached (%d pages)", chapter_url, len(urls))
        return str(payload.get("chapter_title", ""))

    def process_catalog(self) -> None:
        path = Path("tmp/pigmh_catalog.json")
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                links = json.load(f)
        else:
            links = self.catalog()

        # A blocked crawl must not cache an empty link list.
        if not links:
            raise RuntimeError(
                "PIGMH catalog is empty — the site blocks the crawl or the structure changed; "
                "delete tmp/pigmh_catalog.json and retry"
            )
        if not path.exists():
            with open(path, "w", encoding="utf-8") as f:
                json.dump(links, f)

        state = load_checkpoint("pigmh", 0)
        for i in tqdm(range(state, len(links)), desc="Processing catalog"):
            try:
                self.process_book(links[i])
            except Exception as e:
                e.add_note(f"Failed to process book: {links[i]}")
                raise
            save_checkpoint("pigmh", i + 1)
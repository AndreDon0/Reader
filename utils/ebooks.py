"""Text-only imports. EPUB resources are read in spine order, never extracted or served."""

import posixpath
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from lxml import etree, html

MAX_BYTES = 32 * 1024 * 1024
MAX_CHAPTERS = 10000
_LINES = re.compile(r"[^\r\n\u2028\u2029]+")
_HEADING = re.compile(
    r"^(?:第\s*[\d零〇百千一二三四五六七八九十兩两]+\s*[章回節节卷話话]|"
    r"(?:chapter|part|book|глава|часть|chapitre|kapitel|cap[ií]tulo)\s+(?:\d+|[ivxlcdm]+)\b|"
    r"(?:제\s*)?\d+\s*[장화]).{0,95}$", re.I
)


def _decode(data, encoding):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if encoding != "auto":
        return data.decode(encoding)
    for codec in ("utf-8-sig", "gb18030", "big5"):
        try:
            return data.decode(codec)
        except UnicodeDecodeError:
            continue
    raise ValueError("Choose the TXT encoding and try again.")


def _lines(text):
    for match in _LINES.finditer(text):
        if line := match[0].strip():
            yield line


def _sections(lines, title="", *, headings=False, size=80000):
    """Keep normal paragraphs together and bound the DOM even for one-line books."""
    paragraphs, length = [], 0
    for line in lines:
        if headings and _HEADING.match(line):
            if paragraphs:
                yield title or "Introduction", "\n".join(paragraphs)
                title, paragraphs, length = "", [], 0
            if title and len(title) + len(line) > 490:
                paragraphs.append(title)
                length += len(title)
                title = ""
            title = title + " · " + line if title else line
            continue
        for start in range(0, len(line), size):
            part = line[start:start + size]
            if paragraphs and (length + len(part) > size or len(paragraphs) >= 1000):
                yield title, "\n".join(paragraphs)
                title, paragraphs, length = "", [], 0
            paragraphs.append(part)
            length += len(part)
    if paragraphs:
        yield title, "\n".join(paragraphs)
    elif title:
        yield "", title


def _txt(data, encoding):
    text = _decode(data, encoding)
    if "\x00" in text:
        raise ValueError("This file is not plain text.")
    headings = any(map(_HEADING.match, _lines(text)))
    return _sections(_lines(text), headings=headings, size=80000 if headings else 6000)


def _extend(chapters, sections):
    for chapter in sections:
        if len(chapters) >= MAX_CHAPTERS:
            raise ValueError("The book has more than 10,000 chapters.")
        chapters.append(chapter)


def _epub(data):
    with ZipFile(BytesIO(data)) as archive:
        remaining = MAX_BYTES * 2

        def read(name):
            nonlocal remaining
            info = archive.getinfo(name)
            if info.file_size > min(remaining, 6 * 1024 * 1024) or info.flag_bits & 1:
                raise ValueError("This EPUB is encrypted or too large to import.")
            remaining -= info.file_size
            return archive.read(info)

        def xml(name):
            return etree.fromstring(read(name), parser=etree.XMLParser(
                resolve_entities=False, no_network=True, load_dtd=False,
            ))

        container = xml("META-INF/container.xml")
        path = container.find(".//{*}rootfile").get("full-path")
        package = xml(path)
        title = package.findtext(".//{*}metadata/{*}title") or ""
        manifest = {
            item.get("id"): item.get("href") for item in package.findall(".//{*}manifest/{*}item")
            if item.get("media-type") in ("application/xhtml+xml", "text/html")
            and "nav" not in item.get("properties", "").split()
        }
        chapters = []
        seen = set()
        for ref in package.findall(".//{*}spine/{*}itemref"):
            href = manifest.get(ref.get("idref"))
            if not href or ref.get("linear") == "no":
                continue
            name = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(urlsplit(href).path)))
            if name in seen:
                continue
            seen.add(name)
            doc = html.document_fromstring(read(name), parser=html.HTMLParser(encoding="utf-8", no_network=True))
            for node in doc.xpath("//script|//style|//nav|//noscript|//rt|//rp|//svg|//iframe"):
                node.drop_tree()
            for br in doc.iter("br"):
                br.tail = "\n" + (br.tail or "")
            body = doc.find("body")
            if body is None:
                continue
            headers = body.xpath(".//h1|.//h2|.//h3")
            heading = headers[0].text_content().strip() if headers else ""
            for node in body.iter("p", "div", "li", "section", "blockquote", "h1", "h2", "h3", "h4"):
                node.tail = "\n" + (node.tail or "")
            text = body.text_content().strip()
            if not text:
                continue
            if heading and text.split("\n", 1)[0].strip() == heading:
                text = text[len(heading):].strip()
            _extend(chapters, _sections(_lines(text), heading or doc.findtext(".//title") or ""))
        return title, chapters


def read_book(filename: str, data: bytes, encoding="auto"):
    if not 0 < len(data) <= MAX_BYTES:
        raise ValueError("Choose a nonempty book up to 32 MB.")
    suffix = Path(filename).suffix.lower()
    try:
        if suffix == ".epub":
            title, chapters = _epub(data)
        elif suffix == ".txt":
            title, chapters = "", []
            _extend(chapters, _txt(data, encoding))
        else:
            raise ValueError("Choose an EPUB or TXT file.")
    except (BadZipFile, ZlibError, KeyError, AttributeError, TypeError, UnicodeError, etree.LxmlError,
            RuntimeError, EOFError) as error:
        raise ValueError("The book could not be decoded. Check the file format and encoding.") from error
    if not chapters or len(chapters) > MAX_CHAPTERS:
        raise ValueError("The book must have between 1 and 10,000 readable chapters.")
    title = title.strip() or Path(filename).stem.replace("\x00", "").strip() or "Untitled"
    return title[:500], [(name.strip()[:500] or f"Part {i}", text)
                        for i, (name, text) in enumerate(chapters, 1)]

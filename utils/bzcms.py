r"""Shared machinery for the 包子漫画-family CMS used by PIGMH and KAIXINMAN.

Chapter pages embed the image list in an inline script:
  var config = {index_url: '/'}, params = '<blob>', comic_state = '1'
The blob is a JS string with \u002b and \/ escapes; unescaped it is Base64 of
an IV (16 bytes) followed by AES-128-CBC ciphertext (PKCS7 padded). The key is
hardcoded in the site's obfuscated static/js/cms-2.0.1.min.js.
"""

import json
import re
from base64 import b64decode
from urllib.parse import urljoin, urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

PARAMS_SCRIPT = re.compile(r"""params\s*=\s*'((?:\\.|[^'\\])*)'""")
PAGE_KEY=b"5V&RoR%Jf@pJPydF"

def unescape_js(blob: str) -> str:
    """Resolve JS string escapes (\\uXXXX, \\/, \\\\, \\n...) left to right."""
    simple = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "/": "/", "\\": "\\"}

    def replace(match: re.Match[str]) -> str:
        sequence = match[1]
        if sequence[0] == "u":
            return chr(int(sequence[1:], 16))
        return simple.get(sequence, sequence)

    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)", replace, blob)


def decrypt_params(blob: str, chapter_url: str, hosts: set[str], key: bytes) -> dict:
    """Decrypt a chapter page's image list.

    The payload must belong to the chapter and to one of the site's hosts, so
    a blocked or swapped page cannot pass as a valid image list.
    """
    try:
        unescaped = unescape_js(blob)
        raw = b64decode(unescaped, validate=True)
        cipher = AES.new(key, AES.MODE_CBC, raw[:16])
        payload = json.loads(unpad(cipher.decrypt(raw[16:]), AES.block_size))
    except Exception as exc:
        raise ValueError("Cannot decrypt the chapter image list") from exc
    if not isinstance(payload, dict):
        raise ValueError("Unexpected chapter payload")
    if payload.get("host") not in hosts:
        raise ValueError("Unexpected chapter payload host")
    if urlsplit(str(payload.get("chapter_url", ""))).path != urlsplit(chapter_url).path:
        raise ValueError("Chapter payload does not match the chapter")
    return payload


def image_urls(payload: dict, chapter_url: str, domains: tuple[str, ...]) -> list[str]:
    """Validated HTTPS image URLs of a chapter payload."""
    urls = []
    for href in payload.get("chapter_images") or []:
        if not isinstance(href, str) or not href.strip():
            raise ValueError("Chapter image URL missing")
        url = urlsplit(urljoin(chapter_url, href))
        host = url.hostname or ""
        if url.scheme != "https" or not any(
            host == domain or host.endswith("." + domain) for domain in domains
        ):
            raise ValueError("Unexpected chapter image host")
        urls.append(url.geturl())
    if not urls:
        raise ValueError("Chapter image list is empty")
    return urls
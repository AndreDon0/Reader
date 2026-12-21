"""Load-time probes: how long each part of each site takes to answer.

Every part is fetched once through the route the source uses in production,
the wall time is recorded, and a table is printed in the terminal summary
after the run. A part that is unreachable or exceeds MAX_LOAD_SECONDS fails;
the numbers themselves are the report. Pages the site blocks (PIGMH's WAF)
are recorded with their status instead of failing the run.
"""

import time
from urllib.parse import quote, urljoin

import pytest
from curl_cffi import requests as cffi_requests

from conftest import first_chapter, record_timing, site_for, smallest_book
from sites.kaixinman import Kaixinman
from sites.novgo import Novgo
from sites.pigmh import Pigmh, PARAMS_SCRIPT
from sites.registry import SITE_CLASSES
from sites.uukan import Uukan
from utils.custom_request import request, request_soup

# Whether each source fetches pages directly or through the VPN pool in production.
PRODUCTION_DIRECT = {"NOVGO": False, "PIGMH": True, "UUKAN": True, "KAIXINMAN": True}
MAX_LOAD_SECONDS = 30


def timed_fetch(url: str, direct: bool, site=None, **kwargs) -> tuple[float, int | None]:
    started = time.monotonic()
    impersonate = getattr(site, "IMPERSONATE", None)
    if impersonate:
        # The source fetches pages through curl_cffi browser impersonation.
        try:
            response = cffi_requests.get(url, impersonate=impersonate, timeout=20, **kwargs)
        except Exception:
            response = None
    else:
        response = request(url, timeout=20, direct=direct, **kwargs)
    elapsed = time.monotonic() - started
    if response is None:
        return elapsed, None
    status = response.status_code
    response.close()
    return elapsed, status


def search_target(site, title: str) -> tuple[str, dict]:
    if isinstance(site, Novgo):
        return urljoin(site.url, "search"), {"params": {"keyword": title}}
    if isinstance(site, Pigmh):
        return urljoin(site.url, "search"), {"params": {"q": title}}
    if isinstance(site, Kaixinman):
        return urljoin(site.url, "search"), {"params": {"q": title}}
    if isinstance(site, Uukan):
        return f"{site.url}search/{quote(title)}.html", {}
    raise AssertionError(f"no search target for {site.name}")


def pigmh_first_image(chapter_url: str, direct: bool) -> str | None:
    """First image URL of a chapter, through the site's own decryption."""
    soup = request_soup(chapter_url, timeout=15, direct=direct)
    blob = next(
        (
            match[1]
            for script in soup.select("script:not([src])")
            if (match := PARAMS_SCRIPT.search(script.string or ""))
        ),
        None,
    )
    if blob is None:
        return None
    payload = Pigmh._decrypt_params(blob, chapter_url)
    return Pigmh._image_urls(payload, chapter_url)[0]


@pytest.mark.parametrize("site_class", SITE_CLASSES, ids=lambda cls: cls.name)
@pytest.mark.live
def test_load_times(site_class):
    site = site_for(site_class)
    direct = PRODUCTION_DIRECT[site_class.name]

    def record(part: str, url: str, **kwargs):
        elapsed, status = timed_fetch(url, direct, site, **kwargs)
        record_timing(site_class.name, part, elapsed, status)
        assert status is not None, f"{site_class.name} {part} is unreachable"
        assert elapsed < MAX_LOAD_SECONDS, f"{site_class.name} {part} took {elapsed:.1f}s"

    record("landing", site.url)
    if site_class is Pigmh:
        record("feed", urljoin(site.url, "update"))

    book = smallest_book(site)
    assert book is not None, f"no book in the database for {site_class.name}"

    search_url, kwargs = search_target(site, book["title"])
    record("search", search_url, **kwargs)
    record("book", book["url"])

    chapter_url = first_chapter(site, book["url"])
    assert chapter_url is not None, "smallest book has no chapters"
    record("chapter", chapter_url)

    if site_class is Pigmh:
        image_url = pigmh_first_image(chapter_url, direct)
        if image_url is None:
            record_timing(site_class.name, "image", 0.0, "blocked")
        else:
            record("image", image_url)

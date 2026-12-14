"""Image formats and staged chapter archives for the comic cache and the browser reader."""

from collections.abc import Callable
from pathlib import Path
from shutil import rmtree
from tempfile import NamedTemporaryFile
from time import sleep
from zipfile import ZipFile

from utils.custom_request import request

IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
}


def image_suffix(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return ".avif"
    return None


def download_pages(urls: list[str], path: Path, site_name: str,
                   on_progress: Callable[[int, int], None] | None = None,
                   direct: bool = True) -> None:
    """Fetch chapter pages one by one, then pack them into the archive at `path`.

    Pages land on disk in a staging directory first — `path.with_suffix(".partial")`,
    the same name sites.downloads.staging_dir() derives — so the reader can open
    pages while the rest of the chapter is still downloading. `path` itself only
    appears once every page has arrived.

    Set direct=False to fetch the images through the VPN pool — some image CDNs
    (guazicdn, kkwebtoon) refuse direct connections from this host.
    """
    staging = path.with_suffix(".partial")
    rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        for number, url in enumerate(urls, start=1):
            image, status = None, None
            for attempt in range(3):
                if attempt:
                    sleep(2 * attempt)
                response = request(url, timeout=20, direct=direct)
                if response is None:
                    continue
                with response:
                    status = response.status_code
                    if status == 200:
                        image = response.content
                if image is not None or status not in (403, 429, 500, 502, 503, 504):
                    break
            if image is None:
                detail = f" (HTTP {status})" if status else ""
                raise ValueError(f"Could not download {site_name} page {number}{detail}")
            suffix = image_suffix(image)
            if suffix is None:
                raise ValueError(f"Invalid image for {site_name} page {number}")
            partial = staging / f"{number:05d}{suffix}.part"
            partial.write_bytes(image)
            partial.replace(staging / f"{number:05d}{suffix}")
            if on_progress is not None:
                on_progress(number, len(urls))
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as temporary:
            tmp_path = Path(temporary.name)
        try:
            with ZipFile(tmp_path, "w") as archive:
                for member in sorted(staging.iterdir()):
                    if member.suffix.lower() in IMAGE_TYPES:
                        archive.write(member, member.name)
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)
    finally:
        rmtree(staging, ignore_errors=True)
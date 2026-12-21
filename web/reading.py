import logging
import re
from functools import lru_cache
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, case, cast, func, select, update
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH, insert
from sqlalchemy.orm import joinedload

from config import COVERS_PATH, STUDY_LIMITS
from database import SessionLocal
from models import Book, Chapter, Followed, Language, ReadChapter, user_primary_language
from sites.downloads import (
    backfill_active,
    cache_book,
    cached_chapter_ids,
    cached_file,
    can_download,
    download_chapter_job,
    download_status,
    download_statuses,
    staged_page,
    start_download,
)
from utils.cbz import IMAGE_TYPES, image_suffix
from utils.custom_request import request
from utils.translation import blocks
from web.auth import profile, same_origin, sign_in_required
from web.views import render

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/settings")
def settings(request: Request):
    with SessionLocal() as session:
        return render(request, "settings", reader=profile(request, session))


class ReadingPreferences(BaseModel):
    account: UUID
    paper: Literal["paper", "sand", "night"]
    face: Literal["serif", "sans"]
    size: int = Field(ge=15, le=36)
    leading: float = Field(ge=1.4, le=2.4)
    width: int = Field(ge=500, le=1100, multiple_of=20)
    tap: bool
    stamp: int = Field(ge=0, le=9_007_199_254_740_991)


@router.post("/settings/reading", status_code=204)
def save_preferences(request: Request, preferences: Annotated[ReadingPreferences, Form()]):
    if not same_origin(request):
        raise HTTPException(403)
    with SessionLocal.begin() as session:
        user = profile(request, session, lock=True)
        if not user:
            raise HTTPException(401)
        if user.id_user != preferences.account:
            raise HTTPException(403)
        if (user.reading_preferences or {}).get("stamp", 0) <= preferences.stamp:
            user.reading_preferences = preferences.model_dump(exclude={"account"})
    return Response(status_code=204)


def get_book(session, book_id, *, lock=False):
    book = session.get(Book, book_id, with_for_update=lock)
    if not book:
        raise HTTPException(404, "Book unavailable")
    return book


def get_chapter(session, book_id, chapter_id):
    chapter = session.scalar(
        select(Chapter).options(joinedload(Chapter.book).joinedload(Book.site))
        .where(Chapter.id_book == book_id, Chapter.id_chapter == chapter_id)
    )
    if not chapter:
        raise HTTPException(404, "Chapter unavailable")
    return chapter


@router.get("/books/{book_id}/contents")
def contents(book_id: int):
    with SessionLocal() as session:
        rows = session.execute(
            select(Chapter.id_chapter, Chapter.number, Chapter.name)
            .where(Chapter.id_book == book_id).order_by(Chapter.number)
        )
        return JSONResponse([list(row) for row in rows])


def archive_pages(archive):
    return sorted(
        (member for member in archive.infolist()
         if not member.is_dir() and any(member.filename.lower().endswith(ext) for ext in IMAGE_TYPES)),
        key=lambda member: [int(part) if index % 2 else part.lower()
                            for index, part in enumerate(re.split(r"(\d+)", member.filename))],
    )


def book_downloads(session, book, visible):
    rows = session.execute(select(Chapter.id_book, Chapter.id_chapter, Chapter.file_path)
                           .where(Chapter.id_book == book.id_book)).all()
    ready = cached_chapter_ids(rows, book.id_site, book.id_book)
    visible = set(visible).intersection(row.id_chapter for row in rows)
    return {"enabled": book.download_new, "active": backfill_active(book.id_site, book.id_book),
            "stored": len(ready), "total": len(rows), "ready": sorted(visible & ready),
            "jobs": download_statuses(visible - ready)}


@router.get("/books/{book_id}/download-status")
def book_download_status(book_id: int, visible: Annotated[list[int] | None, Query(max_length=80)] = None):
    with SessionLocal() as session:
        return book_downloads(session, get_book(session, book_id), visible or ())


@router.get("/books/{book_id}")
def book_page(request: Request, book_id: int, order: Literal["asc", "desc"] = "asc",
              page: int = Query(1, ge=1, le=1_000_000), q: str = Query("", max_length=100)):
    page_size = 80
    q = q.strip()
    with SessionLocal() as session:
        book = get_book(session, book_id)
        site = book.site
        query = select(Chapter).where(Chapter.id_book == book_id)
        start_chapter = session.scalar(query.order_by(Chapter.number).limit(1))
        if q:
            match = Chapter.name.icontains(q, autoescape=True)
            if q.isdecimal() and len(q) <= 9:
                match |= Chapter.number == int(q)
            query = query.where(match)
        number = Chapter.number.desc() if order == "desc" else Chapter.number
        chapters = session.scalars(query.order_by(number).offset((page - 1) * page_size).limit(page_size + 1)).all()
        has_next = len(chapters) > page_size
        chapters = chapters[:page_size]
        user = profile(request, session)
        saved = session.get(Followed, (user.id_user, book_id)) if user else None
        library_status = saved.status if saved else None
        continue_chapter, continue_progress = None, 0
        if user and start_chapter:
            continue_chapter, continue_progress = session.execute(
                select(Chapter, ReadChapter.stopped_at)
                .join(ReadChapter, ReadChapter.id_chapter == Chapter.id_chapter)
                .where(Chapter.id_book == book_id, ReadChapter.id_user == user.id_user)
                .order_by(ReadChapter.read_at.desc())
                .limit(1)
            ).first() or (None, 0)
        downloads = None
        if user and (can_download(site) or book.download_new):
            downloads = book_downloads(session, book, [chapter.id_chapter for chapter in chapters])
            total, downloaded = downloads["total"], downloads["ready"]
        else:
            total = session.scalar(select(func.count()).select_from(Chapter).where(Chapter.id_book == book_id))
            downloaded = {chapter.id_chapter for chapter in chapters if cached_file(chapter, site.id_site)}
    return render(request, "book", book=book, site=site, chapters=chapters, order=order,
                  downloaded=downloaded, can_download=can_download(site), signed_in=user is not None,
                  library_status=library_status, start_chapter=start_chapter,
                  continue_chapter=continue_chapter, continue_progress=continue_progress,
                  downloads=downloads, page=page, has_next=has_next,
                  query=q, total=total)


@router.post("/books/{book_id}/download")
def book_download(request: Request, background: BackgroundTasks, book_id: int,
                  enabled: bool = Form(), order: Literal["asc", "desc"] = Form("asc")):
    if not same_origin(request):
        raise HTTPException(403)
    with SessionLocal.begin() as session:
        if not profile(request, session):
            return sign_in_required(request, target=f"/books/{book_id}")
        book = get_book(session, book_id, lock=True)
        if enabled and not can_download(book.site):
            raise HTTPException(409, "Downloads are unavailable for this source")
        book.download_new = enabled
    if enabled:
        background.add_task(cache_book, book_id)
    if request.headers.get("accept") == "application/json":
        return JSONResponse({"enabled": enabled}, status_code=202 if enabled else 200)
    return RedirectResponse(f"/books/{book_id}?order={order}", status_code=303)


@router.post("/books/{book_id}/chapters/{chapter_id}/download")
def chapter_download(request: Request, background: BackgroundTasks, book_id: int, chapter_id: int,
                     order: Literal["asc", "desc"] = Form("asc")):
    if not same_origin(request):
        raise HTTPException(403)
    started = False
    with SessionLocal() as session:
        if not profile(request, session):
            return sign_in_required(request, target=f"/books/{book_id}")
        chapter = get_chapter(session, book_id, chapter_id)
        site = chapter.book.site
        if cached_file(chapter, site.id_site) is None:
            if not can_download(site):
                raise HTTPException(409, "Downloads are unavailable for this source")
            started = start_download(chapter_id)
    if started:
        background.add_task(download_chapter_job, chapter_id)
    if request.headers.get("accept") == "application/json":
        return JSONResponse({"started": started}, status_code=202 if started else 200)
    return RedirectResponse(f"/books/{book_id}?order={order}#chapter-{chapter_id}", status_code=303)


@router.get("/books/{book_id}/chapters/{chapter_id}/download-status")
def chapter_download_status(book_id: int, chapter_id: int):
    """Live progress of a background chapter download, for polling readers."""
    with SessionLocal() as session:
        chapter = get_chapter(session, book_id, chapter_id)
        site = chapter.book.site
    status = download_status(chapter_id)
    if status is None or status["state"] != "downloading":
        exists = cached_file(chapter, site.id_site) is not None
        if status and (status["state"] == "ready") == exists:
            return status
        status = {
            "state": "ready" if exists else "unknown",
            "elapsed": 0.0,
            "pages_done": 0,
            "pages_total": None,
        }
    return status


def chapter_text(path, name):
    text = path.read_text(encoding="utf-8-sig").strip()
    heading, separator, body = text.partition("\n\n")
    return body if separator and heading == name else text


@lru_cache(maxsize=128)
def page_sizes(path, modified):
    """Reserve each page's real height before lazy images load, including on reload."""
    sizes = []
    with ZipFile(path) as archive:
        for member in archive_pages(archive):
            try:
                with archive.open(member) as stream, Image.open(stream) as image:
                    swapped = "exif" in image.info and image.getexif().get(274) in (5, 6, 7, 8)
                    sizes.append(image.size[::-1] if swapped else image.size)
            except (OSError, ValueError, Image.DecompressionBombError):
                sizes.append((800, 1150))
    return sizes


def reader_view(request, session, user, book, chapter, previous, following, *,
                content="", pages=(), stopped_at=0, positions=None, downloading=False, load_seconds=None,
                personal=False):
    target = None
    if user:
        target = session.scalar(
            select(user_primary_language.c.language).where(user_primary_language.c.id_user == user.id_user)
            .order_by(user_primary_language.c.language).limit(1)
        )
    heading = chapter.name or f"Chapter {chapter.number}"
    base = f"/{'personal' if personal else 'books'}/{book.id_book}"
    config = {
        "language": book.language.value, "target": (target or Language.ENGLISH).value,
        "account": str(user.id_user) if user else "",
        "position": max(0, min(stopped_at, 1)) if isfinite(stopped_at) else 0,
        "positions": positions or {}, "base": base, "downloading": downloading, "limits": STUDY_LIMITS,
    }
    return render(request, "chapter", book=book, chapter=chapter, previous=previous, following=following,
                  pages=pages, parts=blocks(heading, content) if content else [], heading=heading,
                  personal=personal, config=config, languages=Language, load_seconds=load_seconds, reader=user)


@router.get("/books/{book_id}/chapters/{chapter_id}")
def chapter_page(request: Request, background: BackgroundTasks, book_id: int, chapter_id: int):
    with SessionLocal() as session:
        chapter = get_chapter(session, book_id, chapter_id)
        book = chapter.book
        site = book.site
        # Loading every chapter twice in two menus used to dwarf the actual novel.
        ids = select(Chapter.id_chapter).where(Chapter.id_book == book_id)
        previous, following = session.execute(select(
            ids.where(Chapter.number < chapter.number).order_by(Chapter.number.desc()).limit(1).scalar_subquery(),
            ids.where(Chapter.number > chapter.number).order_by(Chapter.number).limit(1).scalar_subquery(),
        )).one()
        path = cached_file(chapter, site.id_site)
        downloading = path is None and can_download(site)
        if downloading and start_download(chapter_id):
            background.add_task(download_chapter_job, chapter_id)
        content, pages, stopped_at, positions = "", [], 0, None
        user = profile(request, session)
        if downloading and user:
            previous_read = session.get(ReadChapter, (user.id_user, chapter_id))
            if previous_read:
                stopped_at, positions = previous_read.stopped_at, previous_read.positions
        if path:
            try:
                if path.suffix.lower() == ".cbz":
                    pages = page_sizes(path, path.stat().st_mtime_ns)
                else:
                    content = chapter_text(path, chapter.name)
            except (BadZipFile, OSError, ValueError, RuntimeError):
                logger.exception("Could not open chapter %s", chapter_id)
            if (content or pages) and user:
                seen = insert(ReadChapter).values(id_user=user.id_user, id_chapter=chapter_id)
                stopped_at, positions = session.execute(seen.on_conflict_do_update(
                    index_elements=[ReadChapter.id_user, ReadChapter.id_chapter], set_={"read_at": func.now()}
                ).returning(ReadChapter.stopped_at, ReadChapter.positions)).one()
                session.commit()
        job = download_status(chapter_id)
        return reader_view(request, session, user, book, chapter, previous, following,
                           content=content, pages=pages, stopped_at=stopped_at, positions=positions,
                           downloading=downloading, load_seconds=job["elapsed"] if path and job and job["state"] == "ready" else None)


class Progress(BaseModel):
    account: UUID | None = None
    stopped_at: float = Field(ge=0, le=1)
    mode: str = Field(default="original", pattern=r"^(original|ruby|easy-(en|zh|ja|ko|fr|de|es|ru))$")
    anchor: int | None = Field(default=None, ge=0, le=10_000_000)
    fraction: float = Field(default=0, ge=0, le=1)
    stamp: int = Field(default=0, ge=0, le=9_007_199_254_740_991)

    def save(self, session, model, *filters):
        positions = model.positions
        saved = self.model_dump(exclude={"mode", "account"})
        # Merge a single mode atomically, ignoring older beacons arriving late.
        statement = update(model).where(
            *filters, func.coalesce(cast(positions[self.mode]["stamp"].astext, BigInteger), 0) <= self.stamp
        )
        # A late update for a different mode can fill in that mode's anchor
        # without replacing the more recent progress shown on the home page.
        newer = func.jsonb_path_exists(
            positions, cast("$.*.stamp ? (@ > $stamp)", JSONPATH), cast({"stamp": self.stamp}, JSONB)
        )
        if model is ReadChapter:
            # A late pagehide from the previous chapter must not move Continue reading backwards.
            statement = statement.values(read_at=ReadChapter.read_at)
        result = session.execute(statement.values(
            stopped_at=case((newer, model.stopped_at), else_=self.stopped_at),
            positions=func.coalesce(positions, cast({}, JSONB)).op("||")(cast({self.mode: saved}, JSONB)),
        ).execution_options(synchronize_session=False))
        if not result.rowcount and not session.scalar(select(select(model).where(*filters).exists())):
            raise HTTPException(404, "Reading record unavailable")
        return Response(status_code=204)


@router.post("/books/{book_id}/chapters/{chapter_id}/progress", status_code=204)
def chapter_progress(request: Request, book_id: int, chapter_id: int, progress: Annotated[Progress, Form()]):
    if not same_origin(request):
        raise HTTPException(403)
    with SessionLocal.begin() as session:
        user = profile(request, session)
        if not user:
            raise HTTPException(401)
        if progress.account and progress.account != user.id_user:
            raise HTTPException(403, "The active account changed")
        matching_chapter = select(Chapter.id_chapter).where(
            Chapter.id_book == book_id, Chapter.id_chapter == chapter_id
        ).exists()
        return progress.save(session, ReadChapter, ReadChapter.id_user == user.id_user,
                             ReadChapter.id_chapter == chapter_id, matching_chapter)


def image_data(path, page, staged=None):
    if path and path.suffix.lower() == ".cbz":
        try:
            with ZipFile(path) as archive:
                pages = archive_pages(archive)
                if 1 <= page <= len(pages) and pages[page - 1].file_size <= 32 * 1024 * 1024:
                    data = archive.read(pages[page - 1])
                    if image_suffix(data):
                        return data
        except (BadZipFile, OSError, RuntimeError):
            logger.exception("Could not open image %s", page)
    if staged is not None:
        try:
            data = staged.read_bytes()
            if image_suffix(data):
                return data
        except OSError:
            pass
    raise HTTPException(404, "Page unavailable")


@router.get("/books/{book_id}/chapters/{chapter_id}/pages/{page}")
def chapter_image(book_id: int, chapter_id: int, page: int):
    with SessionLocal() as session:
        chapter = get_chapter(session, book_id, chapter_id)
        path = cached_file(chapter, chapter.book.id_site)
        staged = None if path else staged_page(chapter, chapter.book.id_site, page)
    data = image_data(path, page, staged)
    return Response(data, media_type=IMAGE_TYPES[image_suffix(data)],
                    headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"})


COVER_NAME = re.compile(r"\d+\.(?:jpg|jpeg|png|gif|webp|avif)")
COVER_CACHE = {"Cache-Control": "public, max-age=86400"}


@router.get("/covers/{book_id}")
def cover_image(book_id: int):
    """Serve a book cover from local storage, downloading and caching it on first use."""
    with SessionLocal() as session:
        book = session.get(Book, book_id)
        if book is None:
            raise HTTPException(404, "Book unavailable")
        cover_path, cover_url = book.cover_path, book.cover_url

    if cover_path and COVER_NAME.fullmatch(cover_path):
        path = (COVERS_PATH / cover_path).resolve()
        if path.is_relative_to(COVERS_PATH.resolve()) and path.is_file() and path.stat().st_size:
            return FileResponse(path, media_type=IMAGE_TYPES[path.suffix.lower()], headers=COVER_CACHE)
    if not cover_url:
        raise HTTPException(404, "Cover unavailable")

    response = request(cover_url, timeout=20)
    if response is None or response.status_code != 200:
        return RedirectResponse(cover_url, status_code=307)
    with response:
        data = response.content
    suffix = image_suffix(data)
    if suffix is None:
        return RedirectResponse(cover_url, status_code=307)

    relative = f"{book_id}{suffix}"
    COVERS_PATH.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=COVERS_PATH, suffix=".tmp", delete=False) as temporary:
        tmp_path = Path(temporary.name)
    try:
        tmp_path.write_bytes(data)
        tmp_path.replace(COVERS_PATH / relative)
    finally:
        tmp_path.unlink(missing_ok=True)
    with SessionLocal.begin() as session:
        book = session.get(Book, book_id)
        if book is not None:
            book.cover_path = relative
    return Response(data, media_type=IMAGE_TYPES[suffix], headers=COVER_CACHE)

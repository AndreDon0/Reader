"""Authenticated chapter-scoped translation and comic recognition."""

import json
import logging
from concurrent.futures import Future
from hashlib import sha256
from threading import Lock
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

import config
from database import SessionLocal
from models import StudyCache
from sites.downloads import cached_file
from utils.ocr import recognize
from utils.translation import (
    InvalidAnswer,
    StudyRequest,
    Unavailable,
    blocks,
    model_request,
    passage,
    translate,
)
from web.auth import profile, same_origin
from web.personal import personal_chapter
from web.reading import chapter_text, get_chapter, image_data

router = APIRouter()
logger = logging.getLogger(__name__)
_inflight: dict[str, Future] = {}
_lock = Lock()


def cached(key, generate, user_id=None, personal=None):
    """Deduplicate simultaneous taps without checking out a DB connection during inference."""
    with _lock:
        pending = _inflight.get(key)
        if pending is None:
            _inflight[key] = future = Future()
    if pending is not None:
        return pending.result()
    try:
        with SessionLocal() as session:
            hit = session.get(StudyCache, key)
            if hit is not None:
                future.set_result(hit.result)
                return hit.result
        result = generate()
        try:
            with SessionLocal.begin() as session:
                session.execute(insert(StudyCache).values(
                    key=key, result=result, id_user=user_id, personal_book=personal
                ).on_conflict_do_nothing())
        except IntegrityError as error:
            # The user or their private import can disappear during generation.
            if getattr(error.orig, "sqlstate", None) == "23503":
                raise HTTPException(404, "Reading record unavailable") from error
            raise
        future.set_result(result)
        return result
    except Exception as error:
        future.set_exception(error)
        raise
    finally:
        with _lock:
            _inflight.pop(key, None)


def check_access(request, session, response):
    if not same_origin(request):
        raise HTTPException(403, "Open the reader on this site first.")
    user = profile(request, session)
    if not user:
        raise HTTPException(401, "Sign in to use the reading tools.")
    response.headers["Cache-Control"] = "no-store"
    return user


def scan(path, page, language):
    data = image_data(path, page)
    key = sha256(f"ocr-v1:{language.value}:".encode())
    key.update(data)

    def run():
        try:
            return recognize(data, language)
        except Exception as error:
            logger.warning("Page recognition failed (%s)", type(error).__name__)
            raise HTTPException(503, "This page could not be scanned. Try again.") from error

    return cached(key.hexdigest(), run)


def study(req, user, book, chapter, parts, *, personal=None):
    try:
        data = passage(req, parts, book.title, chapter.name)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    payload = model_request(req, book.language, data)
    # A translated sentence is reusable from any tap inside it. Word answers
    # also return the position of the term in the original paragraph.
    anchor = req.start if req.mode == "word" else None
    material = ["study-v1", config.LLM_BASE_URL, str(user.id_user), str(book.id_book), anchor, payload]
    key = sha256(json.dumps(material, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    try:
        return cached(key, lambda: translate(payload, req, data, book.language), user.id_user, personal)
    except Unavailable as error:
        raise HTTPException(503, str(error), headers={"Retry-After": str(config.LLM_RETRY_AFTER)}) from error
    except InvalidAnswer as error:
        raise HTTPException(502, str(error)) from error


@router.post("/books/{book_id}/chapters/{chapter_id}/pages/{page}/bubbles")
def bubbles(request: Request, response: Response, book_id: int, chapter_id: int, page: int):
    with SessionLocal() as session:
        check_access(request, session, response)
        chapter = get_chapter(session, book_id, chapter_id)
        path = cached_file(chapter, chapter.book.id_site)
    return scan(path, page, chapter.book.language)


@router.post("/books/{book_id}/chapters/{chapter_id}/study")
def catalog_study(request: Request, response: Response, book_id: int, chapter_id: int, req: StudyRequest):
    with SessionLocal() as session:
        user = check_access(request, session, response)
        chapter = get_chapter(session, book_id, chapter_id)
        book = chapter.book
        path = cached_file(chapter, book.id_site)
    if not path:
        raise HTTPException(409, "Wait for the chapter to download.")
    if path.suffix.lower() == ".cbz":
        if not req.page:
            raise HTTPException(422, "Choose a comic page.")
        parts = [bubble["text"] for bubble in scan(path, req.page, book.language)["bubbles"]]
    else:
        if req.page:
            raise HTTPException(422, "This chapter is text.")
        parts = blocks(chapter.name or f"Chapter {chapter.number}", chapter_text(path, chapter.name))
    return study(req, user, book, chapter, parts)


@router.post("/personal/{book_id}/chapters/{number}/study")
def private_study(request: Request, response: Response, book_id: UUID, number: int, req: StudyRequest):
    with SessionLocal() as session:
        user = check_access(request, session, response)
        book, chapter = personal_chapter(session, user, book_id, number)
    if req.page:
        raise HTTPException(422, "This chapter is text.")
    return study(req, user, book, chapter, blocks(chapter.name, chapter.content), personal=book_id)

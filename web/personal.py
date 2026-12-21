"""Private EPUB/TXT books use the same chapter view and study controls as the catalog."""

from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from database import SessionLocal
from models import Language, PersonalBook, PersonalChapter
from utils.ebooks import MAX_BYTES, read_book
from web.auth import profile, same_origin, sign_in_required
from web.reading import Progress, reader_view

router = APIRouter()


def personal_book(session, user, book_id):
    book = session.scalar(select(PersonalBook).where(
        PersonalBook.id_book == book_id, PersonalBook.id_user == user.id_user
    )) if user else None
    if book is None:
        raise HTTPException(404, "Book unavailable")
    return book


def personal_chapter(session, user, book_id, number):
    book = personal_book(session, user, book_id)
    chapter = session.get(PersonalChapter, (book.id_book, number))
    if chapter is None:
        raise HTTPException(404, "Chapter unavailable")
    return book, chapter


@router.post("/personal/import")
def import_book(request: Request, book_file: UploadFile, language: Annotated[Language, Form()],
                encoding: Literal["auto", "utf-8-sig", "gb18030", "big5", "cp1251", "cp1252",
                                  "shift_jis", "euc_kr"] = Form("auto")):
    if not same_origin(request):
        raise HTTPException(403)
    with SessionLocal() as session:
        user = profile(request, session)
        if not user:
            return sign_in_required(request, "/library")
    data = book_file.file.read(MAX_BYTES + 1)
    try:
        title, chapters = read_book(book_file.filename or "", data, encoding)
    except ValueError as error:
        return RedirectResponse("/library?" + urlencode({"import_error": str(error)[:160]}), status_code=303)
    digest = sha256(data).hexdigest()
    with SessionLocal.begin() as session:
        book = session.scalar(insert(PersonalBook).values(
            id_user=user.id_user, title=title, language=language, fingerprint=digest, chapters_count=len(chapters)
        ).on_conflict_do_nothing(index_elements=["id_user", "fingerprint"]).returning(PersonalBook))
        if book is None:
            book = session.scalar(select(PersonalBook).where(
                PersonalBook.id_user == user.id_user, PersonalBook.fingerprint == digest
            ))
        else:
            session.execute(insert(PersonalChapter), [
                {"id_book": book.id_book, "number": i, "name": name, "content": text}
                for i, (name, text) in enumerate(chapters, 1)
            ])
    return RedirectResponse(f"/personal/{book.id_book}/chapters/{book.current_chapter}", status_code=303)


@router.post("/personal/{book_id}/remove")
def remove_book(request: Request, book_id: UUID, confirm: bool = Form(False)):
    if not same_origin(request) or not confirm:
        raise HTTPException(403)
    with SessionLocal.begin() as session:
        session.delete(personal_book(session, profile(request, session), book_id))
    return RedirectResponse("/library", status_code=303)


@router.get("/personal/{book_id}/contents")
def contents(request: Request, book_id: UUID):
    with SessionLocal() as session:
        personal_book(session, profile(request, session), book_id)
        rows = session.execute(select(PersonalChapter.number, PersonalChapter.name)
                               .where(PersonalChapter.id_book == book_id).order_by(PersonalChapter.number))
        return JSONResponse([[i, i, name] for i, name in rows], headers={"Cache-Control": "no-store"})


@router.get("/personal/{book_id}/chapters/{number}")
def read(request: Request, book_id: UUID, number: int):
    with SessionLocal.begin() as session:
        user = profile(request, session)
        if not user:
            return sign_in_required(request)
        book, chapter = personal_chapter(session, user, book_id, number)
        book.read_at = func.now()
        book.current_chapter = number
        return reader_view(request, session, user, book, chapter,
                           number - 1 if number > 1 else None, number + 1 if number < book.chapters_count else None,
                           content=chapter.content, stopped_at=chapter.stopped_at, positions=chapter.positions,
                           personal=True)


@router.post("/personal/{book_id}/chapters/{number}/progress", status_code=204)
def save_progress(request: Request, book_id: UUID, number: int, progress: Annotated[Progress, Form()]):
    if not same_origin(request):
        raise HTTPException(403)
    with SessionLocal.begin() as session:
        personal_book(session, profile(request, session), book_id)
        return progress.save(session, PersonalChapter, PersonalChapter.id_book == book_id,
                             PersonalChapter.number == number)

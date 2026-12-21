"""Page-load probes: how long each page of the web app takes to answer.

Every page is requested through TestClient — the same app the deployed
service runs — after one untimed warm-up pass, so the numbers measure the
steady state (compiled templates, warm connection pool), not first-hit costs.
The wall time is recorded and printed as a table after the run; every page
must answer in under MAX_PAGE_SECONDS.

History, library and account need a session: a throwaway account is
registered through the app's own /register flow, seeded with one followed
book and one read chapter so the pages render with real rows, and removed
after the run. The chapter page is probed only when a chapter is already
cached — an uncached chapter downloads inline and would measure the source
site, not the app.
"""

import time
from datetime import datetime, timedelta
from secrets import token_hex

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from conftest import record_timing
from database import SessionLocal
from main import app
from models import Book, Chapter, Followed, FollowedStatus, ReadChapter, User
from sites.downloads import cached_file
from web.views import TZ

# The user-facing budget: every page must answer within one second.
MAX_PAGE_SECONDS = 1.0
pytestmark = pytest.mark.db
SOURCE = "WEB"


def smallest_book() -> tuple[int, int | None]:
    """The smallest book with chapters, and its first chapter."""
    with SessionLocal() as session:
        book = session.scalar(
            select(Book)
            .where(Book.chapters_count > 0)
            .order_by(Book.chapters_count.asc(), Book.id_book)
            .limit(1)
        )
        if book is None:
            pytest.skip("no books in the database")
        chapter_id = session.scalar(
            select(Chapter.id_chapter)
            .where(Chapter.id_book == book.id_book)
            .order_by(Chapter.number.asc())
            .limit(1)
        )
        return book.id_book, chapter_id


def cached_chapter() -> tuple[int, int] | None:
    """Book and chapter the reader serves from cache, without downloading."""
    with SessionLocal() as session:
        chapters = session.scalars(
            select(Chapter).where(Chapter.file_path.is_not(None)).limit(10)
        ).all()
        for chapter in chapters:
            if cached_file(chapter, chapter.book.id_site):
                return chapter.id_book, chapter.id_chapter
    return None


def probe_book() -> tuple[int, int | None]:
    """Book to probe: the cached chapter's book when there is one, else the smallest."""
    chapter = cached_chapter()
    return chapter or smallest_book()


def load(client, path: str, part: str):
    """Request a page, record its wall time, and hold it under the budget."""
    started = time.perf_counter()
    response = client.get(path)
    elapsed = time.perf_counter() - started
    record_timing(SOURCE, part, elapsed, response.status_code)
    assert response.status_code == 200, f"{path}: expected 200, got {response.status_code}"
    assert elapsed < MAX_PAGE_SECONDS, f"{path} took {elapsed:.2f}s, budget is {MAX_PAGE_SECONDS}s"
    return response


@pytest.fixture(scope="module")
def client():
    """Signed-out client, warmed once so timings measure the steady state."""
    client = TestClient(app)
    book_id, _ = probe_book()
    for path in ("/", "/catalog", "/search?q=a", "/login", "/register", f"/books/{book_id}"):
        client.get(path)
    return client


@pytest.fixture(scope="module")
def signed_client():
    """Signed-in client on a throwaway account, removed after the run."""
    client = TestClient(app)
    username = f"loadtest-{token_hex(6)}"
    password = f"load-test-{token_hex(10)}"
    registered = client.post("/register", data={
        "username": username, "password": password,
        "confirm_password": password, "next": "/account",
    })
    assert registered.status_code == 200, "could not register the throwaway account"

    book_id, chapter_id = probe_book()
    with SessionLocal.begin() as session:
        user = session.scalar(select(User).where(User.username == username))
        session.add(Followed(id_user=user.id_user, id_book=book_id, status=FollowedStatus.READING))
        if chapter_id is not None:
            session.add(ReadChapter(id_user=user.id_user, id_chapter=chapter_id,
                                    read_at=datetime.now(TZ) - timedelta(hours=1)))
    try:
        for path in ("/", "/history", "/library", "/account"):
            client.get(path)
        yield client
    finally:
        with SessionLocal.begin() as session:
            user = session.scalar(select(User).where(User.username == username))
            if user is not None:
                session.execute(delete(ReadChapter).where(ReadChapter.id_user == user.id_user))
                session.execute(delete(Followed).where(Followed.id_user == user.id_user))
                session.delete(user)


def test_anonymous_pages(client):
    book_id, _ = probe_book()
    load(client, "/", "main")
    load(client, "/catalog", "catalog")
    load(client, "/search?q=a", "search")
    load(client, "/login", "login")
    load(client, "/register", "register")
    load(client, f"/books/{book_id}", "book")


def test_chapter_page(client):
    chapter = cached_chapter()
    if chapter is None:
        pytest.skip("no chapter is cached; an uncached chapter page downloads from the source")
    book_id, chapter_id = chapter
    load(client, f"/books/{book_id}/chapters/{chapter_id}", "chapter")


def test_signed_in_pages(signed_client):
    load(signed_client, "/", "main(auth)")
    history = load(signed_client, "/history", "history")
    assert "activity-heading" in history.text, "/history did not render signed in"
    library = load(signed_client, "/library", "library")
    assert "My Library" in library.text, "/library did not render signed in"
    account = load(signed_client, "/account", "account")
    assert "account-name" in account.text, "/account did not render signed in"
"""Integration checks on a migrated development database, rolled back after each test."""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from secrets import token_hex
from threading import Event
from uuid import UUID
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

import config
from create_user import create_user
from database import SessionLocal, engine
from main import app
from models import (
    Book,
    BookRelease,
    BookType,
    Chapter,
    Language,
    ReaderSession,
    Site,
    StudyCache,
)
from sites import downloads
from web import auth, study
from web.auth import SESSION_COOKIE

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads, "FILES_PATH", tmp_path)
    with engine.connect() as conn:
        transaction = conn.begin()
        monkeypatch.setitem(SessionLocal.kw, "bind", conn)
        monkeypatch.setitem(SessionLocal.kw, "join_transaction_mode", "create_savepoint")
        try:
            yield
        finally:
            transaction.rollback()


def account():
    client = TestClient(app)
    credentials = {"username": "demo-" + token_hex(6), "password": "test-password"}
    create_user(**credentials)
    login = client.post("/login", data=credentials, follow_redirects=False)
    assert login.status_code == 303
    assert "Max-Age=2592000" in login.headers["set-cookie"]
    assert client.cookies.get(SESSION_COOKIE)
    return client


def test_provisioning_does_not_replace_an_existing_password():
    username = "demo-" + token_hex(6)
    create_user(username, "original-password")
    with pytest.raises(ValueError, match="already in use"):
        create_user(username, "replacement-password")
    client = TestClient(app, base_url="https://reader.example.com")
    login = client.post("/login", data={"username": username, "password": "original-password"},
                        headers={"Origin": "https://reader.example.com"}, follow_redirects=False)
    assert login.status_code == 303
    assert "Secure" in login.headers["set-cookie"]


def test_device_sessions_expire_and_revoke_independently(monkeypatch):
    monkeypatch.setattr(auth, "SESSION_SECRET", "")
    first = account()
    user = first.get("/account").context["user"]
    token = first.cookies[SESSION_COOKIE]
    with SessionLocal() as session:
        login = session.get(ReaderSession, auth.token_hash(token))
        assert login.id_user == user.id_user and login.token_hash != token
        assert timedelta(days=29) < login.expires_at - datetime.now(UTC) <= timedelta(days=30)

    second = TestClient(app)
    credentials = {"username": user.username, "password": "test-password"}
    assert second.post("/login", data=credentials, follow_redirects=False).status_code == 303
    assert second.cookies[SESSION_COOKIE] != token
    assert first.post("/logout", follow_redirects=False).status_code == 303
    first.cookies.set(SESSION_COOKIE, token)
    assert first.get("/account", follow_redirects=False).status_code == 303
    assert second.get("/account", follow_redirects=False).status_code == 200
    with SessionLocal.begin() as session:
        login = session.get(ReaderSession, auth.token_hash(second.cookies[SESSION_COOKIE]))
        login.expires_at = datetime.now(UTC) - timedelta(seconds=5)
    assert second.get("/account", follow_redirects=False).status_code == 303
    assert second.get("/catalog", follow_redirects=False).status_code == 303
    assert second.post("/books/1/download", data={"enabled": "true"}).status_code == 401


def test_password_change_invalidates_old_sessions_and_signed_cookies(monkeypatch):
    monkeypatch.setattr(auth, "SESSION_SECRET", token_hex(32))
    client = account()
    user = client.get("/account").context["user"]
    other, legacy = TestClient(app), TestClient(app)
    other.cookies.set(SESSION_COOKIE, client.cookies[SESSION_COOKIE])
    payload = f"{user.id_user.hex}.{int(auth.time()) + 600}.{token_hex(8)}"
    legacy.cookies.set(SESSION_COOKIE, payload + "." + auth.token_hash(f"{payload}.{user.password_hash}"))
    assert legacy.get("/account", follow_redirects=False).status_code == 200
    response = client.post("/account/password", data={
        "current_password": "test-password", "new_password": "changed-password",
    })
    assert "Password changed." in response.text
    for old in (other, legacy):
        assert old.get("/account", follow_redirects=False).status_code == 303
    assert client.get("/account", follow_redirects=False).status_code == 200
    client.post("/account/delete", data={"current_password": "changed-password", "confirm_delete": "true"})
    with SessionLocal() as session:
        assert not session.scalar(select(ReaderSession).where(ReaderSession.id_user == user.id_user))


def test_reading_settings_sync_only_for_the_current_account(book):
    client, other = account(), account()
    url = "/settings/reading"
    user = client.get("/settings").context["reader"]
    settings = {"paper": "night", "face": "sans", "size": 24, "leading": 1.6, "width": 800, "tap": False, "stamp": 50}
    body = dict(settings, account=str(user.id_user))
    assert TestClient(app).post(url, data=body).status_code == 401
    assert other.post(url, data=body).status_code == 403
    assert client.post(url, data=body, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert client.post(url, data=dict(body, size=1)).status_code == 422
    assert client.post(url, data=body).status_code == 204
    assert client.post(url, data=dict(body, paper="sand", stamp=10)).status_code == 204
    assert client.get(f"/books/{book[0]}/chapters/{book[1]}").context["reader"].reading_preferences == settings
    assert other.get("/settings").context["reader"].reading_preferences is None


@pytest.fixture
def book(tmp_path):
    slug = token_hex(5)
    with SessionLocal.begin() as session:
        site = Site(name=slug, url=f"https://{slug}.invalid/")
        novel = Book(title=slug, description="", url=site.url + "book", id_site=0, site=site, cover_url="",
                     language=Language.CHINESE, type=BookType.NOVEL, chapters_count=2)
        session.add(novel)
        session.flush()
        for number in [1, 2]:
            filename = f"{number}.txt"
            (tmp_path / filename).write_text("标题\n\n明天去书店吧！\n好，下午见。", encoding="utf-8")
            session.add(Chapter(book=novel, name="标题", number=number, url=site.url + str(number), file_path=filename))
        session.flush()
        return novel.id_book, novel.chapters[0].id_chapter


def test_sign_in_returns_to_requested_chapter(book):
    client = TestClient(app)
    target = f"/books/{book[0]}/chapters/{book[1]}?mode=original"
    form = client.get(target)
    assert form.url.path == "/login" and form.context["target"] == target
    credentials = {"username": "demo-" + token_hex(6), "password": "test-password"}
    create_user(**credentials)
    page = client.post("/login", data={**credentials, "next": form.context["target"]})
    assert str(page.url) == "http://testserver" + target
    assert "明天去书店吧" in page.text
    assert page.headers["cache-control"] == "no-store"
    assert client.get("/register").status_code == 404
    assert client.post("/register").status_code == 405
    client.post("/logout")
    assert client.get(target).url.path == "/login"


def test_latest_release_tracks_changes_and_deletes(book):
    book_id, chapter_id = book
    with SessionLocal.begin() as session:
        def latest():
            session.flush()
            return session.scalar(select(BookRelease.number).where(BookRelease.id_book == book_id))
        assert latest() == 2  # Discovered together, higher number wins.
        first = session.get(Chapter, chapter_id)
        first.published_on = datetime(2099, 1, 1, tzinfo=UTC)
        assert latest() == 1
        first.name, first.file_path = "Edited", "edited.txt"
        assert latest() == 1
        session.delete(first)
        assert latest() == 2
        session.delete(session.get(Book, book_id))
        assert latest() is None


def test_release_cursor_breaks_ties_and_preserves_personal_shelf(book):
    with SessionLocal.begin() as session:
        site = session.get(Book, book[0]).site
        ids = []
        for i in range(15):
            title = Book(title=f"Release {i}", site=site, cover_url="", url=f"{site.url}book/{i}",
                         description="", language=Language.SPANISH, chapters_count=1)
            session.add(Chapter(book=title, name="Latest", number=1, url=f"{site.url}chapter/{i}",
                                published_on=datetime(2199, 1, 1, tzinfo=UTC)))
            session.flush()
            ids.append(title.id_book)
    client = account()
    for index, status in enumerate(("reading", "dropped")):
        assert client.post(f"/library/{ids[index]}", data={"status": status}, follow_redirects=False).status_code == 303
    home = client.get("/").context
    assert [row[0].id_book for row in home["books"]] == ids[:12]
    assert [row[0].id_book for row in home["shelf"]] == ids[:1]
    more = client.get(home["next_page"], headers={"HX-Request": "true"}).context
    assert [row[0].id_book for row in more["books"][:3]] == ids[12:]
    assert more["shelf"] == [] and more["resume"] is None
    assert client.get("/?before_book=1").status_code == 400


def test_chrome_icon_includes_common_sizes():
    client = TestClient(app)
    icon = client.get("/favicon.ico")
    assert icon.headers["content-type"] == "image/x-icon"
    with Image.open(BytesIO(icon.content)) as image:
        assert image.ico.sizes() == {(16, 16), (32, 32), (48, 48)}
    client = account()
    for path in ("/", "/settings"):
        page = client.get(path).text
        assert 'href="/favicon.ico"' in page and 'href="/static/reader.svg"' in page


def test_chapter_progress_is_per_mode_and_ignores_stale_beacons(book):
    client = account()
    base = f"/books/{book[0]}/chapters/{book[1]}"
    assert client.get(base).status_code == 200
    old_account = account().get("/account").context["user"].id_user
    assert client.post(base + "/progress", data={"stopped_at": .9, "account": str(old_account)}).status_code == 403
    response = client.post(base + "/progress", data={"stopped_at": .67, "anchor": 2, "fraction": .5, "stamp": 230})
    assert response.status_code == 204
    assert client.post(base + "/progress", data={"stopped_at": .12, "stamp": 200}).status_code == 204
    assert client.post(base + "/progress", data={"mode": "easy-ru", "stopped_at": .4, "stamp": 240}).status_code == 204
    assert client.post(base + "/progress", data={"mode": "ruby", "stopped_at": .7, "stamp": 220}).status_code == 204
    config = client.get(base).context["config"]
    assert config["positions"]["original"] == {"stopped_at": .67, "anchor": 2, "fraction": .5, "stamp": 230}
    assert config["positions"]["easy-ru"]["stopped_at"] == .4
    assert config["positions"]["ruby"]["stopped_at"] == .7
    assert config["position"] == .4
    assert client.post(base + "/progress", data={"stopped_at": 1.01}).status_code == 422
    assert client.post(base + "/progress", data={"stopped_at": .5, "mode": "bogus"}).status_code == 422
    assert account().get(base).context["config"]["positions"] == {}
    assert client.get("/").context["resume"].href == base


def test_download_status_shows_files_available_on_this_server(book, tmp_path):
    book_id, chapter_id = book
    client = account()
    status = f"/books/{book_id}/download-status"
    paused = client.get(status).json()
    assert paused["stored"] == 2 and not paused["enabled"]
    with SessionLocal.begin() as session:
        session.get(Book, book_id).download_new = True
    response = client.get(status, params={"visible": [chapter_id, -1]})
    assert response.json() == {"stored": 2, "total": 2, "ready": [chapter_id], "enabled": True,
                               "active": False, "jobs": {}}
    (tmp_path / "1.txt").unlink()
    result = client.get(status, params={"visible": [chapter_id]}).json()
    assert result["stored"] == 1 and not result["ready"]
    assert client.get(status, params={"visible": list(range(81))}).status_code == 422
    try:
        downloads.start_download(chapter_id)
        downloads.report_progress(chapter_id, 3, 10)
        assert not client.get(status, params={"visible": [-1]}).json()["jobs"]
        job = client.get(status, params={"visible": [chapter_id]}).json()["jobs"][str(chapter_id)]
        assert job["pages_done"] == 3 and job["pages_total"] == 10
        downloads.finish_download(chapter_id, failed=True)
        assert client.get(status, params={"visible": [chapter_id]}).json()["jobs"][str(chapter_id)]["state"] == "failed"
    finally:
        downloads._DOWNLOADS.pop(chapter_id, None)


def test_chapter_study_auth_context_cache_and_retry(book, monkeypatch):
    client = account()
    base = f"/books/{book[0]}/chapters/{book[1]}"
    url = base + "/study"
    req = {"mode": "sentence", "index": 1, "start": 2, "target": "en"}
    assert TestClient(app).post(url, json=req).status_code == 401
    assert client.post(url, json=req, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert client.post(url, json={**req, "index": 10}).status_code == 422
    assert client.post(url, json={**req, "text": "Other source"}).status_code == 422
    assert client.post("/account/languages", data={"primary": "ru"}).status_code == 200
    assert client.get(base).context["config"]["target"] == "ru"
    calls = []

    def translate(payload, req, data, source):
        calls.append(req.target.value)
        assert source == Language.CHINESE
        assert data["source"] == ["明天去书店吧！"]
        assert data["after"] == "好，下午见。"
        if len(calls) == 1:
            raise study.Unavailable("Busy")
        return {"source": data["source"][0], "reading": "Míngtiān", "translation": "Tomorrow"}

    monkeypatch.setattr(study, "translate", translate)
    assert client.post(url, json=req).status_code == 503
    assert client.post(url, json=req).json()["translation"] == "Tomorrow"
    assert client.post(url, json={**req, "start": 4}).json()["translation"] == "Tomorrow"
    assert client.post(url, json={**req, "target": "ru"}).status_code == 200
    assert account().post(url, json=req).status_code == 200
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://changed.invalid/v1")
    assert client.post(url, json=req).status_code == 200
    assert calls == ["en", "en", "ru", "en", "en"]


def test_two_simultaneous_taps_generate_one_answer(monkeypatch):
    started, joined = Event(), Event()
    key = token_hex(32)
    calls = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout=3)

    def generate():
        calls.append(True)
        started.set()
        assert joined.wait(3)
        return {"answer": "A shared result"}

    monkeypatch.setattr(study, "Future", ObservedFuture)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(study.cached, key, generate)
        assert started.wait(3)
        second = pool.submit(study.cached, key, generate)
        assert first.result() == second.result() == study.cached(key, generate)
    assert len(calls) == 1
    assert key not in study._inflight


def test_private_import_isolation_deduplication_and_deletion(monkeypatch):
    owner, stranger = account(), account()
    title = token_hex(7)
    def upload():
        return owner.post("/personal/import", data={"language": "zh"}, files={
            "book_file": (title + ".txt", "第一章 马路\n再见！\n第二章 午后\n书店刚开门。".encode())
        }, follow_redirects=False).headers["location"]

    first = upload()
    base = first.rsplit("/chapters/", 1)[0]
    second = base + "/chapters/2"
    assert owner.get(second).status_code == 200
    assert upload() == second
    assert owner.get("/").context["resume"].href == second
    assert title in owner.get("/library").text and title not in stranger.get("/library").text
    assert not owner.get("/search", params={"q": title}).context["books"]
    assert stranger.get(first).status_code == stranger.get(base + "/contents").status_code == 404
    assert stranger.post(first + "/progress", data={"stopped_at": .4}).status_code == 404
    req = {"mode": "easy", "index": 1, "target": "en"}
    assert stranger.post(first + "/study", json=req).status_code == 404
    monkeypatch.setattr(study, "translate", lambda *args: {"translations": ["Goodbye!"]})
    assert owner.post(first + "/study", json=req).status_code == 200
    assert owner.post(second + "/progress", data={"stopped_at": .3}).status_code == 204
    assert owner.get(second).context["config"]["position"] == .3
    assert owner.post(base + "/remove").status_code == 403
    assert stranger.post(base + "/remove", data={"confirm": "true"}).status_code == 404
    assert owner.post(base + "/remove", data={"confirm": "true"}).status_code == 200
    assert owner.get(first).status_code == 404
    with SessionLocal() as session:
        assert not session.scalar(select(StudyCache).where(StudyCache.personal_book == UUID(base.split("/")[-1])))


def test_comic_layout_recognition_and_context(book, tmp_path, monkeypatch):
    client = account()
    base = f"/books/{book[0]}/chapters/{book[1]}"
    sample = Image.new("RGB", (580, 320), "white")
    draw = ImageDraw.Draw(sample)
    draw.text((50, 50), "Hello there", fill="black", font=ImageFont.load_default(size=38))
    draw.text((140, 230), "Good morning", fill="black", font=ImageFont.load_default(size=38))
    png = BytesIO()
    sample.save(png, "PNG")
    with ZipFile(tmp_path / "chapter.cbz", "w") as archive:
        archive.writestr("10.png", png.getvalue())
        archive.writestr("2.png", png.getvalue())
    with SessionLocal.begin() as session:
        session.get(Chapter, book[1]).file_path = "chapter.cbz"
        session.get(Book, book[0]).language = Language.ENGLISH
    assert client.get(base).context["pages"] == [(580, 320), (580, 320)]
    assert client.get(base + "/pages/1").content == png.getvalue()
    assert client.post(base + "/pages/3/bubbles").status_code == 404
    bubbles = client.post(base + "/pages/1/bubbles").json()["bubbles"]
    assert "hello" in bubbles[0]["text"].lower()
    assert 0 < bubbles[0]["lines"][0]["w"] < 1

    def translate(payload, req, data, source):
        assert data["source"] == [bubbles[0]["text"]] and data["format"] == "comic dialogue"
        assert data["after"] == bubbles[1]["text"]
        return {"translation": "Доброе утро!"}

    monkeypatch.setattr(study, "translate", translate)
    response = client.post(base + "/study", json={"page": 1, "index": 0, "mode": "sentence", "target": "ru"})
    assert response.status_code == 200

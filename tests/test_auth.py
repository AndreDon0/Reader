import pytest
from fastapi.testclient import TestClient

from main import app


def test_sign_in_page_is_the_only_public_page():
    client = TestClient(app)
    login = client.get("/")
    assert login.status_code == 200 and login.url.path == "/login"
    assert login.context["target"] == "/"
    assert 'action="/login"' in login.text
    assert "/register" not in login.text and "Create an account" not in login.text
    assert "/catalog" not in login.text and "/search" not in login.text
    for path in ("/favicon.ico", "/static/reader.svg", "/static/css/style.css"):
        assert client.get(path, follow_redirects=False).status_code == 200


@pytest.mark.parametrize("path", [
    "/catalog", "/search?q=books", "/library", "/settings", "/history", "/account", "/register",
    "/books/1", "/books/1/contents", "/books/1/download-status", "/covers/1",
    "/books/1/chapters/2", "/books/1/chapters/2/pages/1", "/books/1/chapters/2/download-status",
    "/personal/invalid/chapters/1", "/docs", "/openapi.json", "/static/reader.js", "/unknown",
])
def test_signed_out_requests_redirect_before_loading_content(path):
    client = TestClient(app, follow_redirects=False)
    client.cookies.set("reader_session", "invalid")
    response = client.get(path)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?")


@pytest.mark.parametrize("path", [
    "/register", "/personal/import", "/books/1/download", "/books/1/chapters/2/download",
    "/books/1/chapters/2/study", "/books/1/chapters/2/pages/1/bubbles",
])
def test_signed_out_posts_stop_before_form_validation(path):
    client = TestClient(app, follow_redirects=False)
    response = client.post(path)
    assert response.status_code == 401
    assert "set-cookie" not in response.headers


def test_signed_out_browser_form_redirects_to_login():
    client = TestClient(app)
    response = client.post("/books/1/download", headers={"Sec-Fetch-Mode": "navigate"})
    assert response.url.path == "/login"
    assert response.history[0].status_code == 303

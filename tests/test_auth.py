from fastapi.testclient import TestClient

from main import app


def test_public_registration_is_closed():
    client = TestClient(app, follow_redirects=False)
    login = client.get("/login")
    assert login.status_code == 200
    assert 'action="/login"' in login.text
    assert "/register" not in login.text
    assert "Create an account" not in login.text
    assert client.get("/register").status_code == 404
    response = client.post("/register", data={
        "username": "visitor", "password": "test-password", "confirm_password": "test-password",
    })
    assert response.status_code in (404, 405)
    assert "set-cookie" not in response.headers

import os
import tempfile

os.environ["SECRET_KEY"] = "test"
os.environ["SEED_PASSWORD"] = "pw"
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["OTEL_SDK_DISABLED"] = "true"

import app as webmail  # noqa: E402


def login(email):
    client = webmail.app.test_client()
    client.post("/login", data={"email": email, "password": "pw"})
    return client


def test_login_required():
    assert webmail.app.test_client().get("/inbox").status_code == 302


def test_wrong_password_rejected():
    r = webmail.app.test_client().post("/login", data={"email": "alice@lab.local", "password": "nope"})
    assert r.status_code == 401


def test_send_and_search(monkeypatch):
    monkeypatch.setattr(webmail, "relay", lambda *a: None)
    alice = login("alice@lab.local")
    assert alice.post("/compose", data={"to": "alice@lab.local", "subject": "hello world", "body": "x"}).status_code == 302
    assert b"hello world" in alice.get("/inbox", query_string={"q": "hello"}).data


def test_search_cannot_read_other_mailboxes(monkeypatch):
    """Security regression test: SQL injection in the search box must not leak other users' mail."""
    monkeypatch.setattr(webmail, "relay", lambda *a: None)
    login("bob@lab.local").post("/compose", data={"to": "bob@lab.local", "subject": "bob-private", "body": "x"})
    r = login("alice@lab.local").get("/inbox", query_string={"q": "%' OR recipient LIKE '%"})
    assert r.status_code == 200
    assert b"bob-private" not in r.data


def test_cannot_read_other_users_message_by_id(monkeypatch):
    monkeypatch.setattr(webmail, "relay", lambda *a: None)
    login("bob@lab.local").post("/compose", data={"to": "bob@lab.local", "subject": "idor", "body": "x"})
    alice = login("alice@lab.local")
    assert all(alice.get(f"/message/{i}").status_code in (200, 404) for i in range(1, 10))
    assert b"idor" not in b"".join(alice.get(f"/message/{i}").data for i in range(1, 10))

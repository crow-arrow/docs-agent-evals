import ast
import os
import sqlite3
import time
from pathlib import Path

import pytest
from docs_agent_hub import agents as agents_module
from docs_agent_hub import app, cli
from docs_agent_hub.session import COOKIE, MAX_WRONG, Session
from fastapi.testclient import TestClient

from docs_agent.chat import manage
from docs_agent.chat.app import create_app as create_agent
from tests.helpers import FakeClient
from tests.test_config import MINIMAL, project

PASSWORD = "a long password"
TOKEN = "t" * 32
ADDRESS = "http://agent:8000"


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name in (app.FIRST_AGENT_VARIABLE, app.FIRST_CHAT_VARIABLE, app.HEADER_VARIABLE):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv(app.PASSWORD_VARIABLE, PASSWORD)
    monkeypatch.setenv(app.TOKEN_VARIABLE, TOKEN)


@pytest.fixture
def agent(tmp_path, monkeypatch):
    """A real agent that the hub reaches without a network."""
    (tmp_path / "agent").mkdir()
    web = TestClient(create_agent(project(tmp_path / "agent", MINIMAL), FakeClient()), ADDRESS)

    def request(method, address, **options):
        if not address.startswith(ADDRESS):
            raise agents_module.httpx2.ConnectError("no such host")
        options.pop("timeout")
        return web.request(method, address, **options)

    monkeypatch.setattr(agents_module.httpx2, "request", request)
    return web


def start(tmp_path, signed_in=True):
    web = TestClient(
        app.create_app(tmp_path), "http://localhost", headers={"Sec-Fetch-Site": "same-origin"}
    )
    if signed_in:
        assert web.post("/api/login", json={"password": PASSWORD}).status_code == 200
    return web


def add(web, address=ADDRESS, token=TOKEN, **more):
    body = {"name": "Docs", "address": address, "token": token, **more}
    return web.post("/api/agents", json=body)


def test_the_hub_manages_an_agent(tmp_path, agent):
    web = start(tmp_path)
    added = add(web, chat="https://chat.example.com/").json()
    assert added == {
        "id": added["id"],
        "name": "Docs",
        "address": ADDRESS,
        "chat": "https://chat.example.com",
    }
    path = f"/api/agents/{added['id']}"
    upload = web.post(f"{path}/files", files={"file": ("b.md", b"# B")})
    assert upload.json() == {"name": "uploads/b.md"}
    state = web.get(f"{path}/state").json()
    assert [item["name"] for item in state["documents"]] == ["a.md", "uploads/b.md"]
    wrong = web.post(f"{path}/files", files={"file": ("b.exe", b"x")})
    assert (wrong.status_code, wrong.json()) == (400, {"error": "type"})
    assert web.delete(f"{path}/files", params={"name": "uploads/b.md"}).status_code == 200
    gone = web.delete(f"{path}/files", params={"name": "uploads/b.md"})
    assert (gone.status_code, gone.json()) == (404, {"error": "not_found"})
    bad = web.put(f"{path}/website", json={"address": "file:///etc/passwd"})
    assert (bad.status_code, bad.json()) == (400, {"error": "address"})
    assert web.post(f"{path}/refresh").status_code == 200

    assert web.delete(path).status_code == 200
    assert web.get("/api/agents").json() == {"agents": []}
    assert web.get(f"{path}/state").status_code == 404


def test_a_token_is_shown_once_and_is_kept(tmp_path):
    web = start(tmp_path)
    added = add(web, token="").json()
    assert len(added["token"]) >= manage.SHORTEST_TOKEN == app.SHORTEST_TOKEN
    assert added["token"] not in web.get("/api/agents").text
    assert agents_module.Agents(str(tmp_path / agents_module.FILE_NAME)).all()[0].token
    assert (tmp_path / agents_module.FILE_NAME).stat().st_mode & 0o077 == 0


def test_a_failure_of_an_agent_is_explained(tmp_path, agent, monkeypatch):
    web = start(tmp_path)
    wrong = add(web, token="x" * 32).json()["id"]
    away = add(web, address="https://away.example.com").json()["id"]
    other = add(web, address=f"{ADDRESS}/other").json()["id"]
    for agent_id, reason in ((wrong, "token"), (away, "unreachable"), (other, "no_agent")):
        response = web.get(f"/api/agents/{agent_id}/state")
        assert (response.status_code, response.json()) == (502, {"error": reason})


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"address": "agent:8000"}, "agent_address"),
        ({"address": "file:///etc/passwd"}, "agent_address"),
        ({"address": "https://user@agent"}, "agent_address"),
        ({"chat": "javascript:alert(1)"}, "agent_address"),
        ({"token": "short"}, "short_token"),
        ({"name": " "}, "invalid"),
    ],
)
def test_a_mistake_in_a_new_agent_is_explained(tmp_path, change, reason):
    response = add(start(tmp_path), **change)
    assert (response.status_code, response.json()) == (400, {"error": reason})


def test_an_address_is_in_the_list_once(tmp_path):
    web = start(tmp_path)
    assert add(web).status_code == 200
    assert add(web, address=f"{ADDRESS}/").json() == {"error": "known"}


def test_every_action_needs_the_sign_in_and_the_own_page(tmp_path):
    web = start(tmp_path, signed_in=False)
    actions = [
        ("GET", "agents"),
        ("POST", "agents"),
        ("DELETE", "agents/1"),
        ("GET", "agents/1/state"),
        ("POST", "agents/1/files"),
        ("DELETE", "agents/1/files?name=a"),
        ("PUT", "agents/1/website"),
        ("POST", "agents/1/refresh"),
    ]
    for method, path in actions:
        assert web.request(method, f"/api/{path}").status_code == 401
    web.cookies.set(COOKIE, f"{int(time.time()) + 999}.{'0' * 64}")
    assert web.get("/api/agents").status_code == 401
    web.cookies.clear()
    web.post("/api/login", json={"password": PASSWORD})
    assert web.get("/api/agents").status_code == 200
    for method, path in actions:
        response = web.request(method, f"/api/{path}", headers={"Sec-Fetch-Site": "cross-site"})
        assert response.status_code == 403
    web.post("/api/logout")
    assert web.get("/api/agents").status_code == 401


def test_the_cookie_is_protected_and_ends_with_the_password(tmp_path, monkeypatch):
    web = start(tmp_path, signed_in=False)
    body = {"password": PASSWORD}
    cookie = web.post("/api/login", json=body).headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Secure" not in cookie
    public = web.post("http://hub.example.com/api/login", json=body)
    assert "Secure" in public.headers["set-cookie"]

    value = cookie.partition("=")[2].partition(";")[0]
    key = agents_module.Agents(str(tmp_path / agents_module.FILE_NAME)).key()
    assert Session(PASSWORD, key).is_valid(value)
    assert not Session("another password", key).is_valid(value)
    assert not Session(PASSWORD, key).is_valid("")


def test_many_wrong_passwords_block_the_address(tmp_path, monkeypatch):
    monkeypatch.setenv(app.HEADER_VARIABLE, "x-forwarded-for")
    web = start(tmp_path, signed_in=False)

    def login(password, ip):
        headers = {"x-forwarded-for": f"1.1.1.1, {ip}"}
        return web.post("/api/login", json={"password": password}, headers=headers).status_code

    assert {login("wrong", "8.8.8.8") for _ in range(MAX_WRONG)} == {403}
    assert login(PASSWORD, "8.8.8.8") == 429
    assert login(PASSWORD, "9.9.9.9") == 200


@pytest.mark.parametrize("password", ["", "short"])
def test_the_hub_does_not_start_without_a_good_password(tmp_path, monkeypatch, password):
    monkeypatch.setenv(app.PASSWORD_VARIABLE, password)
    with pytest.raises(SystemExit, match="at least 12"):
        start(tmp_path)


def test_an_agent_from_the_environment_is_in_the_list(tmp_path, monkeypatch, agent):
    monkeypatch.setenv(app.FIRST_AGENT_VARIABLE, ADDRESS)
    monkeypatch.setenv(app.FIRST_CHAT_VARIABLE, "http://localhost:8000")
    for _ in range(2):
        web = start(tmp_path)
    (found,) = web.get("/api/agents").json()["agents"]
    assert found["chat"] == "http://localhost:8000"
    assert web.get(f"/api/agents/{found['id']}/state").status_code == 200

    monkeypatch.setenv(app.TOKEN_VARIABLE, "")
    with pytest.raises(SystemExit, match=app.TOKEN_VARIABLE):
        start(tmp_path)


def test_the_list_can_be_in_postgres(tmp_path, monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    import psycopg

    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute("DROP TABLE IF EXISTS docs_agent_hub_agents, docs_agent_hub_key")
    monkeypatch.setenv("DATABASE_URL", url)
    first, second = start(tmp_path / "1"), start(tmp_path / "2", signed_in=False)
    add(first)
    second.cookies = first.cookies
    assert second.get("/api/agents").json() == first.get("/api/agents").json()
    assert not list(tmp_path.iterdir())


def test_the_command_starts_the_hub(tmp_path, monkeypatch):
    started = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: started.update(options))
    monkeypatch.setenv("PORT", "80")
    assert cli.main(["--data", str(tmp_path)]) == 0
    assert started == {"host": "127.0.0.1", "port": 80}
    sqlite3.connect(tmp_path / agents_module.FILE_NAME).close()


def test_hub_and_agent_do_not_import_each_other():
    root = Path(__file__).parents[2]
    for folder, other in (("hub/docs_agent_hub", "docs_agent"), ("docs_agent", "docs_agent_hub")):
        for file in (root / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(file.read_text())):
                names = [getattr(item, "name", "") for item in getattr(node, "names", [])]
                modules = [getattr(node, "module", None) or "", *names]
                assert other not in {name.split(".")[0] for name in modules}, file


def body_that_must_not_be_read():
    yield b"x" * 1000
    raise AssertionError("the body was read")


def test_a_stranger_cannot_send_a_file(tmp_path, agent):
    web = start(tmp_path, signed_in=False)
    for path in ("agents/1/files", "agents/1/website", "agents"):
        response = web.post(f"/api/{path}", content=body_that_must_not_be_read())
        assert (response.status_code, response.json()) == (401, {"error": "signed_out"})
    assert web.post("/api/login", content=b"x" * 70_000).json() == {"error": "size"}


def test_the_limit_of_the_agent_is_explained(tmp_path, agent):
    web = start(tmp_path)
    path = f"/api/agents/{add(web).json()['id']}"
    limit = web.get(f"{path}/state").json()["limits"]["max_file_mb"] * 1_000_000
    for size in (limit + 1, limit + 1_000_000):
        response = web.post(f"{path}/files", files={"file": ("a.md", b"x" * size)})
        assert response.json() == {"error": "size"}


def test_hub_and_agent_have_the_same_guard():
    root = Path(__file__).parents[2]
    guards = [root / name / "guard.py" for name in ("docs_agent/chat", "hub/docs_agent_hub")]
    assert guards[0].read_text() == guards[1].read_text()

import base64
import json
import os
from datetime import timedelta

import altcha
import anthropic
import pytest
from fastapi.testclient import TestClient

from docs_agent.chat import limits as limits_module
from docs_agent.chat import proof
from docs_agent.chat.app import create_app
from docs_agent.chat.limits import Limits, network_of
from docs_agent.chat.settings import DEFAULT_TEXTS, ChatSettings, load_chat_settings
from docs_agent.cli import main
from docs_agent.config import load_config
from tests.helpers import FakeClient, reply
from tests.test_config import EXAMPLE, MINIMAL, project

CHAT = '[chat]\nsites = ["https://www.example.com"]\n'
KEY = b"key"


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DOCS_AGENT_TOKEN", raising=False)
    monkeypatch.setattr(proof, "COST", 1)


def start(tmp_path, *replies, chat=CHAT):
    client = FakeClient(*replies)
    app = create_app(project(tmp_path, MINIMAL + chat), client)
    return TestClient(app, headers={"Sec-Fetch-Site": "same-origin"}), client


def solve(web) -> str:
    task = altcha.Challenge.from_dict(web.get("/challenge").json())
    return altcha.Payload(task, altcha.solve_challenge(task)).to_base64()


def ask(web, question="Q", **more):
    return web.post("/ask", json={"question": question, "altcha": solve(web), **more})


def test_a_question_gets_the_answer_of_the_agent(tmp_path):
    web, client = start(tmp_path, reply())
    turns = [{"question": f"Q{number}", "answer": f"A{number}"} for number in range(6)]
    response = ask(web, " Which port? ", history=turns, visitor="browser")
    assert (response.status_code, response.json()["answer"]) == (200, "A full answer.")
    assert response.headers["cache-control"] == "no-store"
    contents = [message["content"] for message in client.requests[0]["messages"]]
    assert contents == ["Q2", "A2", "Q3", "A3", "Q4", "A4", "Q5", "A5", "Which port?"]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"question": "  "},
        {"question": "x" * 501},
        {"question": "Q", "history": "text"},
        {"question": "Q", "history": [{"question": "Q"}]},
        {"question": "Q", "visitor": "x" * 65},
    ],
)
def test_an_invalid_request_is_refused(tmp_path, body):
    web, client = start(tmp_path)
    response = web.post("/ask", json=body)
    assert (response.status_code, response.json()) == (400, {"error": "invalid"})
    assert not client.requests


def encoded(value) -> str:
    return base64.b64encode(json.dumps(value).encode()).decode()


@pytest.mark.parametrize("text", ["", "no base64", encoded(1), encoded({"challenge": []})])
def test_a_question_without_a_proof_is_refused(tmp_path, text):
    web, client = start(tmp_path)
    response = web.post("/ask", json={"question": "Q", "altcha": text})
    assert (response.status_code, response.json()) == (403, {"error": "altcha"})
    assert not client.requests


def test_a_proof_works_once_and_only_while_it_is_fresh(tmp_path, monkeypatch):
    web, client = start(tmp_path, reply())
    body = {"question": "Q", "altcha": solve(web)}
    assert web.post("/ask", json=body).status_code == 200
    assert web.post("/ask", json=body).json() == {"error": "altcha"}
    monkeypatch.setattr(proof, "SECONDS_TO_SOLVE", -1)
    assert ask(web).json() == {"error": "altcha"}
    assert len(client.requests) == 1


@pytest.mark.parametrize("site", ["cross-site", "same-site", "none", None])
def test_only_the_page_of_the_chat_may_ask(tmp_path, site):
    web, client = start(tmp_path)
    web.headers.pop("Sec-Fetch-Site")
    headers = {"Sec-Fetch-Site": site} if site else {}
    response = web.post("/ask", json={"question": "Q", "altcha": solve(web)}, headers=headers)
    assert response.json() == {"error": "origin"}
    assert "access-control-allow-origin" not in response.headers
    assert not client.requests


def test_only_the_listed_websites_may_show_the_chat(tmp_path):
    web, _ = start(tmp_path)
    policy = web.get("/").headers["content-security-policy"]
    assert policy.endswith("frame-ancestors 'self' https://www.example.com")


def test_the_page_and_the_widget_have_the_settings_but_no_limits(tmp_path):
    texts = '[chat.texts.en]\ntitle = "</script><b>"\n'
    web, _ = start(tmp_path, chat=CHAT + 'accent = "#0f8f83"\n' + texts)
    for path in ("/", "/widget.js"):
        text = web.get(path).text
        assert "#0f8f83" in text and "\\u003c/script>" in text and "{settings}" not in text
        assert "day_questions" not in text and "database" not in text


@pytest.mark.parametrize(
    "answer",
    [
        reply(stop_reason="max_tokens"),
        reply(text='{"answer": " ", "short_answer": "", "found_in_documents": false}'),
        anthropic.AnthropicError("secret detail"),
    ],
)
def test_a_failure_is_reported_without_details(tmp_path, answer):
    web, _ = start(tmp_path, answer)
    response = ask(web)
    assert (response.status_code, response.json()) == (502, {"error": "unavailable"})


def test_the_limit_of_the_chat_comes_from_the_config(tmp_path):
    web, client = start(tmp_path, reply(), chat=CHAT + "visitor_questions = 1\n")
    assert ask(web).status_code == 200
    response = ask(web)
    assert (response.status_code, response.json()) == (429, {"error": "limit"})
    assert len(client.requests) == 1


def test_the_address_of_a_visitor_can_come_from_a_header(tmp_path):
    chat = CHAT + 'visitor_questions = 1\nvisitor_ip_header = "x-forwarded-for"\n'
    web, _ = start(tmp_path, reply(), reply(), chat=chat)
    codes = []
    for forged, real in (("1.1.1.1", "203.0.113.7"), ("2.2.2.2", "203.0.113.7"), ("", "8.8.8.8")):
        web.headers["x-forwarded-for"] = f"{forged}, {real}"
        codes.append(ask(web).status_code)
    assert codes == [200, 429, 200]


@pytest.fixture(params=["sqlite", "postgres"])
def database(request, tmp_path):
    if request.param == "sqlite":
        yield str(tmp_path / "limits.sqlite")
        return
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    drop_tables(url)
    yield url


def drop_tables(url):
    import psycopg

    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute("DROP TABLE IF EXISTS docs_agent_chat, docs_agent_files")


def test_each_address_and_each_browser_has_a_daily_limit(database, monkeypatch):
    limits = Limits(database, KEY, visitor_questions=2, day_questions=100)
    assert [limits.count("ip-1", "one", f"a{number}") for number in range(3)] == [
        *(None, None, "limit")
    ]
    assert limits.count("ip-2", "one", "b") == "limit"
    assert limits.count("ip-1", None, "c") == "limit"
    assert limits.count("ip-2", "two", "d") is None
    assert limits.asked_today() == 3

    with limits._connect() as connection:
        stored = str(connection.execute("SELECT code FROM docs_agent_chat").fetchall())
    assert "ip-1" not in stored and "one" not in stored

    tomorrow = (limits_module.datetime.now() + timedelta(days=2)).date().isoformat()
    monkeypatch.setattr(limits, "_today", lambda: tomorrow)
    assert limits.count("ip-1", "one", "e") is None
    with limits._connect() as connection:
        days = connection.execute("SELECT DISTINCT day FROM docs_agent_chat").fetchall()
    assert [tuple(row) for row in days] == [(tomorrow,)]


def test_all_visitors_together_have_a_daily_limit(database):
    limits = Limits(database, KEY, visitor_questions=10, day_questions=2)
    assert [limits.count(f"ip-{number}", None, f"a{number}") for number in range(3)] == [
        *(None, None, "limit")
    ]


def test_a_solved_task_counts_once(database):
    limits = Limits(database, KEY, visitor_questions=10, day_questions=10)
    assert limits.count("ip-1", None, "same") is None
    assert limits.count("ip-2", None, "same") == "altcha"
    assert limits.asked_today() == 1


def test_one_ipv6_network_is_one_visitor():
    assert network_of("2001:db8:1:2:3::4") == network_of("2001:db8:1:2:ffff::1")
    assert network_of("::ffff:203.0.113.7") == network_of("203.0.113.7") == "203.0.113.7"


def test_texts_have_defaults_for_each_language():
    settings = load_chat_settings(
        {"languages": ["de", "fr"], "texts": {"fr": {"title": "Aide"}, "de": {"open": "Hilfe"}}}
    )
    assert settings.texts["de"]["open"] == "Hilfe"
    assert settings.texts["de"]["send"] == DEFAULT_TEXTS["de"]["send"]
    assert settings.texts["fr"]["title"] == "Aide"
    assert settings.texts["fr"]["send"] == DEFAULT_TEXTS["en"]["send"]
    assert load_chat_settings({}).languages == ("en",)


@pytest.mark.parametrize(
    ("accent", "text"), [("#2563eb", "#ffffff"), ("#ffe066", "#000000"), ("#0f8f83", "#000000")]
)
def test_the_text_on_the_accent_colour_is_readable(accent, text):
    assert ChatSettings(accent=accent).text_on_accent == text


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"colour": "#000000"}, "unknown setting colour"),
        ({"sites": "https://a.example"}, "sites must be a list"),
        ({"sites": ["www.example.com"]}, "must look like"),
        ({"sites": ["https://a.example/path"]}, "must look like"),
        ({"sites": ["https://a.example; script-src *"]}, "must look like"),
        ({"accent": "red"}, "accent"),
        ({"theme": "blue"}, "theme"),
        ({"position": "top"}, "position"),
        ({"privacy_url": "javascript:alert(1)"}, "privacy_url"),
        ({"visitor_questions": 0}, "at least 1"),
        ({"day_questions": True}, "day_questions"),
        ({"texts": {"en": {"titel": "x"}}}, "titel"),
        ({"texts": {"en": {"questions": ["x"]}}}, "questions"),
        ({"languages": ["en"], "texts": {"de": {}}}, "languages does not have it"),
    ],
)
def test_a_mistake_in_the_chat_settings_is_explained(data, message):
    with pytest.raises(SystemExit, match=message):
        load_chat_settings(data)


def test_the_chat_settings_of_the_example_are_right():
    settings = load_chat_settings(load_config(EXAMPLE / "docs-agent.toml").chat)
    assert settings.languages == ("en",)


def test_a_new_server_starts_without_any_documents(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: started.append(app))
    file = tmp_path / "docs-agent.toml"
    for _ in range(2):
        assert main(["serve", "--create", "--config", str(file)]) == 0
        file.write_text(file.read_text() + 'theme = "dark"\n' * (len(started) == 1))
    assert file.read_text().count("theme") == 1
    monkeypatch.setenv("DOCS_AGENT_CONFIG", MINIMAL + CHAT)
    other = tmp_path / "other.toml"
    main(["serve", "--create", "--config", str(other)])
    assert other.read_text() == MINIMAL + CHAT
    web = TestClient(started[0], headers={"Sec-Fetch-Site": "same-origin"})
    assert web.get("/").status_code == 200
    assert ask(web).json() == {"error": "unavailable"}


@pytest.mark.parametrize("port, used", [(None, 8000), ("80", 80)])
def test_the_host_can_choose_the_port(tmp_path, monkeypatch, port, used):
    ports = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: ports.append(options["port"]))
    monkeypatch.delenv("PORT", raising=False)
    if port:
        monkeypatch.setenv("PORT", port)
    main(["serve", "--create", "--config", str(tmp_path / "docs-agent.toml")])
    assert ports == [used]


def test_a_database_that_is_not_postgres_stops_the_start(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "mysql://localhost/x")
    with pytest.raises(SystemExit, match="Postgres"):
        start(tmp_path)

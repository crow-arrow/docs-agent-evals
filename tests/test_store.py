import os

import pytest

from docs_agent.chat import app, library, manage
from tests.helpers import reply
from tests.test_chat import ask, drop_tables, environment  # noqa: F401
from tests.test_manage import TOKEN, WEBSITE_ONLY, add, names, start
from tests.test_website import page, site  # noqa: F401

SECRET = "a secret for the scheduler"


@pytest.fixture
def database(environment, monkeypatch):  # noqa: F811
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    drop_tables(url)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv(manage.TOKEN_VARIABLE, TOKEN)


def container(tmp_path, name, *replies):
    (tmp_path / name).mkdir(exist_ok=True)
    return start(tmp_path / name, *replies, config=WEBSITE_ONLY)[0]


def test_a_new_container_has_everything_that_was_saved(database, tmp_path, site):  # noqa: F811
    site.pages["/docs/"] = page("Start", more='<a href="/docs/new">x</a>')
    site.pages["/docs/new"] = page("New")
    first = container(tmp_path, "first")
    add(first, "a.md", b"# A")
    add(first, "b.md", b"# B")
    first.delete("/manage/files", params={"name": "uploads/a.md"})
    first.put("/manage/website", json={"address": f"{site.address}/docs/"})
    saved = ["uploads/b.md", "website/index.md", "website/new.md"]
    assert names(first) == saved

    second = container(tmp_path, "second", reply())
    assert names(second) == saved
    assert ask(second).status_code == 200


def test_running_containers_follow_each_other(database, tmp_path, monkeypatch):
    first, second = (container(tmp_path, name, reply()) for name in ("first", "second"))
    add(first, "a.md", b"# A")
    add(second, "b.md", b"# B")
    assert names(first) == names(second) == ["uploads/a.md", "uploads/b.md"]

    first.delete("/manage/files", params={"name": "uploads/a.md"})
    first.delete("/manage/files", params={"name": "uploads/b.md"})
    shelf = second.app.state.library
    shelf.sync()
    assert shelf.agent
    monkeypatch.setattr(library, "SYNC_SECONDS", 0)
    shelf.synced_at = 0
    assert ask(second).json() == {"error": "unavailable"}


def test_a_website_read_twice_is_not_mixed(database, tmp_path, site):  # noqa: F811
    site.pages["/docs/"] = page("Start", more='<a href="/docs/old">x</a>')
    site.pages["/docs/old"] = page("Old")
    first = container(tmp_path, "first")
    first.put("/manage/website", json={"address": f"{site.address}/docs/"})
    second = container(tmp_path, "second")
    add(second, "a.md", b"# A")
    site.pages["/docs/"] = page("Start", more='<a href="/docs/new">x</a>')
    site.pages["/docs/new"] = page("New")
    del site.pages["/docs/old"]

    first.app.state.library.store.pull = lambda: False
    first.post("/manage/refresh")
    assert names(second) == ["uploads/a.md", "website/index.md", "website/new.md"]


def test_a_change_that_cannot_be_saved_is_taken_back(database, tmp_path, monkeypatch):
    web = container(tmp_path, "first")
    add(web, "a.md", b"# A")
    shelf = web.app.state.library
    real = shelf.store.database
    pull = shelf.store.pull

    def pull_and_lose_the_database():
        pull()
        shelf.store.database = "postgresql://127.0.0.1:1/none"

    shelf.store.pull = pull_and_lose_the_database
    with pytest.raises(Exception, match="connection"):
        add(web, "b.md", b"# B")
    shelf.store.pull, shelf.store.database = pull, real
    assert names(web) == ["uploads/a.md"]


def test_files_from_a_disk_move_into_an_empty_database(database, tmp_path):
    uploads = tmp_path / "first" / ".docs-agent" / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "a.md").write_text("# A")
    container(tmp_path, "first")
    assert names(container(tmp_path, "second")) == ["uploads/a.md"]


def test_the_scheduler_needs_the_secret(environment, tmp_path, monkeypatch, site):  # noqa: F811
    monkeypatch.setenv(manage.TOKEN_VARIABLE, TOKEN)
    assert container(tmp_path, "first").get("/refresh").status_code == 404

    monkeypatch.setenv(app.REFRESH_VARIABLE, SECRET)
    config = f'[documents]\nwebsite = "{site.address}/docs/"\n'
    web = start(tmp_path, config=WEBSITE_ONLY.replace("[documents]\n", config))[0]
    assert web.get("/refresh").status_code == 401
    web.headers["Authorization"] = f"Bearer {SECRET}"
    assert web.get("/refresh").status_code == 502
    site.pages["/docs/"] = page("Start")
    assert web.get("/refresh").json() == {"documents": 1}

    monkeypatch.setenv(app.REFRESH_VARIABLE, "short")
    with pytest.raises(SystemExit, match="at least 16"):
        container(tmp_path, "second")

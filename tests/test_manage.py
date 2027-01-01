import io
import subprocess
import sys
import time
import zipfile

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from docs_agent.chat import library, manage, uploads
from docs_agent.chat.app import create_app
from docs_agent.config import UploadLimits, load_config, load_documents
from docs_agent.website import read_index
from tests.helpers import FakeClient, reply
from tests.test_chat import ask, environment  # noqa: F401
from tests.test_config import MINIMAL, project
from tests.test_website import page, site  # noqa: F401

TOKEN = "t" * manage.SHORTEST_TOKEN
WEBSITE_ONLY = '[documents]\ninternal_network = true\n[agent]\nsubject = "X"\n[chat]\n'


@pytest.fixture(autouse=True)
def token(environment, monkeypatch):  # noqa: F811
    monkeypatch.setenv(manage.TOKEN_VARIABLE, TOKEN)


def start(tmp_path, *replies, config=MINIMAL):
    file = project(tmp_path, config)
    headers = {"Sec-Fetch-Site": "same-origin", "Authorization": f"Bearer {TOKEN}"}
    return TestClient(create_app(file, FakeClient(*replies)), headers=headers), file


def add(web, name, content):
    return web.post("/manage/files", files={"file": (name, content)})


def names(web):
    return [item["name"] for item in web.get("/manage/state").json()["documents"]]


def wait_for_website(web):
    for _ in range(200):
        state = web.get("/manage/state").json()
        if not state["website"]["is_reading"]:
            return state
        time.sleep(0.02)
    raise AssertionError("still reading")


def test_without_a_token_nothing_can_be_managed(tmp_path, monkeypatch):
    monkeypatch.delenv(manage.TOKEN_VARIABLE)
    assert start(tmp_path)[0].get("/manage/state").status_code == 404


def test_a_short_token_stops_the_start(tmp_path, monkeypatch):
    monkeypatch.setenv(manage.TOKEN_VARIABLE, "short")
    with pytest.raises(SystemExit, match="at least 32"):
        start(tmp_path)


def test_every_action_needs_the_token(tmp_path):
    web, _ = start(tmp_path)
    assert ".pdf" in web.get("/manage/state").json()["formats"]
    for method, path in (
        ("GET", "state"),
        ("POST", "files"),
        ("DELETE", "files?name=uploads/a.md"),
        ("PUT", "website"),
        ("POST", "refresh"),
    ):
        for sent in ("", TOKEN, f"Bearer {TOKEN}x", "Bearer \u00e9"):
            headers = {"Authorization": sent.encode("latin-1")}
            response = web.request(method, f"/manage/{path}", headers=headers)
            assert (response.status_code, response.json()) == (401, {"error": "token"})


def word_file(text):
    content = io.BytesIO()
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    relation = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Override PartName="/word/document.xml" ContentType="{kind}"/></Types>',
        )
        archive.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="r1" Type="{relation}" Target="word/document.xml"/></Relationships>',
        )
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return content.getvalue()


def pdf_file(text):
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
    objects = [
        "<</Type/Catalog/Pages 2 0 R>>",
        "<</Type/Pages/Kids[3 0 R]/Count 1>>",
        "<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        "/Resources<</Font<</F1 5 0 R>>>>>>",
        f"<</Length {len(stream)}>>stream\n{stream}\nendstream",
        "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    body = "%PDF-1.4\n"
    offsets = []
    for number, item in enumerate(objects, 1):
        offsets.append(len(body))
        body += f"{number} 0 obj{item}endobj\n"
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    end = f"trailer<</Size 6/Root 1 0 R>>\nstartxref\n{len(body)}\n%%EOF"
    return f"{body}xref\n0 6\n0000000000 65535 f \n{table}{end}".encode()


@pytest.mark.parametrize(
    ("name", "content", "saved", "text"),
    [
        ("Guide 1.md", b"# Guide\nRun it.", "uploads/Guide-1.md", "# Guide\nRun it."),
        ("../../notes.txt", b"Plain", "uploads/notes-txt.md", "# notes\n\nPlain"),
        ("page.html", b"<h1>Title</h1><p>Text</p>", "uploads/page-html.md", "# Title\n\nText"),
        ("a.pdf", pdf_file("Port 8480"), "uploads/a-pdf.md", "# a\n\n## Page 1\n\nPort 8480"),
        ("a.docx", word_file("Port 8480"), "uploads/a-docx.md", "# a\n\nPort 8480"),
    ],
)
def test_an_uploaded_file_becomes_a_document_at_once(tmp_path, name, content, saved, text):
    web, file = start(tmp_path, reply())
    assert add(web, name, content).json() == {"name": saved}
    assert names(web) == ["a.md", saved]
    assert load_documents(load_config(file))[saved] == text
    assert ask(web).status_code == 200

    assert web.delete("/manage/files", params={"name": saved}).status_code == 200
    assert names(web) == ["a.md"]


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("a.exe", b"x", "type"),
        ("a.txt", b"\xff\xfe\x00", "unreadable"),
        ("a.pdf", b"no pdf", "unreadable"),
        ("a.docx", b"no zip", "unreadable"),
        ("a.md", b"  ", "empty"),
    ],
)
def test_a_file_that_cannot_be_used_is_explained(tmp_path, name, content, reason):
    web, _ = start(tmp_path)
    response = add(web, name, content)
    assert (response.status_code, response.json()) == (400, {"error": reason})
    assert names(web) == ["a.md"]


def test_only_uploaded_files_can_be_deleted(tmp_path):
    web, _ = start(tmp_path)
    add(web, "b.md", b"# B")
    for name in ("a.md", "uploads/../../docs/a.md", "uploads/none.md"):
        assert web.delete("/manage/files", params={"name": name}).status_code == 404
    assert (tmp_path / "docs" / "a.md").exists()


def test_a_website_from_the_panel_is_read_and_linked(tmp_path, site):  # noqa: F811
    site.pages["/docs/"] = page("Start")
    text = (
        '{"answer": "Yes.", "short_answer": "yes", "found_in_documents": true, '
        '"sources": ["website/index.md", "website/invented.md"]}'
    )
    web, _ = start(tmp_path, reply(text=text), config=WEBSITE_ONLY)
    assert names(web) == []
    assert ask(web).json() == {"error": "unavailable"}

    address = f"{site.address}/docs/"
    assert web.put("/manage/website", json={"address": address}).status_code == 200
    state = wait_for_website(web)
    assert state["website"]["address"] == address and state["website"]["fetched_at"]
    assert [item["name"] for item in state["documents"]] == ["website/index.md"]
    assert ask(web).json()["sources"] == [{"url": address, "title": "Start"}]

    site.pages["/docs/"] = page("Start", more='<a href="/docs/new">x</a>')
    site.pages["/docs/new"] = page("New")
    assert web.post("/manage/refresh").status_code == 200
    wait_for_website(web)
    assert names(web) == ["website/index.md", "website/new.md"]

    web.put("/manage/website", json={"address": ""})
    assert names(web) == []


def test_a_website_that_cannot_be_read_leaves_the_rest_working(tmp_path, site):  # noqa: F811
    config = MINIMAL.replace("[agent]", "internal_network = true\n[agent]")
    web, _ = start(tmp_path, reply(), config=config)
    web.put("/manage/website", json={"address": f"{site.address}/none/"})
    state = wait_for_website(web)
    assert "status 404" in state["website"]["problem"]
    assert ask(web).status_code == 200
    response = web.put("/manage/website", json={"address": "file:///etc/passwd"})
    assert (response.status_code, response.json()) == (400, {"error": "address"})


def test_nothing_changes_while_the_website_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "WAIT_SECONDS", 0.01)
    web, _ = start(tmp_path)
    shelf = web.app.state.library
    with shelf.change():
        assert add(web, "b.md", b"# B").json() == {"error": "busy"}
        assert web.put("/manage/website", json={"address": ""}).status_code == 409


def test_the_website_is_read_again_when_the_copy_is_old(tmp_path, site):  # noqa: F811
    site.pages["/docs/"] = page("Start")
    line = f'[documents]\nwebsite = "{site.address}/docs/"\nrefresh_hours = 5\n'
    web, file = start(tmp_path, config=WEBSITE_ONLY.replace("[documents]\n", line))
    shelf = web.app.state.library
    now = library.datetime.now(library.UTC)
    assert shelf._is_refresh_due(now)
    web.post("/manage/refresh")
    wait_for_website(web)
    assert read_index(load_config(file).website)
    assert not shelf._is_refresh_due(now + library.timedelta(hours=4))
    assert shelf._is_refresh_due(now + library.timedelta(hours=6))


def test_a_large_documentation_is_searched(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "FULL_MODE_TOKENS", 10)
    web, _ = start(tmp_path)
    assert web.app.state.library.agent.mode == "full"
    add(web, "b.md", b"# B\n" + b"word " * 50)
    assert web.app.state.library.agent.mode == "search"


def test_a_stranger_cannot_send_a_file(tmp_path):
    def body():
        yield b"x" * 1000
        raise AssertionError("the body was read")

    web, _ = start(tmp_path)
    response = web.post("/manage/files", content=body(), headers={"Authorization": "Bearer x"})
    assert (response.status_code, response.json()) == (401, {"error": "token"})


def test_a_request_is_stopped_when_it_is_too_large(tmp_path):
    def endless():
        for _ in range(1000):
            sent.append(1)
            yield b"x" * 100_000

    web, _ = start(tmp_path, config=MINIMAL + "[uploads]\nmax_file_mb = 1\n")
    assert add(web, "a.md", b"x" * 1_000_001).json() == {"error": "size"}
    for path in ("/ask", "/manage/website", "/manage/files"):
        for content in (endless(), b"x" * 2_000_000):
            sent = []
            form = "multipart/form-data; boundary=x"
            kind = form if path.endswith("files") else "application/json"
            method = "PUT" if path.endswith("website") else "POST"
            response = web.request(method, path, content=content, headers={"Content-Type": kind})
            assert (response.status_code, response.json()) == (413, {"error": "size"}), path


def test_a_file_above_a_limit_is_refused_as_a_whole(tmp_path):
    limits = "[uploads]\nmax_pages = 2\nmax_characters = 50\n"
    web, _ = start(tmp_path, config=MINIMAL + limits)
    assert add(web, "long.md", b"x" * 51).json() == {"error": "length"}
    assert add(web, "pages.pdf", blank_pages(3)).json() == {"error": "pages"}
    assert add(web, "pages.pdf", blank_pages(2)).json() == {"error": "empty"}
    assert names(web) == ["a.md"]


def blank_pages(count):
    writer = PdfWriter()
    for _ in range(count):
        writer.add_blank_page(100, 100)
    content = io.BytesIO()
    writer.write(content)
    return content.getvalue()


@pytest.mark.parametrize(
    "work, limits, reason",
    [
        ("while True: pass", UploadLimits(max_seconds=1), "slow"),
        ("import time; time.sleep(60)", UploadLimits(max_seconds=1), "slow"),
        ("import os; os._exit(11)", UploadLimits(), "unreadable"),
        pytest.param(
            "bytearray(700_000_000)",
            UploadLimits(),
            "memory",
            marks=pytest.mark.skipif(sys.platform != "linux", reason="only Linux has this limit"),
        ),
    ],
)
def test_a_hostile_file_stops_only_its_own_process(monkeypatch, tmp_path, work, limits, reason):
    """The reader of text files does something else in the separate process."""
    script = tmp_path / "reader.py"
    script.write_text(
        "from docs_agent.chat import convert\n"
        f"def read(content, max_pages):\n    {work}\n"
        'convert.READERS[".txt"] = read\nconvert.main()\n'
    )
    run = subprocess.run

    def run_script(command, **options):
        assert options["env"] == {}
        return run([command[0], "-I", script, *command[4:]], **options)

    monkeypatch.setattr(uploads.subprocess, "run", run_script)
    with pytest.raises(uploads.UploadError, match=reason):
        uploads.convert("a.txt", b"x", limits)


@pytest.mark.parametrize("value", ["0", "1.5", '"20"', "true"])
def test_a_wrong_limit_is_explained(tmp_path, value):
    with pytest.raises(SystemExit, match="max_pages"):
        start(tmp_path, config=MINIMAL + f"[uploads]\nmax_pages = {value}\n")

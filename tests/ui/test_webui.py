import re
import time
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright
import pytest

from conftest import FAILED_PROMPT, HELD_PROMPT, INTERRUPTED_PROMPT, TOKEN, serve
from rah.webui import create_app


@pytest.fixture(scope="module")
def chromium():
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as browser:
            yield browser


@pytest.fixture
def page(chromium, webui):
    _, url = webui
    with chromium.new_context() as context:
        requested = []
        context.on("request", lambda request: requested.append(urlsplit(request.url).hostname))
        page = context.new_page()
        page.goto(url)
        expect(page.get_by_label("Client Token")).to_have_value(TOKEN)
        yield page
        assert all(host in {None, "127.0.0.1"} for host in requested)


def connect(page):
    page.get_by_role("button", name="Connect", exact=True).click()
    expect(page.locator("#connection-state")).to_have_text("Connected")
    return page.locator("#session-id").inner_text()


def send(page, message):
    page.get_by_role("textbox", name="Message").fill(message)
    page.get_by_role("button", name="Send", exact=True).click()


def wait_until(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    assert predicate()


def test_connect_rejects_wrong_token_then_connects_and_disconnects(page, webui):
    mock, _ = webui
    password = page.get_by_label("Client Token")
    expect(password).to_have_attribute("type", "password")
    password.fill("wrong")
    page.get_by_role("button", name="Connect", exact=True).click()
    expect(page.get_by_role("alert")).to_have_text("Server rejected the client token.")
    expect(page.locator("#connection-state")).to_have_text("Disconnected")
    assert not mock.sessions

    password.fill(TOKEN)
    sid = connect(page)
    assert sid in mock.sessions
    page.get_by_role("button", name="Disconnect", exact=True).click()
    expect(page.locator("#connection-state")).to_have_text("Disconnected")
    assert sid in mock.released


def test_register_login_and_logout(page, webui):
    mock, _ = webui
    page.get_by_label("Username").fill("demo-user")
    page.get_by_label("Password", exact=True).fill("a test password")
    page.get_by_role("button", name="Register", exact=True).click()
    expect(page.locator("#connection-state")).to_have_text("Connected")
    page.get_by_role("button", name="Logout", exact=True).click()
    expect(page.locator("#connection-state")).to_have_text("Disconnected")
    assert mock.account_revoked
    expect(page.get_by_label("Password", exact=True)).to_have_value("")
    page.get_by_label("Username").fill("demo-user")
    page.get_by_label("Password", exact=True).fill("a test password")
    page.get_by_role("button", name="Login", exact=True).click()
    expect(page.locator("#connection-state")).to_have_text("Connected")


@pytest.mark.parametrize("mode,label", [("ro", "Read-only"), ("rw", "Read-write")])
def test_browse_mount_and_unmount(page, webui, tmp_path, mode, label):
    mock, _ = webui
    folder = tmp_path / "fixture workspace"
    folder.mkdir()
    (tmp_path / "ordinary-file").write_text("file")
    previous_sid = connect(page)
    page.get_by_role("button", name="Browse…").click()
    dialog = page.get_by_role("dialog", name="Choose a local folder")
    expect(dialog.get_by_role("button", name="Use this folder")).to_be_enabled()
    dialog.get_by_label("Directory path").fill(str(tmp_path))
    dialog.get_by_role("button", name="Open", exact=True).click()
    expect(dialog.get_by_role("button", name="Use this folder")).to_be_enabled()
    dialog.get_by_role("button", name=folder.name, exact=True).click()
    expect(dialog.get_by_label("Directory path")).to_have_value(str(folder.resolve()))
    dialog.get_by_role("button", name="Use this folder").click()
    expect(page.get_by_role("textbox", name="Local folder", exact=True)).to_have_value(str(folder))
    page.get_by_role("radio", name=label).check()
    page.get_by_role("button", name="Mount", exact=True).click()
    expect(page.locator("#tunnel-state")).to_have_text(f"Tunnel active · {mode}")
    sid = page.locator("#session-id").inner_text()
    assert mock.sessions[sid]["mode"] == mode and mock.sessions[sid]["attached"]
    assert sid in mock.forwards and previous_sid in mock.released
    page.get_by_role("button", name="Unmount", exact=True).click()
    expect(page.locator("#tunnel-state")).to_have_text("Tunnel inactive")
    wait_until(lambda: sid in mock.closed_tunnels)
    assert sid in mock.released


def test_send_renders_stream_and_expandable_tool_output(page):
    connect(page)
    send(page, "Check this workspace")
    expect(page.locator("#messages")).to_contain_text("Check this workspace")
    expect(page.locator("#messages")).to_contain_text("Workspace checked.")
    expect(page.locator("#run-state")).to_have_text("completed")
    timeline = page.get_by_role("log", name="Event timeline")
    expect(timeline.locator(".event-title strong")).to_have_text(["started", "model", "tool", "result"])
    tool = timeline.locator('[data-event-type="tool"]')
    expect(tool).to_contain_text("exec · exit 0")
    for field, value in (("Arguments", "echo test"), ("stdout", "test"), ("stderr", "test warning")):
        detail = tool.locator("details").filter(has_text=field)
        expect(detail.locator("pre")).to_be_hidden()
        detail.locator("summary").click()
        expect(detail.locator("pre")).to_be_visible()
        expect(detail.locator("pre")).to_contain_text(value)


def test_cancel_renders_terminal_event(page):
    connect(page)
    send(page, HELD_PROMPT)
    expect(page.locator("#run-state")).to_have_text("running")
    cancel = page.get_by_role("button", name="Cancel", exact=True)
    expect(cancel).to_be_enabled()
    cancel.click()
    expect(page.locator("#run-state")).to_have_text("cancelled")
    expect(page.locator('[data-event-type="result"]')).to_contain_text("cancelled")
    expect(cancel).to_be_disabled()


def test_failed_run_displays_reason(page):
    connect(page)
    send(page, FAILED_PROMPT)
    expect(page.locator("#run-state")).to_have_text("failed")
    expect(page.locator('[data-event-type="result"]')).to_contain_text("failed")
    expect(page.get_by_role("alert")).to_have_text("Mock workspace is unavailable.")


def test_reconnect_resumes_after_cursor_without_duplicates(page, webui):
    mock, _ = webui
    sid = connect(page)
    send(page, INTERRUPTED_PROMPT)
    expect(page.locator("#run-state")).to_have_text("completed")
    assert (sid, 1, "1") in mock.cursors
    expect(page.locator("#events [data-event-id]")).to_have_count(4)
    page.get_by_role("button", name="Reconnect").click()
    wait_until(lambda: (sid, 4, "4") in mock.cursors)
    expect(page.locator("#events [data-event-id]")).to_have_count(4)
    expect(page.locator("#messages .agent")).to_have_count(1)


def test_pagehide_releases_mounted_session(page, webui, tmp_path):
    mock, _ = webui
    connect(page)
    page.get_by_role("textbox", name="Local folder", exact=True).fill(str(tmp_path))
    page.get_by_role("button", name="Mount", exact=True).click()
    expect(page.locator("#tunnel-state")).to_have_text("Tunnel active · ro")
    sid = page.locator("#session-id").inner_text()
    with page.expect_request(lambda request: request.url.endswith("/local/pagehide"), timeout=5000):
        page.goto("about:blank")
    wait_until(lambda: sid in mock.released and sid in mock.closed_tunnels)


def test_local_api_rejects_foreign_host_and_missing_browser_key(webui):
    _, url = webui
    with httpx.Client(base_url=url, trust_env=False) as client:
        assert client.get("/local/dirs").status_code == 403
        assert client.get("/local/settings").status_code == 403
        assert client.post("/local/pagehide", content="wrong").status_code == 403
        assert client.get("/", headers={"Host": "foreign.example"}).status_code == 403
        assert client.get("/", headers={"Origin": "http://localhost:9898"}).status_code == 403


def test_backend_releases_mount_if_browser_stops_responding(gateway, tmp_path):
    mock, server = gateway
    with serve(create_app(server, TOKEN, idle_seconds=0.5)) as url:
        with httpx.Client(base_url=url, trust_env=False) as client:
            key = re.search(r'name="rah-ui" content="([^"]+)"', client.get("/").text)[1]
            client.headers["X-RAH-UI"] = key
            client.post("/local/connect", json={"server": server, "token": TOKEN}).raise_for_status()
            mounted = client.post("/local/mount", json={"path": str(tmp_path), "mode": "ro"})
            sid = mounted.raise_for_status().json()["session_id"]
            wait_until(lambda: sid in mock.released and sid in mock.closed_tunnels)

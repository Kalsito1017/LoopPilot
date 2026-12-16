"""Integration tests for downloads, uploads, dialogs, iframes/shadow DOM and tabs."""

from __future__ import annotations

import pytest
from app.browser.controller import ActionExecutionError
from app.verification.engine import VerificationEngine


def el_by_name(obs, name, role=None):
    for el in obs["elements"]:
        if el.get("name") == name and (role is None or el.get("role") == role):
            return el
    raise AssertionError(f"Element {name!r} role={role!r} not found in {[e['name'] for e in obs['elements']]}")


@pytest.mark.asyncio
async def test_download_is_captured_and_verified(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_download")
    await controller.goto(f"{settings.fixture_base_url}/downloads")
    obs = await controller.observe(1)
    link = el_by_name(obs, "Download Quarterly Report", role="link")
    result = await controller.click(link["ref"])
    assert result["downloads"], result
    download = result["downloads"][0]
    assert download["completed"] is True
    assert download["filename"] == "report-Q4.txt"
    artifact = settings.artifacts_path / download["path"]
    assert artifact.is_file()
    assert "DLR-8842" in artifact.read_text()

    engine = VerificationEngine()
    report = await engine.evaluate_assertions(
        [
            {"type": "download_count_at_least", "count": 1},
            {"type": "download_filename_contains", "value": "report-Q4"},
            {"type": "download_file_exists", "filename_contains": "report"},
        ],
        controller=controller,
        state={"downloads": result["downloads"]},
    )
    assert report.passed, report.summary
    await browser_manager.close_task("task_download")


@pytest.mark.asyncio
async def test_upload_readback_and_path_safety(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_upload")
    await controller.goto(f"{settings.fixture_base_url}/forms/upload")
    obs = await controller.observe(1)
    file_input = el_by_name(obs, "Resume file")
    result = await controller.upload(file_input["ref"], "sample-resume.txt")
    assert result["files"][0]["name"] == "sample-resume.txt"
    assert result["files"][0]["size"] > 0
    post = await controller.observe(1, label="post")
    updated = el_by_name(post, "Resume file")
    assert "sample-resume.txt" in updated["value"]

    with pytest.raises(ActionExecutionError) as exc_info:
        await controller.upload(file_input["ref"], "../etc/passwd")
    assert exc_info.value.category.value == "INVALID_ACTION"
    with pytest.raises(ActionExecutionError):
        await controller.upload(file_input["ref"], "does-not-exist.txt")
    await browser_manager.close_task("task_upload")


@pytest.mark.asyncio
async def test_dialog_capture_and_actions(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_dialogs")
    await controller.goto(f"{settings.fixture_base_url}/dialogs")
    obs = await controller.observe(1)

    alert_btn = el_by_name(obs, "Show Help Alert", role="button")
    result = await controller.click(alert_btn["ref"])
    assert result["dialogs"][0]["type"] == "alert"
    assert result["dialogs"][0]["action"] == "accept"
    assert "Help" in result["dialogs"][0]["message"]

    obs = await controller.observe(1, label="post-alert")
    confirm_btn = el_by_name(obs, "Confirm Settings", role="button")
    dismissed = await controller.click(confirm_btn["ref"])
    assert dismissed["dialogs"][0]["type"] == "confirm"
    assert dismissed["dialogs"][0]["action"] == "dismiss"
    text = await controller.page_text()
    assert "Changes dismissed" in text
    assert "Changes applied" not in text

    obs = await controller.observe(2)
    prompt_btn = el_by_name(obs, "Prompt Name", role="button")
    accepted = await controller.click(
        prompt_btn["ref"], dialog_action="accept", dialog_prompt_text="Loop"
    )
    assert accepted["dialogs"][0]["type"] == "prompt"
    assert accepted["dialogs"][0]["action"] == "accept"
    text = await controller.page_text()
    assert "Name: Loop" in text

    engine = VerificationEngine()
    all_dialogs = result["dialogs"] + dismissed["dialogs"] + accepted["dialogs"]
    report = await engine.evaluate_assertions(
        [
            {"type": "dialog_seen", "dialog_type": "alert", "message_contains": "Help"},
            {"type": "dialog_seen", "dialog_type": "prompt", "message_contains": "display name"},
            {"type": "dialog_seen", "dialog_type": "confirm", "message_contains": "Apply"},
        ],
        controller=controller,
        state={"dialogs": all_dialogs},
    )
    assert report.passed, report.summary
    await browser_manager.close_task("task_dialogs")


@pytest.mark.asyncio
async def test_tabs_open_switch_and_close(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_tabs")
    await controller.goto(f"{settings.fixture_base_url}/tabs")
    obs = await controller.observe(1)
    assert len(obs["tabs"]) == 1
    link = el_by_name(obs, "Open Details in New Tab", role="link")
    await controller.click(link["ref"])
    for _ in range(30):
        tabs = await controller.get_tabs()
        if len(tabs) >= 2:
            break
        await controller.page.wait_for_timeout(50)
    obs = await controller.observe(1, label="after-tab")
    assert len(obs["tabs"]) == 2
    assert any(tab["url"].endswith("/tabs/second") for tab in obs["tabs"])

    switched = await controller.switch_tab(1)
    assert switched["url"].endswith("/tabs/second")
    tab_obs = await controller.observe(2)
    assert "TAB-2048" in tab_obs["text"]

    closed = await controller.close_tab()
    assert closed["tabs_remaining"] == 1
    assert controller.page.url.endswith("/tabs")
    with pytest.raises(ActionExecutionError) as exc_info:
        await controller.switch_tab(5)
    assert exc_info.value.category.value == "INVALID_ACTION"
    with pytest.raises(ActionExecutionError):
        await controller.close_tab()
    await browser_manager.close_task("task_tabs")


@pytest.mark.asyncio
async def test_iframe_and_shadow_dom_observation_and_actions(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_frames")
    await controller.goto(f"{settings.fixture_base_url}/frames-shadow")
    obs = await controller.observe(1)
    shadow_input = el_by_name(obs, "Shadow note")
    shadow_button = el_by_name(obs, "Save shadow note", role="button")
    iframe_input = el_by_name(obs, "Applicant name")
    assert iframe_input["ref"].startswith("f"), iframe_input
    iframe_button = el_by_name(obs, "Submit Application", role="button")
    assert iframe_button["ref"].startswith("f"), iframe_button

    fill_shadow = await controller.fill(shadow_input["ref"], "hello shadow")
    assert fill_shadow["value"] == "hello shadow"
    await controller.click(shadow_button["ref"])
    await controller.fill(iframe_input["ref"], "Alex")
    await controller.click(iframe_button["ref"])
    post = await controller.observe(1, label="post")
    assert "Shadow saved: hello shadow" in post["text"]
    assert "Application submitted for Alex" in post["text"]

    engine = VerificationEngine()
    report = await engine.evaluate_assertions(
        [
            {"type": "text_present", "value": "Shadow saved: hello shadow"},
            {"type": "text_present", "value": "Application submitted for Alex"},
        ],
        controller=controller,
        state={},
    )
    assert report.passed, report.summary
    await browser_manager.close_task("task_frames")

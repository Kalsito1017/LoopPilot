"""Integration tests for the real Playwright browser controller + observer."""

from __future__ import annotations

import pytest
from app.browser.controller import ActionExecutionError
from app.domain import FailureCategory


@pytest.mark.asyncio
async def test_observe_fill_click_verify(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_browser_test")
    await controller.goto(f"{settings.fixture_base_url}/shop")
    obs = await controller.observe(1)
    assert "Shop" in obs["title"]
    assert obs["url"].endswith("/shop")
    assert obs["screenshot_path"]
    assert (settings.artifacts_path / obs["screenshot_path"]).exists()
    roles = {(el["role"], el["name"]) for el in obs["elements"]}
    search_input = next(el for el in obs["elements"] if el["name"] == "Search products")
    search_button = next(el for el in obs["elements"] if el["role"] == "button" and el["name"] == "Search")
    assert any(role == "link" for role, _ in roles)

    fill_result = await controller.fill(search_input["ref"], "Mechanical Keyboard")
    assert fill_result["value"] == "Mechanical Keyboard"
    await controller.click(search_button["ref"])
    post = await controller.observe(1, label="post")
    assert "q=" in post["url"]
    assert "Mechanical Keyboard" in post["text"]
    assert "$89.99" in post["text"]
    assert (await controller.count_selector(".product-card")) == 1
    # Observation text excludes page chrome but still includes interactive nav elements.
    assert "LoopFixtures Home Shop Jobs Docs" not in obs["text"]
    assert "LoopFixtures" not in obs["text"]
    assert any(el["name"] == "Jobs" and el["role"] == "link" for el in obs["elements"])
    await browser_manager.close_task("task_browser_test")


@pytest.mark.asyncio
async def test_stale_ref_and_missing_element_errors(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_browser_errors")
    await controller.goto(f"{settings.fixture_base_url}/shop")
    obs = await controller.observe(1)
    search_input = next(el for el in obs["elements"] if el["name"] == "Search products")
    with pytest.raises(ActionExecutionError) as exc_info:
        await controller.click("e999")
    assert exc_info.value.category == FailureCategory.INVALID_ACTION

    with pytest.raises(ActionExecutionError):
        await controller.fill("bad ref!", "x")

    # Select on jobs page
    await controller.goto(f"{settings.fixture_base_url}/jobs")
    jobs_obs = await controller.observe(2)
    remote_select = next(el for el in jobs_obs["elements"] if el["role"] == "combobox")
    selected = await controller.select(remote_select["ref"], "yes")
    assert selected["selected_values"] == ["yes"]
    assert isinstance(search_input["ref"], str)
    await browser_manager.close_task("task_browser_errors")


@pytest.mark.asyncio
async def test_element_refs_are_stable_across_observations(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_stable_refs")
    await controller.goto(f"{settings.fixture_base_url}/forms/feedback")
    first = await controller.observe(1)
    name_field = next(el for el in first["elements"] if el["name"] == "Name")
    await controller.fill(name_field["ref"], "Alex")
    second = await controller.observe(1, label="post")
    same_field = next(el for el in second["elements"] if el["name"] == "Name")
    assert same_field["ref"] == name_field["ref"]
    assert same_field["value"] == "Alex"

    # Dynamically added interactive element gets a fresh unique ref.
    await controller.page.evaluate(
        "() => { const b = document.createElement('button'); b.id='dynamic-btn';"
        "b.textContent='Dynamic action'; document.querySelector('main').appendChild(b); }"
    )
    third = await controller.observe(2)
    refs = [el["ref"] for el in third["elements"]]
    assert len(refs) == len(set(refs))
    new_button = next(el for el in third["elements"] if el["name"] == "Dynamic action")
    assert new_button["ref"] != name_field["ref"]
    assert new_button["ref"] not in {el["ref"] for el in second["elements"]}
    await browser_manager.close_task("task_stable_refs")


@pytest.mark.asyncio
async def test_external_redirect_blocked_by_allowlist(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_external_redirect")
    with pytest.raises(ActionExecutionError) as exc_info:
        await controller.goto(f"{settings.fixture_base_url}/redirect-external")
    assert exc_info.value.category == FailureCategory.SAFETY_VIOLATION
    # External page was cleared instead of being left open
    assert controller.page.url == "about:blank"
    await browser_manager.close_task("task_external_redirect")


@pytest.mark.asyncio
async def test_fixture_recovery_cookie_flow(settings, browser_manager):
    controller = await browser_manager.get_or_create("task_cookie_flow")
    await controller.goto(f"{settings.fixture_base_url}/recover/start")
    obs = await controller.observe(1)
    link = next(el for el in obs["elements"] if el["role"] == "link" and "Open Quarterly Report" in el["name"])
    await controller.click(link["ref"])
    expired = await controller.observe(1, label="post")
    assert "Session Expired" in expired["title"]
    ret = next(el for el in expired["elements"] if el["role"] == "link" and "Return to Report" in el["name"])
    await controller.click(ret["ref"])
    report = await controller.observe(1, label="report")
    assert "QRP-7741" in report["text"]
    assert report["url"].endswith("/recover/report")
    await browser_manager.close_task("task_cookie_flow")

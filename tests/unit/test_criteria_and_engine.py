"""Tests for criteria validation and verification engine."""

from __future__ import annotations

import pytest

from app.domain import VerificationOutcome
from app.verification.criteria import (
    CriteriaValidationError,
    validate_criteria,
    validate_expected_outcome,
)
from app.verification.engine import VerificationEngine, get_path


class FakeController:
    def __init__(self, url="http://localhost/shop?q=mouse", title="Shop", text="Mechanical Keyboard $89.99"):
        self.url = url
        self.title = title
        self.text = text
        self.roles = {"button": 2, "link": 3}
        self.selectors = {".product-card": 1}

    async def current_url(self):
        return self.url

    async def current_title(self):
        return self.title

    async def page_text(self):
        return self.text

    async def count_role(self, role, name=None):
        return self.roles.get(role, 0)

    async def count_selector(self, selector):
        return self.selectors.get(selector, 0)


def test_validate_criteria_accepts_supported_types():
    criteria = validate_criteria(
        [
            {"type": "url_contains", "value": "/shop"},
            {"type": "text_present", "value": "Hello"},
            {"type": "element_count_at_least", "selector": ".card", "count": 2},
            {"type": "element_exists", "role": "button", "name": "Search"},
            {"type": "field_equals", "path": "a.b", "value": 3},
            {"type": "saved_field_value_count_at_least", "field": "remote", "equals": True, "count": 3},
            {"type": "saved_field_present_all", "field": "title"},
            {"type": "result_contains", "value": "done"},
        ]
    )
    assert len(criteria) == 8


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        [{"type": "unknown"}],
        [{"type": "url_contains"}],
        [{"type": "element_exists"}],
        [{"type": "element_exists", "selector": ".x", "extra": 1}],
        [{"type": "saved_count_at_least", "count": 0}],
    ],
)
def test_validate_criteria_rejects_invalid(bad):
    with pytest.raises(CriteriaValidationError):
        validate_criteria(bad)


def test_validate_expected_outcome_empty_is_none():
    assert validate_expected_outcome(None) is None
    assert validate_expected_outcome({"description": "x", "assertions": []}) is None
    parsed = validate_expected_outcome(
        {"description": "results shown", "assertions": [{"type": "text_present", "value": "Results"}]}
    )
    assert parsed and parsed["assertions"][0]["type"] == "text_present"


def test_get_path_nested():
    data = {"a": {"b": [{"c": 5}]}}
    found, value = get_path(data, "a.b.0.c")
    assert found and value == 5
    assert get_path(data, "a.b.1.c") == (False, None)
    assert get_path(data, "missing") == (False, None)


@pytest.mark.asyncio
async def test_evaluate_page_assertions():
    engine = VerificationEngine()
    controller = FakeController()
    report = await engine.evaluate_assertions(
        [
            {"type": "url_contains", "value": "q=mouse"},
            {"type": "url_matches", "pattern": r"/shop\?q=\w+"},
            {"type": "title_contains", "value": "shop"},
            {"type": "text_present", "value": "Mechanical Keyboard"},
            {"type": "text_absent", "value": "Error"},
            {"type": "element_exists", "role": "button"},
            {"type": "element_count_at_least", "selector": ".product-card", "count": 1},
        ],
        controller=controller,
    )
    assert report.passed
    assert report.outcome == VerificationOutcome.SUCCESS
    assert all(item["passed"] for item in report.results)


@pytest.mark.asyncio
async def test_evaluate_assertions_failures_and_data_context():
    engine = VerificationEngine()
    controller = FakeController(text="Something else")
    report = await engine.evaluate_assertions(
        [
            {"type": "text_present", "value": "Missing text"},
            {"type": "field_equals", "path": "product.price", "value": "$10"},
            {"type": "field_contains", "path": "product.name", "value": "mon"},
            {"type": "field_present", "path": "product.model"},
            {"type": "saved_count_at_least", "count": 2},
            {"type": "saved_field_value_count_at_least", "field": "remote", "equals": "yes", "count": 2},
            {"type": "saved_field_contains_count_at_least", "field": "title", "contains": "python", "count": 1},
            {"type": "saved_field_present_all", "field": "url"},
            {"type": "result_contains", "value": "conflict"},
        ],
        controller=controller,
        state={
            "extracted": {"product": {"name": "Monitor", "price": "$10", "model": "M1"}},
            "saved_results": [
                {"remote": True, "title": "Python Dev", "url": "http://x"},
                {"remote": "yes", "title": "Other", "url": "http://y"},
            ],
        },
    )
    assert not report.passed
    assert report.outcome == VerificationOutcome.RETRYABLE_FAILURE
    results = report.results
    # text_present fails (page is "Something else")
    assert not results[0]["passed"]
    # field assertions pass
    assert results[1]["passed"]
    assert results[2]["passed"]
    assert results[3]["passed"]
    # saved assertions pass with loose scalar normalization (True == "yes"? no: true vs yes differ)
    assert results[4]["passed"]
    # remote True vs equals "yes": normalized "true" != "yes", only second matches -> fails count 2
    assert not results[5]["passed"]
    assert results[6]["passed"]
    assert results[7]["passed"]
    # result_contains conflict not in data -> fails
    assert not results[8]["passed"]


@pytest.mark.asyncio
async def test_action_verification_fill_click_navigate_save():
    engine = VerificationEngine()
    controller = FakeController()
    state = {"saved_results": [], "extracted": {}}

    # Fill readback
    report = await engine.evaluate_action(
        action={"type": "fill", "ref": "e1", "value": "abc"},
        expected_outcome=None,
        execution_result={"value": "abc", "value_masked": False},
        pre_observation={"url": "u", "title": "", "text": "", "elements": []},
        post_observation={"url": "u", "title": "", "text": "", "elements": []},
        controller=controller,
        state=state,
    )
    assert report.passed
    report = await engine.evaluate_action(
        action={"type": "fill", "ref": "e1", "value": "abc"},
        expected_outcome=None,
        execution_result={"value": "abx", "value_masked": False},
        pre_observation={"url": "u", "title": "", "text": "", "elements": []},
        post_observation={"url": "u", "title": "", "text": "", "elements": []},
        controller=controller,
        state=state,
    )
    assert not report.passed

    # Navigate HTTP status
    report = await engine.evaluate_action(
        action={"type": "navigate", "url": "http://localhost/x"},
        expected_outcome=None,
        execution_result={"status": 404, "url": "http://localhost/x"},
        pre_observation={"elements": []},
        post_observation={"url": "http://localhost/x", "elements": []},
        controller=controller,
        state=state,
    )
    assert not report.passed

    # Click without expected outcome: state must change
    before = {"url": "http://a", "title": "A", "text": "x", "elements": [{"ref": "e1", "role": "button", "name": "Go"}]}
    same = dict(before)
    changed = {"url": "http://b", "title": "B", "text": "y", "elements": []}
    report = await engine.evaluate_action(
        action={"type": "click", "ref": "e1"},
        expected_outcome=None,
        execution_result={},
        pre_observation=before,
        post_observation=same,
        controller=controller,
        state=state,
    )
    assert not report.passed
    report = await engine.evaluate_action(
        action={"type": "click", "ref": "e1"},
        expected_outcome=None,
        execution_result={},
        pre_observation=before,
        post_observation=changed,
        controller=controller,
        state=state,
    )
    assert report.passed

    # Click with expected assertion
    report = await engine.evaluate_action(
        action={"type": "click", "ref": "e1"},
        expected_outcome={"description": "", "assertions": [{"type": "text_present", "value": "Mechanical"}]},
        execution_result={},
        pre_observation=before,
        post_observation=changed,
        controller=controller,
        state=state,
    )
    assert report.passed

    # Save results
    report = await engine.evaluate_action(
        action={"type": "save_results", "items": [{"a": 1}, {"a": 2}]},
        expected_outcome=None,
        execution_result={"added": 2, "saved_count": 2},
        pre_observation=before,
        post_observation=before,
        controller=controller,
        state=state,
    )
    assert report.passed

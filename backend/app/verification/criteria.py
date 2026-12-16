"""Machine-checkable success criteria / assertion schemas."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator


class CriteriaValidationError(ValueError):
    pass


class AssertionBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = None


class UrlContains(AssertionBase):
    type: Literal["url_contains"]
    value: str = Field(min_length=1)


class UrlMatches(AssertionBase):
    type: Literal["url_matches"]
    pattern: str = Field(min_length=1, max_length=300)


class TitleContains(AssertionBase):
    type: Literal["title_contains"]
    value: str = Field(min_length=1)


class TextPresent(AssertionBase):
    type: Literal["text_present"]
    value: str = Field(min_length=1)


class TextAbsent(AssertionBase):
    type: Literal["text_absent"]
    value: str = Field(min_length=1)


class ElementExists(AssertionBase):
    type: Literal["element_exists"]
    role: str | None = None
    name: str | None = None
    selector: str | None = None

    @model_validator(mode="after")
    def _require_locator(self) -> "ElementExists":
        if not self.selector and not self.role:
            raise ValueError("element_exists requires either 'selector' or 'role' (with optional 'name')")
        return self


class ElementCountAtLeast(AssertionBase):
    type: Literal["element_count_at_least"]
    role: str | None = None
    name: str | None = None
    selector: str | None = None
    count: int = Field(ge=1)

    @model_validator(mode="after")
    def _require_locator(self) -> "ElementCountAtLeast":
        if not self.selector and not self.role:
            raise ValueError(
                "element_count_at_least requires either 'selector' or 'role' (with optional 'name')"
            )
        return self


class FieldEquals(AssertionBase):
    type: Literal["field_equals"]
    path: str = Field(min_length=1)
    value: Any


class FieldPresent(AssertionBase):
    type: Literal["field_present"]
    path: str = Field(min_length=1)


class FieldContains(AssertionBase):
    type: Literal["field_contains"]
    path: str = Field(min_length=1)
    value: str = Field(min_length=1)


class SavedCountAtLeast(AssertionBase):
    type: Literal["saved_count_at_least"]
    count: int = Field(ge=1)


class SavedFieldValueCountAtLeast(AssertionBase):
    type: Literal["saved_field_value_count_at_least"]
    field: str = Field(min_length=1)
    equals: Any
    count: int = Field(ge=1)


class SavedFieldContainsCountAtLeast(AssertionBase):
    type: Literal["saved_field_contains_count_at_least"]
    field: str = Field(min_length=1)
    contains: str = Field(min_length=1)
    count: int = Field(ge=1)


class SavedFieldPresentAll(AssertionBase):
    type: Literal["saved_field_present_all"]
    field: str = Field(min_length=1)


class ResultContains(AssertionBase):
    type: Literal["result_contains"]
    value: str = Field(min_length=1)


class DownloadCountAtLeast(AssertionBase):
    type: Literal["download_count_at_least"]
    count: int = Field(ge=1)


class DownloadFilenameContains(AssertionBase):
    type: Literal["download_filename_contains"]
    value: str = Field(min_length=1)


class DownloadFileExists(AssertionBase):
    type: Literal["download_file_exists"]
    filename_contains: str | None = None


class DialogSeen(AssertionBase):
    type: Literal["dialog_seen"]
    dialog_type: Literal["alert", "confirm", "prompt", "beforeunload"] | None = None
    message_contains: str | None = None


Assertion = Annotated[
    Union[
        UrlContains,
        UrlMatches,
        TitleContains,
        TextPresent,
        TextAbsent,
        ElementExists,
        ElementCountAtLeast,
        FieldEquals,
        FieldPresent,
        FieldContains,
        SavedCountAtLeast,
        SavedFieldValueCountAtLeast,
        SavedFieldContainsCountAtLeast,
        SavedFieldPresentAll,
        ResultContains,
        DownloadCountAtLeast,
        DownloadFilenameContains,
        DownloadFileExists,
        DialogSeen,
    ],
    Field(discriminator="type"),
]

_ASSERTION_ADAPTER: TypeAdapter[Assertion] = TypeAdapter(Assertion)

ASSERTION_TYPES: list[str] = [
    "url_contains {value}",
    "url_matches {pattern}",
    "title_contains {value}",
    "text_present {value}",
    "text_absent {value}",
    "element_exists {selector} OR {role, name?}",
    "element_count_at_least {selector OR role/name, count}",
    "field_equals {path, value}",
    "field_present {path}",
    "field_contains {path, value}",
    "saved_count_at_least {count}",
    "saved_field_value_count_at_least {field, equals, count}",
    "saved_field_contains_count_at_least {field, contains, count}",
    "saved_field_present_all {field}",
    "result_contains {value}",
    "download_count_at_least {count}",
    "download_filename_contains {value}",
    "download_file_exists {filename_contains?}",
    "dialog_seen {dialog_type?, message_contains?}",
]


def validate_assertion(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise CriteriaValidationError(f"Assertion must be an object, got {type(raw).__name__}")
    try:
        model = _ASSERTION_ADAPTER.validate_python(raw)
    except Exception as exc:  # noqa: BLE001
        raise CriteriaValidationError(f"Invalid assertion: {exc}") from exc
    return model.model_dump(exclude_none=True)


def validate_criteria(raw: Any, *, allow_empty: bool = False, max_items: int = 20) -> list[dict[str, Any]]:
    if raw is None:
        if allow_empty:
            return []
        raise CriteriaValidationError("Success criteria must be provided as a non-empty list")
    if not isinstance(raw, list):
        raise CriteriaValidationError("Success criteria must be a list of assertion objects")
    if not raw and not allow_empty:
        raise CriteriaValidationError("Success criteria must contain at least one assertion")
    if len(raw) > max_items:
        raise CriteriaValidationError(f"Too many success criteria assertions (max {max_items})")
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        try:
            normalized.append(validate_assertion(item))
        except CriteriaValidationError as exc:
            raise CriteriaValidationError(f"assertion[{index}]: {exc}") from exc
    return normalized


def validate_expected_outcome(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise CriteriaValidationError("expected_outcome must be an object or null")
    assertions_raw = raw.get("assertions")
    if assertions_raw in (None, []):
        return None
    assertions = validate_criteria(assertions_raw, allow_empty=True, max_items=10)
    if not assertions:
        return None
    description = str(raw.get("description") or "").strip()[:500]
    return {"description": description, "assertions": assertions}


def assertion_schema_hint() -> str:
    return "\n".join(f"- {line}" for line in ASSERTION_TYPES)

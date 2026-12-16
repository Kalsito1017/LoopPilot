"""Shared domain enums for LoopPilot."""

from enum import StrEnum


class TaskStatus(StrEnum):
    CREATED = "CREATED"
    PLANNING = "PLANNING"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    NEEDS_HUMAN = "NEEDS_HUMAN"
    CANCELLED = "CANCELLED"


TERMINAL_STATUSES = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}


class FailureCategory(StrEnum):
    MODEL_ERROR = "MODEL_ERROR"
    BROWSER_ERROR = "BROWSER_ERROR"
    NETWORK_ERROR = "NETWORK_ERROR"
    TIMEOUT = "TIMEOUT"
    INVALID_ACTION = "INVALID_ACTION"
    VERIFICATION_FAILURE = "VERIFICATION_FAILURE"
    CONTEXT_LIMIT = "CONTEXT_LIMIT"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    SAFETY_VIOLATION = "SAFETY_VIOLATION"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class VerificationOutcome(StrEnum):
    SUCCESS = "SUCCESS"
    RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"
    UNEXPECTED_STATE = "UNEXPECTED_STATE"
    NEEDS_HUMAN = "NEEDS_HUMAN"


class RecoveryStrategy(StrEnum):
    RETRY = "RETRY"
    REINSPECT = "REINSPECT"
    FIND_ALTERNATIVE_SELECTOR = "FIND_ALTERNATIVE_SELECTOR"
    REPLAN = "REPLAN"
    RETURN_TO_SAFE_STATE = "RETURN_TO_SAFE_STATE"
    REQUEST_HUMAN = "REQUEST_HUMAN"
    STOP = "STOP"


class ApprovalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class HumanRequestStatus(StrEnum):
    PENDING = "PENDING"
    RESOLVED = "RESOLVED"
    CANCELLED = "CANCELLED"


class ActionType(StrEnum):
    NAVIGATE = "navigate"
    CLICK = "click"
    FILL = "fill"
    SELECT = "select"
    PRESS = "press"
    SCROLL = "scroll"
    WAIT = "wait"
    BACK = "back"
    UPLOAD = "upload"
    SWITCH_TAB = "switch_tab"
    CLOSE_TAB = "close_tab"
    REMEMBER = "remember"
    SAVE_RESULTS = "save_results"
    FINISH = "finish"
    REQUEST_HUMAN = "request_human"


BROWSER_ACTION_TYPES = {
    ActionType.NAVIGATE,
    ActionType.CLICK,
    ActionType.FILL,
    ActionType.SELECT,
    ActionType.PRESS,
    ActionType.SCROLL,
    ActionType.WAIT,
    ActionType.BACK,
    ActionType.UPLOAD,
    ActionType.SWITCH_TAB,
    ActionType.CLOSE_TAB,
}


class EventType(StrEnum):
    TASK_CREATED = "task_created"
    STATUS = "status"
    OBSERVATION = "observation"
    PLAN = "plan"
    DECISION = "decision"
    ACTION = "action"
    VERIFICATION = "verification"
    FAILURE = "failure"
    RECOVERY = "recovery"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_RESOLVED = "approval_resolved"
    HUMAN_REQUESTED = "human_requested"
    HUMAN_INPUT_RESOLVED = "human_input_resolved"
    BUDGET = "budget"
    CHECKPOINT = "checkpoint"
    FINAL = "final"
    LOG = "log"


class TaskEventType(StrEnum):
    """Alias kept for readability in API layers."""

    pass

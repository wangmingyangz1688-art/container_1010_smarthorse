"""User decisions are distinct from malformed model output and tool failures."""


class PlanningDecisionRequired(ValueError):
    def __init__(self, code, message, *, choices=(), diagnostics=None):
        super().__init__(message)
        self.code = code
        self.retryable = False
        self.kind = "decision"
        self.choices = list(choices)
        self.diagnostics = diagnostics or {}


class CandidateRequirementError(PlanningDecisionRequired):
    """A rejected candidate can be replaced without changing user requirements."""


class PlanningServiceError(ValueError):
    def __init__(self, code, message, retryable=True):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.kind = "service"


def failure_details(exc):
    return {"code": getattr(exc, "code", "change_failed"),
            "retryable": getattr(exc, "retryable", False),
            "kind": getattr(exc, "kind", "error"),
            "choices": getattr(exc, "choices", []),
            "diagnostics": getattr(exc, "diagnostics", {})}

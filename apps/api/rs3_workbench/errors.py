"""Domain errors. The API layer maps each to an HTTP status (see ``api/errors.py``)."""

from typing import Any


class WorkbenchError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class NotFoundError(WorkbenchError):
    status_code = 404
    code = "not_found"


class ConflictError(WorkbenchError):
    """The caller's view of a record is stale, or it lost a race."""

    status_code = 409
    code = "conflict"


class StaleVersionError(ConflictError):
    code = "stale_version"


class StalePreviewError(ConflictError):
    """What the caller approved is no longer what would happen."""

    code = "stale_preview"


class InvalidStateError(ConflictError):
    """The operation is well-formed but the record's current state forbids it."""

    code = "invalid_state"


class ValidationFailedError(WorkbenchError):
    status_code = 422
    code = "validation_failed"


class UnauthenticatedError(WorkbenchError):
    status_code = 401
    code = "unauthenticated"


class ForbiddenError(WorkbenchError):
    status_code = 403
    code = "forbidden"


class UpstreamError(WorkbenchError):
    """An upstream service failed or answered with an error payload (even on HTTP 200)."""

    status_code = 502
    code = "upstream_error"

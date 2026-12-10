"""User-facing error types and safe error payload formatting."""
from __future__ import annotations


class UserError(Exception):
    """Explicitly authored validation error safe to surface to callers."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def error_payload(exc: Exception) -> dict[str, str]:
    """Build a safe JSON-serializable error payload without leaking secrets or request data."""
    if isinstance(exc, (UserError, ValueError, OSError)):
        detail = (
            str(exc)
            if isinstance(exc, UserError)
            else "Invalid input, local file or network operation failed"
        )
        error_name = exc.code if isinstance(exc, UserError) and exc.code else type(exc).__name__
        return {"error": error_name, "detail": detail}
    return {
        "error": type(exc).__name__,
        "detail": "Operation failed; credentials and request details omitted",
    }

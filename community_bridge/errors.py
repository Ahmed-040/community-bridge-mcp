"""Business errors returned to callers (SPEC section 5)."""


class AppError(Exception):
    """An expected failure. Raising it rolls back the current transaction."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self) -> dict:
        body = {"code": self.code, "message": self.message}
        if self.details:
            body["details"] = self.details
        return body


class StartupError(Exception):
    """The server or reset command cannot run with this configuration."""

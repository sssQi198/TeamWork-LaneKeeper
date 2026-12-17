"""API errors shared by services, routes, and the CLI."""


class ApiError(Exception):
    """A request failed with the standard ``{"error": {"code", "message"}}`` body."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message

    def to_body(self) -> dict[str, dict[str, str]]:
        return {"error": {"code": self.code, "message": self.message}}


class DatabaseError(Exception):
    """The on-disk database could not be opened or upgraded."""

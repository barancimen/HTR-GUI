"""The error that routes turn into an answer with a readable message."""


class UserError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def not_found(what: str) -> UserError:
    return UserError(f"This {what} does not exist. It may have been deleted. Reload the page.", 404)

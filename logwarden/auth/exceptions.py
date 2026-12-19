class InvalidTokenError(Exception):
    pass


class InvalidCredentialsError(Exception):
    pass


class PermissionDeniedError(Exception):
    pass


class LoginRateLimitError(Exception):
    def __init__(self, retry_after: int):
        super().__init__("Too many login attempts")
        self.retry_after = retry_after


class SessionNotFoundError(Exception):
    pass

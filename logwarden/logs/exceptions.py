class LogParseError(ValueError):
    def __init__(self, line_number: int, reason: str):
        self.line_number = line_number
        self.reason = reason
        super().__init__(f"Invalid log at line {line_number}: {reason}")


class LogSourceError(Exception):
    """The configured source could not provide a readable log file."""

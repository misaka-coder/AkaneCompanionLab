"""Safe business failures shared by SDK adapters and domain services."""


class BilibiliError(RuntimeError):
    def __init__(self, reason: str, *, retryable: bool = False, details: dict | None = None):
        self.reason, self.retryable, self.details = reason, retryable, details or {}
        super().__init__(reason)

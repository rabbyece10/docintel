"""Errors that decide whether a job is retried or reported to the user."""


class DocumentError(Exception):
    """A problem with the document itself. Retrying will not help."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TransientError(Exception):
    """A temporary problem, such as an LLM timeout. The job should be retried."""


class RetryLater(Exception):
    """Tells the queue to run the same job again after a delay."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"Retry in {seconds} seconds")
        self.seconds = seconds

class ConflictError(Exception):
    """The requested turn conflicts with the workspace's current state."""


class ModelError(Exception):
    """A model stage failed. The message may be shown to the user."""

    def __init__(self, message="", *, reason="model_error"):
        super().__init__(message)
        self.reason = reason


class TemporaryModelError(ModelError):
    """The same model call can be attempted again without changing its input."""

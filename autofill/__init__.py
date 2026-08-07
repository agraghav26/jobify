"""Private Phase 5.5 reviewed-autofill services.

The package deliberately exposes persistence and protocol primitives only.  It
does not contain browser automation and no function submits an employer form.
"""

from .contracts import (
    AutofillAuthenticationError,
    AutofillConflictError,
    AutofillNotFoundError,
    AutofillStaleError,
    AutofillValidationError,
)

__all__ = [
    "AutofillAuthenticationError",
    "AutofillConflictError",
    "AutofillNotFoundError",
    "AutofillStaleError",
    "AutofillValidationError",
]

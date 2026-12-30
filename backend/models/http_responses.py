"""Common HTTP envelopes and OpenAPI declarations for transport errors."""

from pydantic import BaseModel


class PublicError(BaseModel):
    """Error response carrying a safe, client-facing message."""

    detail: str


class ValidationIssue(BaseModel):
    """Location and diagnosis of an invalid field."""

    loc: list[str | int]
    msg: str
    type: str


class ValidationFailure(BaseModel):
    """A list of invalid fields or a validation error for the whole request."""

    detail: list[ValidationIssue] | str


class LivenessResponse(BaseModel):
    """Readiness-independent status of the HTTP process."""

    status: str


class RootResponse(BaseModel):
    """Service identification returned at the root path."""

    message: str


ERROR_DESCRIPTIONS = {
    400: "The requested parameters cannot be used.",
    404: "The requested data could not be found.",
    409: "The requested operation conflicts with work already in progress.",
    429: "The caller exceeded the request rate limit.",
    500: "The server could not complete the request.",
    503: "A required data source, model or provider is unavailable.",
}


def public_errors(*codes: int) -> dict:
    """Declare the error envelope for the given HTTP statuses."""
    return {
        code: {"model": PublicError, "description": ERROR_DESCRIPTIONS[code]}
        for code in codes
    }


def streaming_content(media_type: str) -> dict:
    """Describe the wire content of an unbuffered text response."""
    return {200: {"content": {media_type: {"schema": {"type": "string"}}}}}

"""Shared API contract primitives."""

from pydantic import BaseModel, ConfigDict, Field


class StrictRequestModel(BaseModel):
    """Base model rejecting unknown request fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SafeResponseModel(BaseModel):
    """Base model forbidding leakage of undeclared internal fields."""

    model_config = ConfigDict(from_attributes=True, extra="ignore")


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class PaginationMeta(BaseModel):
    page: int = Field(ge=1)
    per_page: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
    has_next: bool

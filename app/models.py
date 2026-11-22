"""Request and response schemas for the public API."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class ApplicationInfo(BaseModel):
    name: str
    message: str


class HealthStatus(BaseModel):
    status: str


class VersionInfo(BaseModel):
    version: str
    git_sha: str
    environment: str


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    description: Annotated[str | None, Field(max_length=500)] = None


class Task(BaseModel):
    id: UUID
    title: str
    description: str | None
    completed: bool

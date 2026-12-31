"""HTTP routes for application status and demonstration tasks."""

import os
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status

from .config import Settings
from .models import ApplicationInfo, HealthStatus, Task, TaskCreate, VersionInfo
from .store import TaskStore

router = APIRouter()


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_store(request: Request) -> TaskStore:
    return request.app.state.task_store


@router.get("/", response_model=ApplicationInfo)
def get_application(
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApplicationInfo:
    return ApplicationInfo(
        name=settings.app_name, message="Engineering thesis REST API"
    )


@router.get("/health", response_model=HealthStatus)
def get_health() -> HealthStatus:
    if os.getenv("APP_READY", "true") != "true":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Application is not ready",
        )
    return HealthStatus(status="ok")


@router.get("/version", response_model=VersionInfo)
def get_version(settings: Annotated[Settings, Depends(get_settings)]) -> VersionInfo:
    return VersionInfo(
        version=settings.app_version,
        git_sha=settings.git_sha,
        environment=settings.app_env,
    )


@router.get("/tasks", response_model=list[Task])
def list_tasks(store: Annotated[TaskStore, Depends(get_store)]) -> list[Task]:
    return store.list_tasks()


@router.get("/tasks/{id}", response_model=Task)
def get_task(id: UUID, store: Annotated[TaskStore, Depends(get_store)]) -> Task:
    task = store.get_task(id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Task not found"
        )
    return task


@router.post("/tasks", response_model=Task, status_code=status.HTTP_201_CREATED)
def create_task(
    payload: TaskCreate, store: Annotated[TaskStore, Depends(get_store)]
) -> Task:
    return store.create_task(payload)

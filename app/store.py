"""Per-application, in-memory task storage."""

from uuid import UUID, uuid4

from .models import Task, TaskCreate


class TaskStore:
    def __init__(self) -> None:
        self._tasks: dict[UUID, Task] = {}

    def list_tasks(self) -> list[Task]:
        return list(self._tasks.values())

    def get_task(self, task_id: UUID) -> Task | None:
        return self._tasks.get(task_id)

    def create_task(self, payload: TaskCreate) -> Task:
        task = Task(id=uuid4(), **payload.model_dump(), completed=False)
        self._tasks[task.id] = task
        return task

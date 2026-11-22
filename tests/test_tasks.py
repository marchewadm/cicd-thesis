from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_tasks_initially_empty(client: TestClient) -> None:
    response = client.get("/tasks")
    assert response.status_code == 200
    assert response.json() == []


def test_create_and_read_task(client: TestClient) -> None:
    response = client.post(
        "/tasks",
        json={"title": "  Prepare deployment  ", "description": "Create image"},
    )
    assert response.status_code == 201
    task = response.json()
    assert UUID(task["id"]).version == 4
    assert task == {
        "id": task["id"],
        "title": "Prepare deployment",
        "description": "Create image",
        "completed": False,
    }
    assert client.get("/tasks").json() == [task]
    assert client.get(f"/tasks/{task['id']}").json() == task


def test_description_defaults_to_null(client: TestClient) -> None:
    response = client.post("/tasks", json={"title": "A task"})
    assert response.status_code == 201
    assert response.json()["description"] is None


def test_missing_task(client: TestClient) -> None:
    response = client.get(f"/tasks/{uuid4()}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Task not found"}


def test_invalid_uuid(client: TestClient) -> None:
    assert client.get("/tasks/not-a-uuid").status_code == 422


@pytest.mark.parametrize("title", ["", "  \t ", "a" * 101, 123])
def test_invalid_title(client: TestClient, title: object) -> None:
    assert client.post("/tasks", json={"title": title}).status_code == 422


def test_title_length_is_checked_after_trimming(client: TestClient) -> None:
    response = client.post("/tasks", json={"title": f"  {'a' * 100}  "})
    assert response.status_code == 201
    assert len(response.json()["title"]) == 100


def test_long_description(client: TestClient) -> None:
    assert (
        client.post("/tasks", json={"title": "A", "description": "a" * 501}).status_code
        == 422
    )


@pytest.mark.parametrize(
    "extra", [{"unknown": 1}, {"completed": True}, {"id": str(uuid4())}]
)
def test_unknown_input_fields(client: TestClient, extra: dict[str, object]) -> None:
    assert client.post("/tasks", json={"title": "A", **extra}).status_code == 422


def test_application_instances_have_independent_task_stores() -> None:
    with (
        TestClient(create_app(Settings())) as first,
        TestClient(create_app(Settings())) as second,
    ):
        assert first.post("/tasks", json={"title": "Only here"}).status_code == 201
        assert second.get("/tasks").json() == []

from fastapi.testclient import TestClient


def test_root(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.json() == {
        "name": "cicd-thesis-api",
        "message": "Engineering thesis REST API",
    }


def test_health_is_independent_of_tasks(client: TestClient) -> None:
    client.post("/tasks", json={"title": "A task"})
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_docs(client: TestClient) -> None:
    response = client.get("/docs")
    assert response.status_code == 200
    assert "Swagger UI" in response.text

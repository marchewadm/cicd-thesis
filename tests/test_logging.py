import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def read_records(capfd) -> list[dict[str, object]]:
    return [json.loads(line) for line in capfd.readouterr().out.splitlines()]


def test_request_log_fields_and_statuses(client: TestClient, capfd) -> None:
    assert client.get("/health").status_code == 200
    assert client.post("/tasks", json={"title": "A"}).status_code == 201
    assert client.get("/tasks/00000000-0000-4000-8000-000000000000").status_code == 404
    assert client.get("/tasks/invalid").status_code == 422
    records = read_records(capfd)
    assert len(records) == 4
    assert [item["status_code"] for item in records] == [200, 201, 404, 422]
    assert [item["path"] for item in records] == [
        "/health",
        "/tasks",
        "/tasks/{id}",
        "/tasks/{id}",
    ]
    for item in records:
        assert set(item) == {
            "timestamp",
            "level",
            "event",
            "method",
            "path",
            "status_code",
            "duration_ms",
            "git_sha",
        }
        assert datetime.fromisoformat(str(item["timestamp"])).tzinfo == UTC
        assert item["level"] == "INFO"
        assert item["event"] == "http_request"
        assert item["method"] in {"GET", "POST"}
        assert isinstance(item["duration_ms"], (int, float))
        assert item["duration_ms"] >= 0
        assert item["git_sha"] == "unknown"


def test_sensitive_request_data_is_absent(client: TestClient, capfd) -> None:
    marker = "sensitive-marker-2749"
    client.post(
        f"/tasks?token={marker}",
        json={"title": marker},
        headers={"Authorization": f"Bearer {marker}", "Cookie": f"session={marker}"},
    )
    client.get(f"/unknown/{marker}")
    output = capfd.readouterr().out
    assert marker not in output
    records = [json.loads(line) for line in output.splitlines()]
    assert len(records) == 2
    assert records[1]["path"] == "<unmatched>"
    assert records[1]["status_code"] == 404


def test_unhandled_exception_logs_one_sanitized_500(capfd) -> None:
    application = create_app(Settings())

    @application.get("/fails")
    def fails() -> None:
        raise RuntimeError("private-exception-marker")

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.get("/fails")
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal Server Error"}
    output = capfd.readouterr().out
    assert "private-exception-marker" not in output
    records = [json.loads(line) for line in output.splitlines()]
    assert len(records) == 1
    assert records[0]["path"] == "/fails"
    assert records[0]["status_code"] == 500


def test_configured_log_level_and_sha(capfd) -> None:
    with TestClient(
        create_app(Settings(log_level="WARNING", git_sha="c" * 40))
    ) as client:
        client.get("/version")
    record = read_records(capfd)[0]
    assert record["level"] == "WARNING"
    assert record["git_sha"] == "c" * 40


def test_invalid_log_level_fails_at_startup(monkeypatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "NOT_A_LEVEL")
    with pytest.raises(ValueError, match="Invalid LOG_LEVEL"):
        create_app()

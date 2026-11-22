from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_default_version(client: TestClient) -> None:
    response = client.get("/version")
    assert response.status_code == 200
    assert response.json() == {
        "version": "0.1.0",
        "git_sha": "unknown",
        "environment": "local",
    }


def test_overridden_version() -> None:
    settings = Settings(app_version="2.3.4", git_sha="a" * 40, app_env="dev")
    with TestClient(create_app(settings)) as client:
        assert client.get("/version").json() == {
            "version": "2.3.4",
            "git_sha": "a" * 40,
            "environment": "dev",
        }


def test_environment_configuration(monkeypatch) -> None:
    monkeypatch.setenv("APP_NAME", "custom-api")
    monkeypatch.setenv("APP_VERSION", "4.5.6")
    monkeypatch.setenv("GIT_SHA", "b" * 40)
    monkeypatch.setenv("APP_ENV", "test")
    with TestClient(create_app()) as client:
        assert client.get("/").json()["name"] == "custom-api"
        assert client.get("/version").json() == {
            "version": "4.5.6",
            "git_sha": "b" * 40,
            "environment": "test",
        }

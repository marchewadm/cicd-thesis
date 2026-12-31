"""FastAPI application factory and Uvicorn entry point."""

from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Settings
from .logging import RequestLoggingMiddleware
from .routes import router
from .store import TaskStore


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create an application with independent configuration and task state."""
    resolved_settings = settings if settings is not None else Settings.from_env()
    application = FastAPI(title=resolved_settings.app_name)
    application.state.settings = resolved_settings
    application.state.task_store = TaskStore()
    application.include_router(router)
    application.add_middleware(RequestLoggingMiddleware, settings=resolved_settings)
    return application


app = create_app()
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

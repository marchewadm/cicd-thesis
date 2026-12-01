"""Application configuration loaded from environment variables."""

# Deployment experiment revision: 05

import logging
import os
from dataclasses import dataclass

LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


@dataclass(frozen=True)
class Settings:
    app_name: str = "cicd-thesis-api"
    app_version: str = "0.1.0"
    git_sha: str = "unknown"
    app_env: str = "local"
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if self.log_level not in LOG_LEVELS:
            raise ValueError(f"Invalid LOG_LEVEL: {self.log_level!r}")

    @classmethod
    def from_env(cls) -> "Settings":
        """Load configuration once when an application instance is created."""
        return cls(
            app_name=os.getenv("APP_NAME", "cicd-thesis-api"),
            app_version=os.getenv("APP_VERSION", "0.1.0"),
            git_sha=os.getenv("GIT_SHA", "unknown"),
            app_env=os.getenv("APP_ENV", "local"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
        )

    @property
    def log_level_number(self) -> int:
        return LOG_LEVELS[self.log_level]

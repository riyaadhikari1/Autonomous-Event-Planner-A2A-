import asyncio
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "event-planner"
    app_version: str = "1.0.0"
    env: str = "development"
    debug: bool = False
    log_level: str = "INFO"
    host: str = "0.0.0.0"

    coordinator_port: int = 8000
    venue_port: int = 8001
    food_port: int = 8002
    budget_port: int = 8003
    schedule_port: int = 8004

    coordinator_url: str = "http://localhost:8000"
    venue_url: str = "http://localhost:8001"
    food_url: str = "http://localhost:8002"
    budget_url: str = "http://localhost:8003"
    schedule_url: str = "http://localhost:8004"

    google_api_key: str = ""
    llm_model: str = "gemini-2.0-flash"
    temperature: float = 0.1
    max_tokens: int = 2048

    langchain_tracing_v2: bool = False
    langchain_api_key: str = ""
    langchain_project: str = "event-planner"

    default_timeout: float = 30.0

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        v = v.upper()
        if v not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"Invalid log_level: {v}")
        return v

    @field_validator("temperature")
    @classmethod
    def validate_temperature(cls, v: float) -> float:
        if not 0.0 <= v <= 2.0:
            raise ValueError("temperature must be between 0.0 and 2.0")
        return v

    @field_validator("default_timeout")
    @classmethod
    def validate_timeout(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("default_timeout must be > 0")
        return v

    def validate_secrets(self) -> None:
        errors = []
        if not self.google_api_key or self.google_api_key == "your_google_api_key_here":
            errors.append("GOOGLE_API_KEY is missing or still set to placeholder")
        if errors:
            raise RuntimeError("Config validation failed:\n" + "\n".join(f"  - {e}" for e in errors))


class YAMLConfigManager:
    REGISTRY: dict[str, str] = {
        "agents":      "config/agents.yaml",
        "settings":    "config/settings.yaml",
        "events":      "config/events.yaml",
        "coordinator": "prompts/agents/coordinator.yaml",
        "venue":       "prompts/agents/venue.yaml",
        "food":        "prompts/agents/food.yaml",
        "budget":      "prompts/agents/budget.yaml",
        "schedule":    "prompts/agents/schedule.yaml",
    }

    def __init__(self, base_path: Path):
        self.base_path = base_path
        self._cache: dict[str, Any] = {}
        self._lock: asyncio.Lock | None = None

    def _get_lock(self) -> asyncio.Lock | None:
        if self._lock is None:
            try:
                asyncio.get_running_loop()
                self._lock = asyncio.Lock()
            except RuntimeError:
                return None
        return self._lock

    def load(self, name: str) -> dict[str, Any]:
        return self._read(name)

    async def aload(self, name: str) -> dict[str, Any]:
        lock = self._get_lock()
        if lock:
            async with lock:
                return self._read(name)
        return self._read(name)

    def _read(self, name: str) -> dict[str, Any]:
        if name not in self.REGISTRY:
            raise KeyError(f"Unknown config '{name}'. Available: {sorted(self.REGISTRY)}")
        if name in self._cache:
            return self._cache[name]
        path = self.base_path / self.REGISTRY[name]
        if not path.exists():
            raise FileNotFoundError(f"Missing config file: {path.resolve()}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            raise ValueError(f"Invalid YAML in {path}: {e}") from e
        self._cache[name] = data
        return data

    def reload(self, name: str) -> dict[str, Any]:
        self._cache.pop(name, None)
        return self.load(name)

    def preload_all(self) -> None:
        errors = []
        for name in self.REGISTRY:
            try:
                self.load(name)
            except Exception as e:
                errors.append(f"  - {name}: {e}")
        if errors:
            raise RuntimeError("Config preload failed:\n" + "\n".join(errors))

    def clear_cache(self) -> None:
        self._cache.clear()


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
config_manager = YAMLConfigManager(Path(__file__).parent.parent)
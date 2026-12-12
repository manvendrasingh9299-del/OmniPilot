"""Configuration loading: defaults < YAML file < .env < environment variables."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping

import yaml

from core.errors import ConfigError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKENDS = {"auto", "mock", "pyautogui"}
SCREENSHOT_MODES = {"never", "on_error", "always"}
OCR_ENGINES = {"auto", "tesseract", "vision"}
LLM_PROVIDERS = {"none", "ollama", "anthropic", "openai"}
BROWSER_CHANNELS = {"", "chrome", "msedge"}
KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}

_KINDS = {
    "backend": "str", "display_index": "int", "logs_dir": "path",
    "screenshot_dir": "path", "audit_log_path": "path", "stop_file": "path",
    "action_delay": "float", "move_duration": "float", "type_interval": "float", "key_delay": "float", "clipboard_restore_delay": "float",
    "approval_timeout": "float", "failsafe": "bool", "screenshot_after": "str",
    "allowed_apps": "list", "allowed_directories": "list",
    "extra_destructive_hotkeys": "hotkeys", "extra_restricted_patterns": "list",
    "ocr_engine": "str", "ocr_language": "str", "ocr_min_confidence": "float",
    "text_match_threshold": "float", "use_accessibility": "bool",
    "llm_provider": "str", "llm_model": "str", "llm_base_url": "str", "llm_timeout": "float",
    "llm_max_tokens": "int", "llm_temperature": "float", "llm_max_retries": "int",
    "llm_num_ctx": "int", "llm_use_vision": "bool", "agent_max_steps": "int",
    "agent_max_failures": "int", "agent_max_llm_calls": "int", "agent_max_elements": "int",
    "browser_headless": "bool", "browser_channel": "str", "browser_allowed_domains": "list",
    "browser_allow_private_hosts": "bool", "browser_download_dir": "path", "browser_timeout": "float",
}


def _as_path(value: Any) -> Path:
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def _coerce_env(name: str, raw: str) -> Any:
    kind = _KINDS[name]
    raw = raw.strip()
    if kind == "bool":
        if raw.lower() in {"1", "true", "yes", "on"}:
            return True
        if raw.lower() in {"0", "false", "no", "off"}:
            return False
        raise ConfigError(f"OPERATOR_{name.upper()}: expected a boolean, got {raw!r}")
    if kind in {"int", "float"}:
        try:
            return int(raw) if kind == "int" else float(raw)
        except ValueError as exc:
            raise ConfigError(f"OPERATOR_{name.upper()}: expected a number, got {raw!r}") from exc
    if kind == "list":
        return [item.strip() for item in raw.split(",") if item.strip()]
    if kind == "hotkeys":
        return [[k.strip() for k in combo.split("+")] for combo in raw.split(";") if combo.strip()]
    return raw


def _read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass
class Settings:
    """Validated runtime settings."""

    backend: str = "auto"
    display_index: int = 0
    logs_dir: Path = PROJECT_ROOT / "logs"
    screenshot_dir: Path | None = None
    audit_log_path: Path | None = None
    stop_file: Path | None = None
    action_delay: float = 0.3
    move_duration: float = 0.2
    type_interval: float = 0.02
    key_delay: float = 0.1
    clipboard_restore_delay: float = 0.6
    approval_timeout: float = 300.0
    failsafe: bool = True
    screenshot_after: str = "on_error"
    allowed_apps: list[str] = field(default_factory=list)
    allowed_directories: list[str] = field(default_factory=list)
    extra_destructive_hotkeys: list[list[str]] = field(default_factory=list)
    extra_restricted_patterns: list[str] = field(default_factory=list)
    ocr_engine: str = "auto"
    ocr_language: str = "eng"
    ocr_min_confidence: float = 40.0
    text_match_threshold: float = 0.8
    use_accessibility: bool = False
    llm_provider: str = "none"
    llm_model: str = ""
    llm_base_url: str = ""
    llm_timeout: float = 120.0
    llm_max_tokens: int = 1024
    llm_temperature: float = 0.0
    llm_max_retries: int = 2
    llm_num_ctx: int = 8192
    llm_use_vision: bool = False
    agent_max_steps: int = 25
    agent_max_failures: int = 3
    agent_max_llm_calls: int = 60
    agent_max_elements: int = 80
    browser_headless: bool = False
    browser_channel: str = ""
    browser_allowed_domains: list[str] = field(default_factory=list)
    browser_allow_private_hosts: bool = False
    browser_download_dir: Path | None = None
    browser_timeout: float = 15.0
    #: Never read from YAML; comes from the environment / .env only, and is hidden from repr().
    api_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        self.logs_dir = _as_path(self.logs_dir)
        self.screenshot_dir = _as_path(self.screenshot_dir or self.logs_dir / "screenshots")
        self.audit_log_path = _as_path(self.audit_log_path or self.logs_dir / "audit.jsonl")
        self.stop_file = _as_path(self.stop_file or self.logs_dir / "STOP")
        self.browser_download_dir = _as_path(self.browser_download_dir or self.logs_dir / "downloads")
        try:
            self.display_index = int(self.display_index)
            for name in ("action_delay", "move_duration", "type_interval", "approval_timeout", "key_delay", "clipboard_restore_delay"):
                setattr(self, name, float(getattr(self, name)))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"Invalid numeric setting: {exc}") from exc
        for name in ("action_delay", "move_duration", "type_interval", "approval_timeout",
                     "key_delay", "clipboard_restore_delay"):
            if getattr(self, name) < 0:
                raise ConfigError(f"{name} must be >= 0")
        if self.key_delay > 1 or self.clipboard_restore_delay > 5:
            raise ConfigError("key_delay must be <= 1 and clipboard_restore_delay <= 5 seconds")
        if self.display_index < 0:
            raise ConfigError("display_index must be >= 0")
        if self.backend not in BACKENDS:
            raise ConfigError(f"backend must be one of {sorted(BACKENDS)}, got {self.backend!r}")
        if self.screenshot_after not in SCREENSHOT_MODES:
            raise ConfigError(
                f"screenshot_after must be one of {sorted(SCREENSHOT_MODES)}, "
                f"got {self.screenshot_after!r}"
            )
        for name in ("failsafe", "use_accessibility"):
            if not isinstance(getattr(self, name), bool):
                raise ConfigError(f"{name} must be true or false")
        if self.ocr_engine not in OCR_ENGINES:
            raise ConfigError(f"ocr_engine must be one of {sorted(OCR_ENGINES)}, got {self.ocr_engine!r}")
        try:
            self.ocr_min_confidence = float(self.ocr_min_confidence)
            self.text_match_threshold = float(self.text_match_threshold)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"Invalid numeric setting: {exc}") from exc
        if not 0 <= self.ocr_min_confidence <= 100:
            raise ConfigError("ocr_min_confidence must be between 0 and 100")
        if self.llm_provider not in LLM_PROVIDERS:
            raise ConfigError(f"llm_provider must be one of {sorted(LLM_PROVIDERS)}, got {self.llm_provider!r}")
        try:
            self.llm_timeout = float(self.llm_timeout)
            self.llm_temperature = float(self.llm_temperature)
            for name in ("llm_max_tokens", "llm_max_retries", "llm_num_ctx", "agent_max_steps",
                         "agent_max_failures", "agent_max_llm_calls", "agent_max_elements"):
                setattr(self, name, int(getattr(self, name)))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"Invalid numeric setting: {exc}") from exc
        if not 1 <= self.llm_timeout <= 600:
            raise ConfigError("llm_timeout must be between 1 and 600 seconds")
        if not 0 <= self.llm_temperature <= 2:
            raise ConfigError("llm_temperature must be between 0 and 2")
        if not 0 <= self.llm_max_retries <= 5:
            raise ConfigError("llm_max_retries must be between 0 and 5")
        if not 16 <= self.llm_max_tokens <= 32000:
            raise ConfigError("llm_max_tokens must be between 16 and 32000")
        if not 1024 <= self.llm_num_ctx <= 262144:
            raise ConfigError("llm_num_ctx must be between 1024 and 262144")
        if not 1 <= self.agent_max_steps <= 200:
            raise ConfigError("agent_max_steps must be between 1 and 200")
        if not 1 <= self.agent_max_failures <= 20:
            raise ConfigError("agent_max_failures must be between 1 and 20")
        if not 1 <= self.agent_max_llm_calls <= 1000:
            raise ConfigError("agent_max_llm_calls must be between 1 and 1000")
        if not 10 <= self.agent_max_elements <= 500:
            raise ConfigError("agent_max_elements must be between 10 and 500")
        for name in ("browser_headless", "browser_allow_private_hosts"):
            if not isinstance(getattr(self, name), bool):
                raise ConfigError(f"{name} must be true or false")
        if self.browser_channel not in BROWSER_CHANNELS:
            raise ConfigError(f"browser_channel must be one of {sorted(BROWSER_CHANNELS)}, got {self.browser_channel!r}")
        try:
            self.browser_timeout = float(self.browser_timeout)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"Invalid browser_timeout: {exc}") from exc
        if not 1 <= self.browser_timeout <= 120:
            raise ConfigError("browser_timeout must be between 1 and 120 seconds")
        cleaned = []
        for domain in self.browser_allowed_domains:
            d = str(domain).strip().lower().lstrip(".")
            if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", d) or ".." in d:
                raise ConfigError(f"browser_allowed_domains: {domain!r} is not a bare domain name (no scheme, path or port)")
            cleaned.append(d)
        self.browser_allowed_domains = cleaned
        if not isinstance(self.llm_use_vision, bool):
            raise ConfigError("llm_use_vision must be true or false")
        if not 0.5 <= self.text_match_threshold <= 1.0:
            raise ConfigError("text_match_threshold must be between 0.5 and 1.0")

    @classmethod
    def load(
        cls,
        config_path: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        dotenv_path: str | Path | None = None,
    ) -> "Settings":
        """Load settings from YAML, then ``.env``, then environment variables."""
        process_env = dict(os.environ if env is None else env)
        dotenv = _read_dotenv(Path(dotenv_path) if dotenv_path else PROJECT_ROOT / ".env")
        merged_env = {**dotenv, **process_env}

        yaml_path = Path(
            config_path or merged_env.get("OPERATOR_CONFIG") or PROJECT_ROOT / "config" / "default.yaml"
        )
        data: dict[str, Any] = {}
        if yaml_path.is_file():
            loaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            if not isinstance(loaded, dict):
                raise ConfigError(f"{yaml_path}: top level must be a mapping")
            unknown = set(loaded) - {f.name for f in fields(cls)}
            if unknown:
                raise ConfigError(f"{yaml_path}: unknown setting(s): {', '.join(sorted(unknown))}")
            if "api_key" in loaded:
                raise ConfigError(
                    f"{yaml_path}: never put API keys in a config file; set ANTHROPIC_API_KEY / "
                    "OPENAI_API_KEY (or OPERATOR_LLM_API_KEY) in the environment or .env")
            data.update(loaded)
        elif config_path:
            raise ConfigError(f"Config file not found: {yaml_path}")

        for name in _KINDS:
            key = f"OPERATOR_{name.upper()}"
            if key in merged_env:
                data[name] = _coerce_env(name, merged_env[key])
        provider = data.get("llm_provider", "none")
        key = merged_env.get("OPERATOR_LLM_API_KEY") or merged_env.get(KEY_ENV.get(provider, ""), "")
        if key:
            data["api_key"] = key
        return cls(**data)

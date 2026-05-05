"""Configuration loading with environment variable interpolation."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from sooperdb_mcp.types import ConnectionConfig, DefaultsConfig, SooperDBConfig


# Pattern to match ${VAR_NAME} in config values
_ENV_VAR_PATTERN = re.compile(r"\$\{([^}]+)\}")


def _interpolate_env_vars(value: str) -> str:
    """Replace ${VAR_NAME} references in a string with environment variable values."""

    def _replace(match: re.Match) -> str:
        var_name = match.group(1)
        env_value = os.environ.get(var_name)
        if env_value is None:
            raise ValueError(
                f"Environment variable '{var_name}' referenced in config but not set"
            )
        return env_value

    return _ENV_VAR_PATTERN.sub(_replace, value)


def _interpolate_recursive(obj: object) -> object:
    """Recursively interpolate environment variables in a config structure."""
    if isinstance(obj, str):
        return _interpolate_env_vars(obj)
    elif isinstance(obj, dict):
        return {k: _interpolate_recursive(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_interpolate_recursive(item) for item in obj]
    return obj


def _apply_defaults(
    config: SooperDBConfig,
) -> SooperDBConfig:
    """Apply global defaults to connections that don't override them."""
    defaults = config.defaults
    for conn in config.connections:
        # Only override options that were not explicitly set in the connection config.
        # We check against the ConnectionOptions defaults vs the global defaults.
        if conn.options.max_rows == 100 and defaults.max_rows != 100:
            conn.options.max_rows = defaults.max_rows
        if conn.options.timeout_seconds == 30 and defaults.timeout_seconds != 30:
            conn.options.timeout_seconds = defaults.timeout_seconds
        # Access mode: if connection didn't explicitly set it, use global default
        # (Pydantic defaults to READONLY, same as our global default, so this is mostly a no-op
        # unless the user set a different global default)
    return config


def load_config(config_path: str | None = None) -> SooperDBConfig:
    """Load and validate the sooperdb-mcp configuration.

    Resolution order:
    1. Explicit config_path argument
    2. SOOPERDB_CONFIG environment variable
    3. ./sooperdb-config.json in the current directory
    """
    if config_path is None:
        config_path = os.environ.get("SOOPERDB_CONFIG")

    if config_path is None:
        # Try current directory
        default_path = Path.cwd() / "sooperdb-config.json"
        if default_path.exists():
            config_path = str(default_path)

    if config_path is None:
        raise FileNotFoundError(
            "No configuration found. Set SOOPERDB_CONFIG environment variable "
            "or create sooperdb-config.json in the current directory."
        )

    config_file = Path(config_path).expanduser().resolve()
    if not config_file.exists():
        raise FileNotFoundError(f"Config file not found: {config_file}")

    raw = json.loads(config_file.read_text(encoding="utf-8"))

    # Interpolate environment variables throughout the config
    interpolated = _interpolate_recursive(raw)

    # Parse and validate with Pydantic
    config = SooperDBConfig.model_validate(interpolated)

    # Apply global defaults
    config = _apply_defaults(config)

    return config

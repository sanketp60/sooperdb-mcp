"""Pydantic models for sooperdb-mcp configuration and results."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class AccessMode(str, Enum):
    READONLY = "readonly"
    READWRITE = "readwrite"


class ConnectionType(str, Enum):
    POSTGRESQL = "postgresql"
    MONGODB = "mongodb"
    BIGQUERY = "bigquery"
    GCS = "gcs"


# Short prefixes used in tool names
TYPE_PREFIX: dict[str, str] = {
    "postgresql": "pg",
    "mongodb": "mongo",
    "bigquery": "bq",
    "gcs": "gcs",
}


class SSHConfig(BaseModel):
    """SSH tunnel configuration for connections behind bastion hosts."""

    host: str = Field(description="SSH bastion/jump host address")
    port: int = Field(default=22, description="SSH port")
    user: str = Field(description="SSH username")
    key_file: str | None = Field(
        default=None, description="Path to private key file. Supports ${VAR} interpolation."
    )
    key_passphrase: str | None = Field(
        default=None, description="Passphrase for encrypted key. Supports ${VAR} interpolation."
    )


class ConnectionOptions(BaseModel):
    """Per-connection options with sensible defaults."""

    max_rows: int = Field(default=100, ge=1, le=10000, description="Max rows returned per query")
    timeout_seconds: int = Field(default=30, ge=1, le=300, description="Query/operation timeout")
    schema_: str = Field(
        default="public", alias="schema", description="Default schema (PostgreSQL only)"
    )
    max_file_size_mb: int = Field(default=10, ge=1, le=100, description="Max file size to read (GCS only)")

    model_config = {"populate_by_name": True}


class ConnectionConfig(BaseModel):
    """Configuration for a single database/storage connection."""

    name: str = Field(description="Unique connection name, used in tool prefixes")
    type: ConnectionType = Field(description="Backend type")
    access: AccessMode = Field(default=AccessMode.READONLY, description="Access level")

    # Connection details (type-specific, at least one required)
    connection_string: str | None = Field(
        default=None, description="Connection URI (PostgreSQL, MongoDB)"
    )
    database: str | None = Field(default=None, description="Database name (MongoDB)")
    project_id: str | None = Field(default=None, description="GCP project ID (BigQuery, GCS)")

    # Optional SSH tunnel (PostgreSQL and MongoDB only)
    ssh: SSHConfig | None = Field(default=None, description="SSH tunnel config")

    # Per-connection options
    options: ConnectionOptions = Field(default_factory=ConnectionOptions)

    @model_validator(mode="after")
    def validate_type_specific_fields(self) -> "ConnectionConfig":
        if self.type in (ConnectionType.POSTGRESQL, ConnectionType.MONGODB):
            if not self.connection_string:
                raise ValueError(
                    f"connection_string is required for {self.type.value} connections"
                )
        if self.type == ConnectionType.MONGODB:
            if not self.database:
                raise ValueError("database is required for mongodb connections")
        if self.type in (ConnectionType.BIGQUERY, ConnectionType.GCS):
            if not self.project_id:
                raise ValueError(
                    f"project_id is required for {self.type.value} connections"
                )
            if self.ssh:
                raise ValueError(
                    f"SSH tunneling is not supported for {self.type.value} connections"
                )
        return self

    @property
    def tool_prefix(self) -> str:
        """Tool name prefix, e.g. 'pg_prod' or 'mongo_analytics'."""
        return f"{TYPE_PREFIX[self.type.value]}_{self.name}"


class DefaultsConfig(BaseModel):
    """Global defaults that can be overridden per connection."""

    max_rows: int = Field(default=100, ge=1, le=10000)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    access: AccessMode = Field(default=AccessMode.READONLY)


class SooperDBConfig(BaseModel):
    """Root configuration model."""

    connections: list[ConnectionConfig] = Field(
        description="List of database/storage connections"
    )
    defaults: DefaultsConfig = Field(default_factory=DefaultsConfig)

    @model_validator(mode="after")
    def validate_unique_names(self) -> "SooperDBConfig":
        names = [c.name for c in self.connections]
        if len(names) != len(set(names)):
            dupes = [n for n in names if names.count(n) > 1]
            raise ValueError(f"Duplicate connection names: {set(dupes)}")

        # Check for tool_prefix collisions (e.g., two PG connections named the same)
        prefixes = [c.tool_prefix for c in self.connections]
        if len(prefixes) != len(set(prefixes)):
            dupes = [p for p in prefixes if prefixes.count(p) > 1]
            raise ValueError(f"Duplicate tool prefixes: {set(dupes)}")

        return self


class QueryResult(BaseModel):
    """Structured result from a database query."""

    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    total_count: int | None = None
    truncated: bool = False
    query: str = ""
    connection_name: str = ""
    access_mode: str = ""

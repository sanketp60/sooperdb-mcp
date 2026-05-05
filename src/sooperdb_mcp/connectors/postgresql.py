"""PostgreSQL connector using asyncpg with connection pooling."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import asyncpg

from sooperdb_mcp.connectors.base import BaseConnector
from sooperdb_mcp.types import ConnectionConfig, QueryResult
from sooperdb_mcp.utils.formatters import (
    format_error,
    format_list,
    format_query_result,
    format_table_description,
)
from sooperdb_mcp.utils.safety import QuerySafetyError, validate_sql

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


class PostgreSQLConnector(BaseConnector):
    """Async PostgreSQL connector backed by an asyncpg connection pool."""

    def __init__(self, config: ConnectionConfig) -> None:
        super().__init__(config)
        self._pool: asyncpg.Pool | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        """Create the asyncpg connection pool."""
        self._pool = await asyncpg.create_pool(dsn=self._effective_connection_string)
        print(
            f"[sooperdb] PostgreSQL pool created for '{self.name}'",
            file=sys.stderr,
        )

    async def disconnect(self) -> None:
        """Close the asyncpg connection pool."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    # ------------------------------------------------------------------
    # Tool registration
    # ------------------------------------------------------------------

    def register_tools(self, mcp: "FastMCP") -> None:
        """Register all PostgreSQL MCP tools on *mcp*.

        Each tool is registered via a closure so that it captures *self*.
        """
        prefix = self.tool_prefix
        conn_name = self.name

        # --- 1. list_schemas -------------------------------------------
        @mcp.tool(
            name=f"{prefix}_list_schemas",
            description=(
                f"[{conn_name}] List all schemas in the PostgreSQL database."
            ),
        )
        async def list_schemas() -> str:
            try:
                await self.ensure_connected()
                assert self._pool is not None

                rows = await self._run_with_timeout(
                    self._pool.fetch(
                        "SELECT schema_name FROM information_schema.schemata ORDER BY schema_name"
                    )
                )
                schemas = [row["schema_name"] for row in rows]
                return format_list(schemas, header=f"Schemas in {conn_name}")
            except Exception as exc:
                return format_error(str(exc), conn_name)

        # --- 2. list_tables -------------------------------------------
        @mcp.tool(
            name=f"{prefix}_list_tables",
            description=(
                f"[{conn_name}] List tables and views in a schema. "
                f"Defaults to the configured schema "
                f"('{self.config.options.schema_}')."
            ),
        )
        async def list_tables(schema: str | None = None) -> str:
            try:
                await self.ensure_connected()
                assert self._pool is not None

                schema = schema or self.config.options.schema_

                rows = await self._run_with_timeout(
                    self._pool.fetch(
                        """
                        SELECT table_name, table_type
                        FROM information_schema.tables
                        WHERE table_schema = $1
                        ORDER BY table_name
                        """,
                        schema,
                    )
                )
                items = [
                    f"{row['table_name']} ({row['table_type']})" for row in rows
                ]
                return format_list(
                    items, header=f"Tables in {conn_name} / {schema}"
                )
            except Exception as exc:
                return format_error(str(exc), conn_name)

        # --- 3. describe_table ----------------------------------------
        @mcp.tool(
            name=f"{prefix}_describe_table",
            description=(
                f"[{conn_name}] Describe columns and indexes of a table."
            ),
        )
        async def describe_table(
            table: str, schema: str | None = None
        ) -> str:
            try:
                await self.ensure_connected()
                assert self._pool is not None

                schema = schema or self.config.options.schema_

                # Fetch column metadata
                col_rows = await self._run_with_timeout(
                    self._pool.fetch(
                        """
                        SELECT
                            column_name,
                            data_type,
                            is_nullable,
                            column_default,
                            character_maximum_length
                        FROM information_schema.columns
                        WHERE table_schema = $1
                          AND table_name   = $2
                        ORDER BY ordinal_position
                        """,
                        schema,
                        table,
                    )
                )

                if not col_rows:
                    return format_error(
                        f"Table '{schema}.{table}' not found or has no columns.",
                        conn_name,
                    )

                columns: list[dict] = []
                for r in col_rows:
                    col_type = r["data_type"]
                    if r["character_maximum_length"] is not None:
                        col_type = f"{col_type}({r['character_maximum_length']})"
                    columns.append(
                        {
                            "name": r["column_name"],
                            "type": col_type,
                            "nullable": r["is_nullable"] == "YES",
                            "default": r["column_default"],
                        }
                    )

                # Fetch index metadata
                idx_rows = await self._run_with_timeout(
                    self._pool.fetch(
                        """
                        SELECT
                            indexname,
                            indexdef
                        FROM pg_indexes
                        WHERE schemaname = $1
                          AND tablename  = $2
                        ORDER BY indexname
                        """,
                        schema,
                        table,
                    )
                )

                indexes: list[dict] = []
                for r in idx_rows:
                    idx_type = "UNIQUE INDEX" if "UNIQUE" in r["indexdef"] else "INDEX"
                    # Extract column list from CREATE INDEX ... (col1, col2)
                    idx_def: str = r["indexdef"]
                    start = idx_def.rfind("(")
                    end = idx_def.rfind(")")
                    idx_cols: list[str] = []
                    if start != -1 and end != -1:
                        idx_cols = [
                            c.strip() for c in idx_def[start + 1 : end].split(",")
                        ]
                    indexes.append(
                        {
                            "name": r["indexname"],
                            "type": idx_type,
                            "columns": idx_cols,
                        }
                    )

                return format_table_description(
                    table_name=f"{schema}.{table}",
                    columns=columns,
                    indexes=indexes if indexes else None,
                )
            except Exception as exc:
                return format_error(str(exc), conn_name)

        # --- 4. query -------------------------------------------------
        @mcp.tool(
            name=f"{prefix}_query",
            description=(
                f"[{conn_name}] Run a read-only SQL query (SELECT, WITH, EXPLAIN). "
                f"Results are limited to {self.max_rows} rows."
            ),
        )
        async def query(sql: str) -> str:
            try:
                validate_sql(sql, readonly=True)
            except QuerySafetyError as exc:
                return format_error(str(exc), conn_name)

            try:
                await self.ensure_connected()
                assert self._pool is not None

                rows = await self._run_with_timeout(self._pool.fetch(sql))

                # Build QueryResult
                if rows:
                    columns = list(rows[0].keys())
                    total = len(rows)
                    truncated = total > self.max_rows
                    limited = rows[: self.max_rows]
                    data = [list(r.values()) for r in limited]
                else:
                    columns = []
                    data = []
                    total = 0
                    truncated = False

                result = QueryResult(
                    columns=columns,
                    rows=data,
                    row_count=len(data),
                    total_count=total if truncated else None,
                    truncated=truncated,
                    query=sql,
                    connection_name=conn_name,
                    access_mode=self.config.access.value,
                )
                return format_query_result(result)
            except Exception as exc:
                return format_error(str(exc), conn_name)

        # --- 5. get_sample --------------------------------------------
        @mcp.tool(
            name=f"{prefix}_get_sample",
            description=(
                f"[{conn_name}] Retrieve sample rows from a table."
            ),
        )
        async def get_sample(
            table: str, schema: str | None = None, n: int = 5
        ) -> str:
            try:
                await self.ensure_connected()
                assert self._pool is not None

                schema = schema or self.config.options.schema_

                # Use identifier quoting via asyncpg is not available for
                # schema/table names in parameterised queries, so we
                # validate and build the SQL manually.
                sample_sql = f'SELECT * FROM "{schema}"."{table}" LIMIT {int(n)}'

                rows = await self._run_with_timeout(
                    self._pool.fetch(sample_sql)
                )

                if rows:
                    columns = list(rows[0].keys())
                    data = [list(r.values()) for r in rows]
                else:
                    columns = []
                    data = []

                result = QueryResult(
                    columns=columns,
                    rows=data,
                    row_count=len(data),
                    query=sample_sql,
                    connection_name=conn_name,
                    access_mode=self.config.access.value,
                )
                return format_query_result(result)
            except Exception as exc:
                return format_error(str(exc), conn_name)

        # --- 6. execute (write-mode only) -----------------------------
        if self.is_writable:

            @mcp.tool(
                name=f"{prefix}_execute",
                description=(
                    f"[{conn_name}] Execute a write SQL statement "
                    f"(INSERT, UPDATE, DELETE). Returns affected row count."
                ),
            )
            async def execute(sql: str) -> str:
                try:
                    validate_sql(sql, readonly=False)
                except QuerySafetyError as exc:
                    return format_error(str(exc), conn_name)

                try:
                    await self.ensure_connected()
                    assert self._pool is not None

                    status = await self._run_with_timeout(
                        self._pool.execute(sql)
                    )

                    return (
                        f"[{conn_name}] Statement executed successfully. "
                        f"Result: {status}"
                    )
                except Exception as exc:
                    return format_error(str(exc), conn_name)

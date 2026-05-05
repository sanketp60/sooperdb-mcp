"""BigQuery connector for sooperdb-mcp."""

from __future__ import annotations

import asyncio
import json
import sys
from typing import TYPE_CHECKING, Any

from google.cloud import bigquery
from google.cloud.bigquery import QueryJobConfig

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


class BigQueryConnector(BaseConnector):
    """Connector for Google BigQuery using Application Default Credentials."""

    def __init__(self, config: ConnectionConfig) -> None:
        super().__init__(config)
        self._client: bigquery.Client | None = None

    async def connect(self) -> None:
        """Create the BigQuery client and verify access."""
        loop = asyncio.get_event_loop()

        def _create_client() -> bigquery.Client:
            client = bigquery.Client(project=self.config.project_id)
            # Verify access by listing datasets (lightweight check)
            list(client.list_datasets(max_results=1))
            return client

        self._client = await loop.run_in_executor(None, _create_client)
        print(
            f"[sooperdb] BigQuery connector '{self.name}' connected to project "
            f"'{self.config.project_id}'",
            file=sys.stderr,
        )

    async def disconnect(self) -> None:
        """Close the BigQuery client."""
        if self._client is not None:
            self._client.close()
            self._client = None

    @property
    def client(self) -> bigquery.Client:
        """Return the BigQuery client, raising if not connected."""
        if self._client is None:
            raise RuntimeError(
                f"BigQuery connector '{self.name}' is not connected. "
                "Call ensure_connected() first."
            )
        return self._client

    def register_tools(self, mcp: "FastMCP") -> None:
        """Register all BigQuery MCP tools."""
        prefix = self.tool_prefix
        project_id = self.config.project_id
        conn_name = self.name

        # -- 1. List Datasets ------------------------------------------------

        @mcp.tool(
            name=f"{prefix}_list_datasets",
            description=(
                f"List all datasets in BigQuery project '{project_id}' "
                f"(connection: {conn_name})."
            ),
        )
        async def list_datasets() -> str:
            try:
                await self.ensure_connected()

                def _list() -> list[str]:
                    datasets = self.client.list_datasets(
                        project=self.config.project_id,
                    )
                    return [ds.dataset_id for ds in datasets]

                dataset_ids: list[str] = await self._run_with_timeout(
                    asyncio.get_event_loop().run_in_executor(None, _list)
                )
                return format_list(
                    dataset_ids,
                    header=f"Datasets in project '{project_id}':",
                )
            except Exception as exc:
                return format_error(str(exc), connection_name=conn_name)

        # -- 2. List Tables --------------------------------------------------

        @mcp.tool(
            name=f"{prefix}_list_tables",
            description=(
                f"List all tables in a BigQuery dataset "
                f"(connection: {conn_name}, project: {project_id})."
            ),
        )
        async def list_tables(dataset: str) -> str:
            try:
                await self.ensure_connected()

                def _list() -> list[str]:
                    tables = self.client.list_tables(dataset)
                    return [
                        f"{t.table_id} ({t.table_type})" for t in tables
                    ]

                table_entries: list[str] = await self._run_with_timeout(
                    asyncio.get_event_loop().run_in_executor(None, _list)
                )
                return format_list(
                    table_entries,
                    header=f"Tables in dataset '{dataset}':",
                )
            except Exception as exc:
                return format_error(str(exc), connection_name=conn_name)

        # -- 3. Describe Table -----------------------------------------------

        @mcp.tool(
            name=f"{prefix}_describe_table",
            description=(
                f"Describe a BigQuery table's schema, partitioning, "
                f"clustering, size, and row count "
                f"(connection: {conn_name}, project: {project_id})."
            ),
        )
        async def describe_table(dataset: str, table: str) -> str:
            try:
                await self.ensure_connected()

                def _describe() -> dict[str, Any]:
                    full_ref = f"{dataset}.{table}"
                    tbl = self.client.get_table(full_ref)

                    columns: list[dict[str, Any]] = []
                    for field in tbl.schema:
                        col: dict[str, Any] = {
                            "name": field.name,
                            "type": field.field_type,
                        }
                        if field.mode and field.mode != "NULLABLE":
                            col["not_null"] = field.mode == "REQUIRED"
                        if field.mode == "REPEATED":
                            col["type"] = f"{field.field_type} (REPEATED)"
                        if field.description:
                            col["description"] = field.description
                        columns.append(col)

                    extra_info: dict[str, Any] = {}

                    if tbl.num_rows is not None:
                        extra_info["Row count"] = f"{tbl.num_rows:,}"
                    if tbl.num_bytes is not None:
                        size_mb = tbl.num_bytes / (1024 * 1024)
                        extra_info["Size"] = f"{size_mb:,.2f} MB"
                    if tbl.table_type:
                        extra_info["Type"] = tbl.table_type

                    # Partitioning info
                    if tbl.time_partitioning:
                        tp = tbl.time_partitioning
                        parts = [tp.type_ or "UNKNOWN"]
                        if tp.field:
                            parts.append(f"on '{tp.field}'")
                        if tp.expiration_ms:
                            parts.append(
                                f"expires after {tp.expiration_ms / 86400000:.1f} days"
                            )
                        extra_info["Partitioning"] = " ".join(parts)
                    if tbl.range_partitioning:
                        rp = tbl.range_partitioning
                        extra_info["Range partitioning"] = (
                            f"on '{rp.field}' "
                            f"(start={rp.range_.start}, end={rp.range_.end}, "
                            f"interval={rp.range_.interval})"
                        )

                    # Clustering
                    if tbl.clustering_fields:
                        extra_info["Clustering"] = ", ".join(
                            tbl.clustering_fields
                        )

                    return {
                        "table_name": f"{project_id}.{dataset}.{table}",
                        "columns": columns,
                        "extra_info": extra_info,
                    }

                info: dict[str, Any] = await self._run_with_timeout(
                    asyncio.get_event_loop().run_in_executor(None, _describe)
                )
                return format_table_description(
                    table_name=info["table_name"],
                    columns=info["columns"],
                    extra_info=info["extra_info"],
                )
            except Exception as exc:
                return format_error(str(exc), connection_name=conn_name)

        # -- 4. Query --------------------------------------------------------

        @mcp.tool(
            name=f"{prefix}_query",
            description=(
                f"Execute a read-only SQL query against BigQuery "
                f"(connection: {conn_name}, project: {project_id}). "
                f"Returns up to {self.max_rows} rows."
            ),
        )
        async def query(sql: str) -> str:
            try:
                await self.ensure_connected()

                readonly = not self.is_writable
                validate_sql(sql, readonly=readonly)

                max_rows = self.max_rows
                timeout_s = self.timeout_seconds

                def _query() -> QueryResult:
                    job_config = QueryJobConfig(
                        timeout_ms=timeout_s * 1000,
                    )
                    query_job = self.client.query(sql, job_config=job_config)

                    rows_data: list[list[Any]] = []
                    columns: list[str] | None = None
                    total_rows: int = 0

                    for row in query_job:
                        if columns is None:
                            columns = list(row.keys())
                        if len(rows_data) < max_rows:
                            rows_data.append(list(row.values()))
                        total_rows += 1

                    return QueryResult(
                        columns=columns or [],
                        rows=rows_data,
                        row_count=len(rows_data),
                        total_count=total_rows if total_rows > len(rows_data) else None,
                        truncated=total_rows > len(rows_data),
                        query=sql,
                        connection_name=conn_name,
                        access_mode=self.config.access.value,
                    )

                result: QueryResult = await self._run_with_timeout(
                    asyncio.get_event_loop().run_in_executor(None, _query)
                )
                return format_query_result(result)
            except QuerySafetyError as exc:
                return format_error(str(exc), connection_name=conn_name)
            except Exception as exc:
                return format_error(str(exc), connection_name=conn_name)

        # -- 5. Get Sample ---------------------------------------------------

        @mcp.tool(
            name=f"{prefix}_get_sample",
            description=(
                f"Get sample rows from a BigQuery table "
                f"(connection: {conn_name}, project: {project_id})."
            ),
        )
        async def get_sample(
            dataset: str, table: str, n: int = 5
        ) -> str:
            try:
                await self.ensure_connected()

                sample_sql = (
                    f"SELECT * FROM `{project_id}.{dataset}.{table}` LIMIT {int(n)}"
                )

                def _sample() -> QueryResult:
                    job_config = QueryJobConfig(
                        timeout_ms=self.timeout_seconds * 1000,
                    )
                    query_job = self.client.query(
                        sample_sql, job_config=job_config
                    )

                    rows_data: list[list[Any]] = []
                    columns: list[str] | None = None

                    for row in query_job:
                        if columns is None:
                            columns = list(row.keys())
                        rows_data.append(list(row.values()))

                    return QueryResult(
                        columns=columns or [],
                        rows=rows_data,
                        row_count=len(rows_data),
                        query=sample_sql,
                        connection_name=conn_name,
                        access_mode=self.config.access.value,
                    )

                result: QueryResult = await self._run_with_timeout(
                    asyncio.get_event_loop().run_in_executor(None, _sample)
                )
                return format_query_result(result)
            except Exception as exc:
                return format_error(str(exc), connection_name=conn_name)

        # -- 6. Insert (writable only) ---------------------------------------

        if self.is_writable:

            @mcp.tool(
                name=f"{prefix}_insert",
                description=(
                    f"Insert rows into a BigQuery table "
                    f"(connection: {conn_name}, project: {project_id}). "
                    f"Accepts a JSON string containing an array of row objects."
                ),
            )
            async def insert(
                dataset: str, table: str, rows: str
            ) -> str:
                try:
                    await self.ensure_connected()

                    # Parse the JSON rows
                    try:
                        parsed_rows: list[dict[str, Any]] = json.loads(rows)
                    except json.JSONDecodeError as je:
                        return format_error(
                            f"Invalid JSON: {je}",
                            connection_name=conn_name,
                        )

                    if not isinstance(parsed_rows, list):
                        return format_error(
                            "Expected a JSON array of row objects.",
                            connection_name=conn_name,
                        )

                    if not parsed_rows:
                        return format_error(
                            "Empty row array provided.",
                            connection_name=conn_name,
                        )

                    full_table = f"{project_id}.{dataset}.{table}"

                    def _insert() -> list[dict[str, Any]]:
                        table_ref = self.client.get_table(full_table)
                        return self.client.insert_rows_json(
                            table_ref, parsed_rows
                        )

                    errors: list[dict[str, Any]] = await self._run_with_timeout(
                        asyncio.get_event_loop().run_in_executor(
                            None, _insert
                        )
                    )

                    if errors:
                        error_count = len(errors)
                        error_details = json.dumps(errors[:5], default=str)
                        return format_error(
                            f"{error_count} insert error(s). "
                            f"First errors: {error_details}",
                            connection_name=conn_name,
                        )

                    return (
                        f"[{conn_name}] Successfully inserted "
                        f"{len(parsed_rows)} row(s) into `{full_table}`."
                    )
                except Exception as exc:
                    return format_error(str(exc), connection_name=conn_name)

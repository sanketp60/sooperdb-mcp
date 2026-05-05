"""Google Cloud Storage connector for sooperdb-mcp."""

from __future__ import annotations

import asyncio
import base64
import sys
from typing import TYPE_CHECKING, Any

from google.cloud import storage

from sooperdb_mcp.connectors.base import BaseConnector
from sooperdb_mcp.types import ConnectionConfig
from sooperdb_mcp.utils.formatters import format_error, format_list

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


def _human_readable_size(size_bytes: int | float) -> str:
    """Format byte count as human-readable string (e.g. '1.5 MB', '256 KB')."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


class GCSConnector(BaseConnector):
    """Connector for Google Cloud Storage using Application Default Credentials."""

    def __init__(self, config: ConnectionConfig) -> None:
        super().__init__(config)
        self._client: storage.Client | None = None

    async def connect(self) -> None:
        """Create the GCS client using Application Default Credentials."""
        self._client = await asyncio.to_thread(
            storage.Client, project=self.config.project_id
        )
        print(
            f"[sooperdb] GCS client created for project '{self.config.project_id}'",
            file=sys.stderr,
        )

    async def disconnect(self) -> None:
        """Close the GCS client."""
        if self._client is not None:
            await asyncio.to_thread(self._client.close)
            self._client = None

    def register_tools(self, mcp: "FastMCP") -> None:
        """Register all GCS MCP tools, scoped by tool_prefix."""
        prefix = self.tool_prefix
        connector = self

        # ── 1. list_buckets ──────────────────────────────────────────────

        @mcp.tool(name=f"{prefix}_list_buckets")
        async def list_buckets() -> str:
            """List all GCS buckets in the configured project."""
            try:
                await connector.ensure_connected()
                assert connector._client is not None

                def _list() -> list[str]:
                    return [
                        b.name
                        for b in connector._client.list_buckets(
                            project=connector.config.project_id
                        )
                    ]

                names: list[str] = await connector._run_with_timeout(
                    asyncio.to_thread(_list)
                )
                return format_list(
                    names,
                    header=f"Buckets in project '{connector.config.project_id}' ({len(names)}):",
                )
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # ── 2. list_objects ──────────────────────────────────────────────

        @mcp.tool(name=f"{prefix}_list_objects")
        async def list_objects(
            bucket: str,
            prefix: str = "",
            delimiter: str = "/",
        ) -> str:
            """List objects in a GCS bucket.

            Args:
                bucket: Bucket name.
                prefix: Filter objects by prefix (folder path). Default "".
                delimiter: Delimiter for directory-like listing. Default "/".
            """
            try:
                await connector.ensure_connected()
                assert connector._client is not None

                def _list() -> list[dict[str, Any]]:
                    items: list[dict[str, Any]] = []
                    blobs = connector._client.list_blobs(
                        bucket, prefix=prefix, delimiter=delimiter
                    )
                    for blob in blobs:
                        items.append({"name": blob.name, "size": blob.size or 0})
                        if len(items) >= 200:
                            break
                    return items

                items: list[dict[str, Any]] = await connector._run_with_timeout(
                    asyncio.to_thread(_list)
                )

                if not items:
                    return format_list(
                        [],
                        header=f"Objects in gs://{bucket}/{prefix} — no objects found.",
                    )

                lines = [
                    f"{item['name']}  ({_human_readable_size(item['size'])})"
                    for item in items
                ]
                truncated = " (showing first 200)" if len(items) >= 200 else ""
                return format_list(
                    lines,
                    header=f"Objects in gs://{bucket}/{prefix} ({len(items)}{truncated}):",
                )
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # ── 3. read_object ───────────────────────────────────────────────

        @mcp.tool(name=f"{prefix}_read_object")
        async def read_object(bucket: str, path: str) -> str:
            """Read the contents of a GCS object.

            Args:
                bucket: Bucket name.
                path: Full object path (key) within the bucket.
            """
            try:
                await connector.ensure_connected()
                assert connector._client is not None

                max_bytes = connector.config.options.max_file_size_mb * 1024 * 1024

                def _read() -> dict[str, Any]:
                    b = connector._client.bucket(bucket)
                    blob = b.blob(path)
                    blob.reload()

                    if blob.size is not None and blob.size > max_bytes:
                        raise ValueError(
                            f"Object size ({_human_readable_size(blob.size)}) exceeds "
                            f"max_file_size_mb limit ({connector.config.options.max_file_size_mb} MB)"
                        )

                    content_type = blob.content_type or ""
                    data = blob.download_as_bytes()
                    return {"data": data, "content_type": content_type, "size": len(data)}

                result: dict[str, Any] = await connector._run_with_timeout(
                    asyncio.to_thread(_read)
                )

                content_type: str = result["content_type"]
                data: bytes = result["data"]
                size: int = result["size"]

                is_text = content_type.startswith("text/") or content_type == "application/json"

                if is_text:
                    text = data.decode("utf-8", errors="replace")
                    if len(text) > 50_000:
                        text = text[:50_000] + f"\n\n... (truncated, total {_human_readable_size(size)})"
                    return (
                        f"Object: gs://{bucket}/{path}\n"
                        f"Content-Type: {content_type}\n"
                        f"Size: {_human_readable_size(size)}\n\n"
                        f"{text}"
                    )
                else:
                    encoded = base64.b64encode(data).decode("ascii")
                    return (
                        f"Object: gs://{bucket}/{path}\n"
                        f"Content-Type: {content_type}\n"
                        f"Size: {_human_readable_size(size)}\n\n"
                        f"Binary content (base64 encoded):\n{encoded}"
                    )
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # ── 4. get_metadata ──────────────────────────────────────────────

        @mcp.tool(name=f"{prefix}_get_metadata")
        async def get_metadata(bucket: str, path: str) -> str:
            """Get metadata for a GCS object.

            Args:
                bucket: Bucket name.
                path: Full object path (key) within the bucket.
            """
            try:
                await connector.ensure_connected()
                assert connector._client is not None

                def _meta() -> dict[str, Any]:
                    b = connector._client.bucket(bucket)
                    blob = b.blob(path)
                    blob.reload()
                    return {
                        "name": blob.name,
                        "bucket": blob.bucket.name,
                        "size": blob.size,
                        "content_type": blob.content_type,
                        "created": str(blob.time_created) if blob.time_created else None,
                        "updated": str(blob.updated) if blob.updated else None,
                        "md5_hash": blob.md5_hash,
                        "crc32c": blob.crc32c,
                        "storage_class": blob.storage_class,
                        "metadata": blob.metadata,
                        "content_encoding": blob.content_encoding,
                        "content_disposition": blob.content_disposition,
                        "etag": blob.etag,
                        "generation": blob.generation,
                    }

                meta: dict[str, Any] = await connector._run_with_timeout(
                    asyncio.to_thread(_meta)
                )

                lines = [f"Metadata for gs://{bucket}/{path}", ""]
                for key, value in meta.items():
                    if value is None:
                        continue
                    if key == "size":
                        lines.append(f"  {key}: {_human_readable_size(value)} ({value:,} bytes)")
                    elif key == "metadata" and isinstance(value, dict):
                        lines.append(f"  custom_metadata:")
                        for mk, mv in value.items():
                            lines.append(f"    {mk}: {mv}")
                    else:
                        lines.append(f"  {key}: {value}")

                return "\n".join(lines)
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # ── 5. upload (write-only) ───────────────────────────────────────

        if self.is_writable:

            @mcp.tool(name=f"{prefix}_upload")
            async def upload(
                bucket: str,
                path: str,
                content: str,
                content_type: str = "text/plain",
            ) -> str:
                """Upload content to a GCS object.

                Args:
                    bucket: Bucket name.
                    path: Destination object path (key) within the bucket.
                    content: String content to upload.
                    content_type: MIME type for the object. Default "text/plain".
                """
                try:
                    await connector.ensure_connected()
                    assert connector._client is not None

                    def _upload() -> int:
                        b = connector._client.bucket(bucket)
                        blob = b.blob(path)
                        blob.upload_from_string(content, content_type=content_type)
                        return len(content.encode("utf-8"))

                    size: int = await connector._run_with_timeout(
                        asyncio.to_thread(_upload)
                    )

                    return (
                        f"Uploaded successfully.\n"
                        f"  Path: gs://{bucket}/{path}\n"
                        f"  Size: {_human_readable_size(size)}\n"
                        f"  Content-Type: {content_type}"
                    )
                except Exception as exc:
                    return format_error(str(exc), connector.name)

        # ── 6. delete (write-only) ───────────────────────────────────────

        if self.is_writable:

            @mcp.tool(name=f"{prefix}_delete")
            async def delete(bucket: str, path: str) -> str:
                """Delete a GCS object.

                Args:
                    bucket: Bucket name.
                    path: Object path (key) to delete.
                """
                try:
                    await connector.ensure_connected()
                    assert connector._client is not None

                    def _delete() -> None:
                        b = connector._client.bucket(bucket)
                        blob = b.blob(path)
                        blob.delete()

                    await connector._run_with_timeout(
                        asyncio.to_thread(_delete)
                    )

                    return f"Deleted successfully: gs://{bucket}/{path}"
                except Exception as exc:
                    return format_error(str(exc), connector.name)

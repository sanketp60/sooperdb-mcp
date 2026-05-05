"""MongoDB connector using Motor (async) for sooperdb-mcp."""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime
from typing import TYPE_CHECKING, Any

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from sooperdb_mcp.connectors.base import BaseConnector
from sooperdb_mcp.types import ConnectionConfig
from sooperdb_mcp.utils.formatters import format_collection_schema, format_error, format_list

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


def _bson_serializer(obj: Any) -> Any:
    """Convert BSON / non-JSON-serializable types to strings."""
    if isinstance(obj, ObjectId):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return f"<binary {len(obj)} bytes>"
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _json_dumps(obj: Any) -> str:
    """Serialize to JSON with BSON-aware default handler."""
    return json.dumps(obj, default=_bson_serializer, ensure_ascii=False)


def _extract_field_paths(doc: dict[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    """Recursively extract (dotted_path, type_name) pairs from a document."""
    fields: list[tuple[str, str]] = []
    for key, value in doc.items():
        path = f"{prefix}{key}"
        type_name = type(value).__name__
        fields.append((path, type_name))
        if isinstance(value, dict):
            fields.extend(_extract_field_paths(value, prefix=f"{path}."))
    return fields


class MongoDBConnector(BaseConnector):
    """Async MongoDB connector backed by Motor."""

    def __init__(self, config: ConnectionConfig) -> None:
        super().__init__(config)
        self._client: AsyncIOMotorClient | None = None  # type: ignore[type-arg]
        self._db: Any = None

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        self._client = AsyncIOMotorClient(self._effective_connection_string)
        self._db = self._client[self.config.database]
        # Verify connectivity with a lightweight command
        await self._run_with_timeout(self._db.command("ping"))
        print(
            f"[sooperdb] MongoDB '{self.name}' connected to database '{self.config.database}'",
            file=sys.stderr,
        )

    async def disconnect(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
            self._db = None

    # ------------------------------------------------------------------
    # Tool registration
    # ------------------------------------------------------------------

    def register_tools(self, mcp: "FastMCP") -> None:  # noqa: C901
        prefix = self.tool_prefix
        connector = self  # capture for closures

        # 1. list_collections -------------------------------------------
        @mcp.tool(name=f"{prefix}_list_collections")
        async def list_collections() -> str:
            """List all collections in the MongoDB database."""
            try:
                await connector.ensure_connected()
                names: list[str] = await connector._run_with_timeout(
                    connector._db.list_collection_names()
                )
                names.sort()
                return format_list(names, header=f"Collections in '{connector.config.database}':")
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # 2. describe_collection ----------------------------------------
        @mcp.tool(name=f"{prefix}_describe_collection")
        async def describe_collection(collection: str) -> str:
            """Describe a collection by sampling documents and inferring the schema.

            Args:
                collection: Name of the collection to describe.
            """
            try:
                await connector.ensure_connected()
                coll = connector._db[collection]

                # Estimated document count
                doc_count: int | None = None
                try:
                    doc_count = await connector._run_with_timeout(
                        coll.estimated_document_count()
                    )
                except Exception:
                    pass

                sample_size = 100
                cursor = coll.find().limit(sample_size)
                docs: list[dict[str, Any]] = await connector._run_with_timeout(
                    cursor.to_list(length=sample_size)
                )

                if not docs:
                    return format_collection_schema(collection, doc_count, [], sample_size=0)

                actual_sample = len(docs)

                # Track per-field: occurrence count, type counts, sample values
                field_count: Counter[str] = Counter()
                field_types: dict[str, Counter[str]] = {}
                field_samples: dict[str, list[str]] = {}

                for doc in docs:
                    for path, type_name in _extract_field_paths(doc):
                        field_count[path] += 1
                        field_types.setdefault(path, Counter())[type_name] += 1

                        # Collect sample values for string-like fields
                        if type_name == "str":
                            samples = field_samples.setdefault(path, [])
                            raw = doc
                            try:
                                for part in path.split("."):
                                    raw = raw[part]
                                if isinstance(raw, str) and len(samples) < 5:
                                    samples.append(raw[:80])
                            except (KeyError, TypeError):
                                pass

                # Build field descriptors sorted by frequency then name
                fields: list[dict[str, Any]] = []
                for path in sorted(field_count, key=lambda p: (-field_count[p], p)):
                    most_common_type = field_types[path].most_common(1)[0][0]
                    entry: dict[str, Any] = {
                        "name": path,
                        "type": most_common_type,
                        "frequency": field_count[path] / actual_sample,
                    }
                    if path in field_samples and field_samples[path]:
                        entry["sample_values"] = field_samples[path]
                    fields.append(entry)

                return format_collection_schema(
                    collection, doc_count, fields, sample_size=actual_sample
                )
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # 3. find -------------------------------------------------------
        @mcp.tool(name=f"{prefix}_find")
        async def find(
            collection: str,
            filter: str = "{}",
            projection: str | None = None,
            sort: str | None = None,
            limit: int | None = None,
        ) -> str:
            """Run a find query on a MongoDB collection.

            Args:
                collection: Name of the collection to query.
                filter: JSON string for the query filter (default "{}").
                projection: Optional JSON string for field projection.
                sort: Optional JSON string for sort specification (e.g. '{"created_at": -1}').
                limit: Max number of documents to return (capped by server max_rows).
            """
            try:
                await connector.ensure_connected()

                try:
                    filter_doc = json.loads(filter)
                except json.JSONDecodeError as e:
                    return format_error(f"Invalid filter JSON: {e}", connector.name)

                proj_doc = None
                if projection is not None:
                    try:
                        proj_doc = json.loads(projection)
                    except json.JSONDecodeError as e:
                        return format_error(f"Invalid projection JSON: {e}", connector.name)

                sort_list = None
                if sort is not None:
                    try:
                        sort_doc = json.loads(sort)
                        sort_list = list(sort_doc.items())
                    except json.JSONDecodeError as e:
                        return format_error(f"Invalid sort JSON: {e}", connector.name)

                effective_limit = min(limit or connector.max_rows, connector.max_rows)

                coll = connector._db[collection]
                cursor = coll.find(filter_doc, proj_doc)
                if sort_list:
                    cursor = cursor.sort(sort_list)
                cursor = cursor.limit(effective_limit)

                docs: list[dict[str, Any]] = await connector._run_with_timeout(
                    cursor.to_list(length=effective_limit)
                )

                return _json_dumps({"count": len(docs), "documents": docs})
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # 4. aggregate --------------------------------------------------
        @mcp.tool(name=f"{prefix}_aggregate")
        async def aggregate(collection: str, pipeline: str) -> str:
            """Run an aggregation pipeline on a MongoDB collection.

            Args:
                collection: Name of the collection.
                pipeline: JSON array string of aggregation pipeline stages.
            """
            try:
                await connector.ensure_connected()

                try:
                    pipeline_list = json.loads(pipeline)
                except json.JSONDecodeError as e:
                    return format_error(f"Invalid pipeline JSON: {e}", connector.name)

                if not isinstance(pipeline_list, list):
                    return format_error(
                        "Pipeline must be a JSON array of stage objects.", connector.name
                    )

                coll = connector._db[collection]
                cursor = coll.aggregate(pipeline_list)
                docs: list[dict[str, Any]] = await connector._run_with_timeout(
                    cursor.to_list(length=connector.max_rows)
                )

                return _json_dumps({"count": len(docs), "results": docs})
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # 5. count ------------------------------------------------------
        @mcp.tool(name=f"{prefix}_count")
        async def count(collection: str, filter: str = "{}") -> str:
            """Count documents in a MongoDB collection matching a filter.

            Args:
                collection: Name of the collection.
                filter: JSON string for the query filter (default "{}").
            """
            try:
                await connector.ensure_connected()

                try:
                    filter_doc = json.loads(filter)
                except json.JSONDecodeError as e:
                    return format_error(f"Invalid filter JSON: {e}", connector.name)

                coll = connector._db[collection]
                n: int = await connector._run_with_timeout(
                    coll.count_documents(filter_doc)
                )
                return _json_dumps({"collection": collection, "filter": filter_doc, "count": n})
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # ------------------------------------------------------------------
        # Write tools — only registered when access == readwrite
        # ------------------------------------------------------------------
        if not connector.is_writable:
            return

        # 6. insert -----------------------------------------------------
        @mcp.tool(name=f"{prefix}_insert")
        async def insert(collection: str, documents: str) -> str:
            """Insert one or more documents into a MongoDB collection.

            Args:
                collection: Name of the collection.
                documents: JSON string — a single document object or an array of documents.
            """
            try:
                await connector.ensure_connected()

                try:
                    parsed = json.loads(documents)
                except json.JSONDecodeError as e:
                    return format_error(f"Invalid documents JSON: {e}", connector.name)

                coll = connector._db[collection]

                if isinstance(parsed, list):
                    if not parsed:
                        return format_error("Documents array is empty.", connector.name)
                    result = await connector._run_with_timeout(coll.insert_many(parsed))
                    return _json_dumps(
                        {
                            "inserted_count": len(result.inserted_ids),
                            "inserted_ids": result.inserted_ids,
                        }
                    )
                elif isinstance(parsed, dict):
                    result = await connector._run_with_timeout(coll.insert_one(parsed))
                    return _json_dumps(
                        {
                            "inserted_count": 1,
                            "inserted_id": result.inserted_id,
                        }
                    )
                else:
                    return format_error(
                        "Documents must be a JSON object or array of objects.", connector.name
                    )
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # 7. update -----------------------------------------------------
        @mcp.tool(name=f"{prefix}_update")
        async def update(collection: str, filter: str, update: str) -> str:
            """Update documents in a MongoDB collection matching a filter.

            Args:
                collection: Name of the collection.
                filter: JSON string for the query filter.
                update: JSON string for the update operations (e.g. '{"$set": {"status": "done"}}').
            """
            try:
                await connector.ensure_connected()

                try:
                    filter_doc = json.loads(filter)
                except json.JSONDecodeError as e:
                    return format_error(f"Invalid filter JSON: {e}", connector.name)

                try:
                    update_doc = json.loads(update)
                except json.JSONDecodeError as e:
                    return format_error(f"Invalid update JSON: {e}", connector.name)

                coll = connector._db[collection]
                result = await connector._run_with_timeout(
                    coll.update_many(filter_doc, update_doc)
                )
                return _json_dumps(
                    {
                        "matched_count": result.matched_count,
                        "modified_count": result.modified_count,
                    }
                )
            except Exception as exc:
                return format_error(str(exc), connector.name)

        # 8. delete -----------------------------------------------------
        @mcp.tool(name=f"{prefix}_delete")
        async def delete(collection: str, filter: str) -> str:
            """Delete documents from a MongoDB collection matching a filter.

            Args:
                collection: Name of the collection.
                filter: JSON string for the query filter.
            """
            try:
                await connector.ensure_connected()

                try:
                    filter_doc = json.loads(filter)
                except json.JSONDecodeError as e:
                    return format_error(f"Invalid filter JSON: {e}", connector.name)

                coll = connector._db[collection]
                result = await connector._run_with_timeout(
                    coll.delete_many(filter_doc)
                )
                return _json_dumps({"deleted_count": result.deleted_count})
            except Exception as exc:
                return format_error(str(exc), connector.name)

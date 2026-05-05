"""Database connector modules."""

from sooperdb_mcp.connectors.postgresql import PostgreSQLConnector
from sooperdb_mcp.connectors.mongodb import MongoDBConnector
from sooperdb_mcp.connectors.bigquery import BigQueryConnector
from sooperdb_mcp.connectors.gcs import GCSConnector

CONNECTOR_MAP: dict[str, type] = {
    "postgresql": PostgreSQLConnector,
    "mongodb": MongoDBConnector,
    "bigquery": BigQueryConnector,
    "gcs": GCSConnector,
}

__all__ = [
    "CONNECTOR_MAP",
    "PostgreSQLConnector",
    "MongoDBConnector",
    "BigQueryConnector",
    "GCSConnector",
]

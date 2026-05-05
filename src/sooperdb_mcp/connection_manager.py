"""Connection manager: creates connectors from config and manages their lifecycle."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from sooperdb_mcp.connectors import CONNECTOR_MAP
from sooperdb_mcp.connectors.base import BaseConnector
from sooperdb_mcp.types import SooperDBConfig

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


class ConnectionManager:
    """Creates, registers, and manages the lifecycle of all connectors."""

    def __init__(self, config: SooperDBConfig) -> None:
        self.config = config
        self._connectors: list[BaseConnector] = []

    def register_all(self, mcp: "FastMCP") -> None:
        """Create connectors for all configured connections and register their tools."""
        for conn_config in self.config.connections:
            connector_cls = CONNECTOR_MAP.get(conn_config.type.value)
            if connector_cls is None:
                print(
                    f"[sooperdb] Unknown connection type '{conn_config.type.value}' "
                    f"for '{conn_config.name}', skipping.",
                    file=sys.stderr,
                )
                continue

            connector = connector_cls(config=conn_config)
            connector.register_tools(mcp)
            self._connectors.append(connector)

            print(
                f"[sooperdb] Registered connection '{conn_config.name}' "
                f"(type={conn_config.type.value}, access={conn_config.access.value}, "
                f"ssh={'yes' if conn_config.ssh else 'no'})",
                file=sys.stderr,
            )

    async def shutdown_all(self) -> None:
        """Gracefully shut down all connectors (close connections and tunnels)."""
        for connector in self._connectors:
            try:
                await connector.shutdown()
            except Exception as e:
                print(
                    f"[sooperdb] Error shutting down '{connector.name}': {e}",
                    file=sys.stderr,
                )

    def get_connections_summary(self) -> list[dict[str, str]]:
        """Return a summary of all connections for the list_connections tool."""
        return [
            {
                "name": c.config.name,
                "type": c.config.type.value,
                "access": c.config.access.value,
                "ssh": "yes" if c.config.ssh else "no",
                "tool_prefix": c.tool_prefix,
            }
            for c in self._connectors
        ]

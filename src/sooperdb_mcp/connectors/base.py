"""Abstract base class for all database/storage connectors."""

from __future__ import annotations

import asyncio
import sys
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

from sooperdb_mcp.types import AccessMode, ConnectionConfig, TYPE_PREFIX
from sooperdb_mcp.utils.ssh_tunnel import SSHTunnel

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


class BaseConnector(ABC):
    """Abstract base for all connectors.

    Subclasses must implement:
    - connect() / disconnect() for managing the database connection
    - register_tools() to register MCP tools on the FastMCP server
    """

    def __init__(self, config: ConnectionConfig) -> None:
        self.config = config
        self._connected = False
        self._tunnel: SSHTunnel | None = None
        self._effective_connection_string: str | None = None

    @property
    def name(self) -> str:
        return self.config.name

    @property
    def tool_prefix(self) -> str:
        return self.config.tool_prefix

    @property
    def is_writable(self) -> bool:
        return self.config.access == AccessMode.READWRITE

    @property
    def max_rows(self) -> int:
        return self.config.options.max_rows

    @property
    def timeout_seconds(self) -> int:
        return self.config.options.timeout_seconds

    async def ensure_connected(self) -> None:
        """Lazy connection: connect on first tool call."""
        if self._connected:
            return

        # Start SSH tunnel if configured
        if self.config.ssh and self.config.connection_string:
            self._tunnel = SSHTunnel.from_connection_string(
                ssh_config=self.config.ssh,
                connection_string=self.config.connection_string,
            )
            local_port = await self._tunnel.start()
            self._effective_connection_string = self._tunnel.rewrite_connection_string(
                self.config.connection_string, local_port
            )
            print(
                f"[sooperdb] SSH tunnel for '{self.name}' established on port {local_port}",
                file=sys.stderr,
            )
        else:
            self._effective_connection_string = self.config.connection_string

        await self.connect()
        self._connected = True

    async def _run_with_timeout(self, coro: Any) -> Any:
        """Wrap an async operation with the configured timeout."""
        return await asyncio.wait_for(coro, timeout=self.timeout_seconds)

    @abstractmethod
    async def connect(self) -> None:
        """Establish the database/storage connection.

        Called after SSH tunnel is ready. Use self._effective_connection_string
        for the connection URI (already rewritten to localhost if tunneled).
        """
        ...

    @abstractmethod
    async def disconnect(self) -> None:
        """Close the database/storage connection."""
        ...

    async def shutdown(self) -> None:
        """Full shutdown: close connection then tunnel."""
        if self._connected:
            try:
                await self.disconnect()
            except Exception as e:
                print(f"[sooperdb] Error disconnecting '{self.name}': {e}", file=sys.stderr)
            self._connected = False

        if self._tunnel:
            await self._tunnel.stop()
            self._tunnel = None

    @abstractmethod
    def register_tools(self, mcp: "FastMCP") -> None:
        """Register all MCP tools for this connection.

        Tools should be namespaced using self.tool_prefix.
        Write tools should only be registered if self.is_writable is True.
        All tool handlers should call self.ensure_connected() before doing work.
        """
        ...

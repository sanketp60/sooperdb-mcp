"""FastMCP server entry point for sooperdb-mcp."""

from __future__ import annotations

import sys

from mcp.server.fastmcp import FastMCP

from sooperdb_mcp.config import load_config
from sooperdb_mcp.connection_manager import ConnectionManager


def create_server() -> tuple[FastMCP, ConnectionManager]:
    """Create and configure the MCP server with all connections."""
    # Load config
    try:
        config = load_config()
    except Exception as e:
        print(f"[sooperdb] Failed to load config: {e}", file=sys.stderr)
        raise

    print(
        f"[sooperdb] Loaded config with {len(config.connections)} connection(s)",
        file=sys.stderr,
    )

    # Create MCP server
    mcp = FastMCP(
        "sooperdb-mcp",
        instructions=(
            "sooperdb-mcp provides tools to interact with databases and storage. "
            "Use the sooperdb_list_connections tool first to discover available connections. "
            "Each connection's tools are prefixed with its type and name "
            "(e.g., pg_prod_query, mongo_analytics_find, bq_warehouse_query, gcs_assets_list_objects). "
            "Readonly connections only support read operations. "
            "Readwrite connections also support INSERT/UPDATE/DELETE (but not DDL like CREATE/DROP TABLE)."
        ),
    )

    # Create connection manager and register all tools
    manager = ConnectionManager(config)
    manager.register_all(mcp)

    # Register the meta tool for listing connections
    @mcp.tool(
        name="sooperdb_list_connections",
        description=(
            "List all configured database and storage connections. "
            "Shows the connection name, type, access mode (readonly/readwrite), "
            "and SSH tunnel status. Use this first to discover what's available."
        ),
    )
    async def list_connections() -> str:
        connections = manager.get_connections_summary()
        if not connections:
            return "No connections configured."

        lines = ["Available connections:", ""]
        for conn in connections:
            ssh_info = " (via SSH tunnel)" if conn["ssh"] == "yes" else ""
            lines.append(
                f"  - {conn['name']}: {conn['type']} [{conn['access']}]{ssh_info}"
            )
            lines.append(f"    Tool prefix: {conn['tool_prefix']}_*")
        return "\n".join(lines)

    return mcp, manager


def main() -> None:
    """Entry point for the sooperdb-mcp server."""
    mcp, manager = create_server()

    try:
        mcp.run(transport="stdio")
    finally:
        # Shutdown is best-effort since we're exiting
        import asyncio

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(manager.shutdown_all())
            else:
                loop.run_until_complete(manager.shutdown_all())
        except Exception:
            pass


if __name__ == "__main__":
    main()

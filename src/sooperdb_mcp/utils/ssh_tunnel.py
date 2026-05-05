"""SSH tunnel management using asyncssh."""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urlparse

import asyncssh

from sooperdb_mcp.types import SSHConfig


# Timeout for establishing the SSH connection itself
_SSH_CONNECT_TIMEOUT = 15  # seconds


class SSHTunnel:
    """Manages an SSH tunnel for forwarding database connections through a bastion host.

    Usage:
        tunnel = SSHTunnel.from_connection_string(ssh_config, "postgresql://host:5432/db")
        local_port = await tunnel.start()
        rewritten = tunnel.rewrite_connection_string(original_uri, local_port)
        # ... use rewritten URI to connect ...
        await tunnel.stop()
    """

    def __init__(
        self,
        ssh_config: SSHConfig,
        remote_host: str,
        remote_port: int,
    ) -> None:
        self.ssh_config = ssh_config
        self.remote_host = remote_host
        self.remote_port = remote_port
        self.local_port: int | None = None
        self._conn: asyncssh.SSHClientConnection | None = None
        self._listener: asyncssh.SSHListener | None = None

    @classmethod
    def from_connection_string(cls, ssh_config: SSHConfig, connection_string: str) -> "SSHTunnel":
        """Create an SSHTunnel by parsing the remote host/port from a connection URI.

        Supports postgresql:// and mongodb:// URIs.
        """
        parsed = urlparse(connection_string)
        host = parsed.hostname or "localhost"
        # Default ports per scheme
        default_ports = {
            "postgresql": 5432,
            "postgres": 5432,
            "mongodb": 27017,
            "mongodb+srv": 27017,
        }
        port = parsed.port or default_ports.get(parsed.scheme, 5432)
        return cls(ssh_config=ssh_config, remote_host=host, remote_port=port)

    async def start(self) -> int:
        """Establish the SSH tunnel and return the local port to connect to."""
        connect_kwargs: dict = {
            "host": self.ssh_config.host,
            "port": self.ssh_config.port,
            "username": self.ssh_config.user,
            "known_hosts": None,  # Accept any host key (standard for bastion usage)
        }

        # Auth resolution: agent -> key_file -> default keys
        if self.ssh_config.key_file:
            key_path = Path(self.ssh_config.key_file).expanduser()
            if not key_path.exists():
                raise FileNotFoundError(f"SSH key file not found: {key_path}")
            connect_kwargs["client_keys"] = [str(key_path)]
            if self.ssh_config.key_passphrase:
                connect_kwargs["passphrase"] = self.ssh_config.key_passphrase
        else:
            # Try agent first (asyncssh does this by default), then default key paths
            default_keys = []
            for key_name in ["id_ed25519", "id_rsa", "id_ecdsa"]:
                key_path = Path.home() / ".ssh" / key_name
                if key_path.exists():
                    default_keys.append(str(key_path))
            if default_keys:
                connect_kwargs["client_keys"] = default_keys
            # If no keys found, asyncssh will try the agent

        self._conn = await asyncssh.connect(**connect_kwargs)

        # Forward a random local port to the remote database host:port
        self._listener = await self._conn.forward_local_port(
            "",  # bind to localhost
            0,  # random port
            self.remote_host,
            self.remote_port,
        )
        self.local_port = self._listener.get_port()

        print(
            f"[sooperdb] SSH tunnel: localhost:{self.local_port} -> "
            f"{self.remote_host}:{self.remote_port} via {self.ssh_config.host}",
            file=sys.stderr,
        )
        return self.local_port

    async def stop(self) -> None:
        """Tear down the SSH tunnel."""
        if self._listener:
            self._listener.close()
            self._listener = None
        if self._conn:
            self._conn.close()
            await self._conn.wait_closed()
            self._conn = None
        self.local_port = None

    @staticmethod
    def rewrite_connection_string(connection_string: str, local_port: int) -> str:
        """Rewrite a connection URI to use localhost:{local_port}.

        Preserves credentials, database name, and query parameters.
        """
        parsed = urlparse(connection_string)
        # Rebuild with localhost and the tunnel port
        # Keep user:password if present
        userinfo = ""
        if parsed.username:
            userinfo = parsed.username
            if parsed.password:
                userinfo += f":{parsed.password}"
            userinfo += "@"

        rewritten = (
            f"{parsed.scheme}://{userinfo}localhost:{local_port}"
            f"{parsed.path}"
        )
        if parsed.query:
            rewritten += f"?{parsed.query}"
        return rewritten

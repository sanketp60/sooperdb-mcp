# sooperdb-mcp — Technical Specification

## 1. Overview

**sooperdb-mcp** is a unified MCP (Model Context Protocol) server that gives AI coding agents (OpenCode, Claude Code) a single interface to query and interact with multiple data backends:

- **PostgreSQL** — Relational database
- **MongoDB** — Document database
- **BigQuery** — Cloud data warehouse
- **Google Cloud Storage (GCS)** — Object storage

Key properties:

- Python, using FastMCP (`mcp[cli]` SDK)
- Local server via **stdio** transport
- Supports **multiple named connections** per backend type
- Per-connection **access control** (readonly / readwrite DML-only)
- Optional **SSH tunneling** for PostgreSQL and MongoDB behind bastion hosts
- **Schema introspection** tools so the LLM understands your data before querying

---

## 2. Architecture

```
┌──────────────────────────────────────────────────────┐
│                   OpenCode / Claude Code              │
│                      (MCP Client)                     │
└──────────────────┬───────────────────────────────────┘
                   │ stdio (JSON-RPC 2.0)
┌──────────────────▼───────────────────────────────────┐
│               sooperdb-mcp (MCP Server)              │
│                                                      │
│  ┌─────────────┐  ┌──────────────────────────────┐   │
│  │   Config     │  │      Tool Registry           │   │
│  │   Loader     │  │  (auto-registers per conn)   │   │
│  └──────┬──────┘  └──────────────────────────────┘   │
│         │                                            │
│  ┌──────▼──────────────────────────────────────────┐ │
│  │              Connection Manager                  │ │
│  │  ┌──────┐ ┌───────┐ ┌────────┐ ┌─────┐         │ │
│  │  │  PG  │ │ Mongo │ │   BQ   │ │ GCS │         │ │
│  │  └──┬───┘ └───┬───┘ └───┬────┘ └──┬──┘         │ │
│  └─────┼─────────┼─────────┼─────────┼────────────┘ │
│        │         │         │         │               │
│   ┌────▼────┐    │         │         │               │
│   │SSH Tunnel│   │         │         │               │
│   │(optional)│   │         │         │               │
│   └────┬────┘    │         │         │               │
└────────┼─────────┼─────────┼─────────┼──────────────┘
         │         │         │         │
    ┌────▼──┐ ┌────▼───┐ ┌──▼────┐ ┌──▼───┐
    │ PG DB │ │MongoDB │ │  BQ   │ │ GCS  │
    │ (x N) │ │ (x N)  │ │(x N) │ │(x N) │
    └───────┘ └────────┘ └──────┘ └──────┘
```

### Design decisions

| Decision | Choice | Rationale |
| --- | --- | --- |
| Language | Python 3.11+ | User preference, good MCP SDK support via FastMCP |
| MCP transport | stdio (local) | Database credentials stay local, no network exposure |
| Connector pattern | Plugin-based modules | Each backend is independent, easy to add new ones |
| Tool naming | `{type}_{name}_{action}` | Namespaced per connection to avoid collisions |
| I/O model | Async throughout | asyncpg, motor, asyncssh are all async-native |
| Connection lifecycle | Lazy + pooled | Connect on first tool call, not at startup |

---

## 3. Configuration

### 3.1 Connections config file

A JSON file defines all connections. Path is passed via the `SOOPERDB_CONFIG` environment variable. Values support `${ENV_VAR}` interpolation so secrets never appear in the file.

```json
{
  "connections": [
    {
      "name": "prod",
      "type": "postgresql",
      "connection_string": "${PG_PROD_URL}",
      "access": "readonly",
      "ssh": {
        "host": "bastion.example.com",
        "port": 22,
        "user": "ubuntu",
        "key_file": "${SSH_KEY_PATH}"
      },
      "options": {
        "max_rows": 500,
        "timeout_seconds": 30,
        "schema": "public"
      }
    },
    {
      "name": "staging",
      "type": "postgresql",
      "connection_string": "${PG_STAGING_URL}",
      "access": "readwrite"
    },
    {
      "name": "analytics",
      "type": "mongodb",
      "connection_string": "${MONGO_ANALYTICS_URL}",
      "database": "analytics",
      "access": "readonly",
      "ssh": {
        "host": "bastion.example.com",
        "user": "ubuntu"
      }
    },
    {
      "name": "warehouse",
      "type": "bigquery",
      "project_id": "my-gcp-project",
      "access": "readonly",
      "options": {
        "max_rows": 1000,
        "timeout_seconds": 60
      }
    },
    {
      "name": "assets",
      "type": "gcs",
      "project_id": "my-gcp-project",
      "access": "readonly",
      "options": {
        "max_file_size_mb": 10
      }
    }
  ],
  "defaults": {
    "max_rows": 100,
    "timeout_seconds": 30,
    "access": "readonly"
  }
}
```

### 3.2 Connection config fields

**Common fields (all types):**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `name` | string | Yes | Unique name for this connection. Used in tool prefixes. |
| `type` | string | Yes | One of: `postgresql`, `mongodb`, `bigquery`, `gcs` |
| `access` | string | No | `readonly` (default) or `readwrite` (DML only, no DDL) |
| `options.max_rows` | int | No | Max rows returned per query (default: 100) |
| `options.timeout_seconds` | int | No | Query/operation timeout (default: 30) |

**PostgreSQL-specific:**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `connection_string` | string | Yes | PostgreSQL connection URI |
| `options.schema` | string | No | Default schema (default: `public`) |

**MongoDB-specific:**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `connection_string` | string | Yes | MongoDB connection URI |
| `database` | string | Yes | Database name to connect to |

**BigQuery-specific:**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `project_id` | string | Yes | GCP project ID. Auth via Application Default Credentials. |

**GCS-specific:**

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `project_id` | string | Yes | GCP project ID. Auth via Application Default Credentials. |
| `options.max_file_size_mb` | int | No | Max file size to read (default: 10MB) |

### 3.3 SSH tunnel config (PostgreSQL and MongoDB only)

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `ssh.host` | string | Yes | Bastion/jump host address |
| `ssh.port` | int | No | SSH port (default: 22) |
| `ssh.user` | string | Yes | SSH username |
| `ssh.key_file` | string | No | Path to private key. Supports `${VAR}`. |
| `ssh.key_passphrase` | string | No | Passphrase for encrypted key. Supports `${VAR}`. |

**Auth resolution order:**

1. SSH agent (`ssh-agent` / `ssh-add`) — tried first
2. Explicit `key_file` if specified
3. Default key paths (`~/.ssh/id_rsa`, `~/.ssh/id_ed25519`) as last resort

**How it works:**

```
┌────────────┐     SSH tunnel       ┌──────────┐      TCP       ┌──────────┐
│  sooperdb  │ ──────────────────▶  │ Bastion  │ ─────────────▶ │ Database │
│  (local)   │ localhost:rand_port  │  Host    │  db-host:5432  │  Server  │
└────────────┘                      └──────────┘                └──────────┘
```

The tunnel binds a random local port, forwarding to the database host:port parsed from the connection string. The connector transparently rewrites the connection to use `localhost:{local_port}`.

### 3.4 OpenCode integration

```jsonc
// opencode.jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "sooperdb": {
      "type": "local",
      "command": ["uv", "run", "sooperdb-mcp"],
      "enabled": true,
      "environment": {
        "SOOPERDB_CONFIG": "./sooperdb-config.json",
        "PG_PROD_URL": "postgresql://user:pass@db-internal:5432/mydb",
        "PG_STAGING_URL": "postgresql://user:pass@staging:5432/mydb",
        "MONGO_ANALYTICS_URL": "mongodb://mongo-internal:27017/analytics",
        "SSH_KEY_PATH": "/Users/sanket/.ssh/id_ed25519"
      }
    }
  }
}
```

---

## 4. Tool Design

Tools are **dynamically registered at startup** based on configured connections. Each tool is namespaced as `{type_short}_{conn_name}_{action}`.

### 4.1 PostgreSQL tools

For a connection `name: "prod"`, tools are prefixed `pg_prod_`:

| Tool | Input | Description | Access |
| --- | --- | --- | --- |
| `pg_prod_list_schemas` | — | List all schemas | readonly |
| `pg_prod_list_tables` | `schema?` | List tables in a schema (default: public) | readonly |
| `pg_prod_describe_table` | `table, schema?` | Columns, types, constraints, indexes | readonly |
| `pg_prod_query` | `sql` | Execute a SELECT query. Returns rows as markdown table. | readonly |
| `pg_prod_get_sample` | `table, n?` | Get N sample rows (default: 5) | readonly |
| `pg_prod_execute` | `sql` | Execute DML (INSERT/UPDATE/DELETE). Returns affected count. | readwrite |

### 4.2 MongoDB tools

For a connection `name: "analytics"`, tools are prefixed `mongo_analytics_`:

| Tool | Input | Description | Access |
| --- | --- | --- | --- |
| `mongo_analytics_list_collections` | — | List all collections | readonly |
| `mongo_analytics_describe_collection` | `collection` | Infer schema by sampling docs. Field names, types, frequencies. | readonly |
| `mongo_analytics_find` | `collection, filter?, projection?, sort?, limit?` | Query documents | readonly |
| `mongo_analytics_aggregate` | `collection, pipeline` | Run aggregation pipeline | readonly |
| `mongo_analytics_count` | `collection, filter?` | Count matching documents | readonly |
| `mongo_analytics_insert` | `collection, documents` | Insert one or many documents | readwrite |
| `mongo_analytics_update` | `collection, filter, update` | Update matching documents | readwrite |
| `mongo_analytics_delete` | `collection, filter` | Delete matching documents | readwrite |

### 4.3 BigQuery tools

For a connection `name: "warehouse"`, tools are prefixed `bq_warehouse_`:

| Tool | Input | Description | Access |
| --- | --- | --- | --- |
| `bq_warehouse_list_datasets` | — | List all datasets in the project | readonly |
| `bq_warehouse_list_tables` | `dataset` | List tables/views in a dataset | readonly |
| `bq_warehouse_describe_table` | `dataset, table` | Schema, partitioning, clustering info | readonly |
| `bq_warehouse_query` | `sql` | Execute SQL query | readonly |
| `bq_warehouse_get_sample` | `dataset, table, n?` | Get N sample rows | readonly |
| `bq_warehouse_insert` | `dataset, table, rows` | Streaming insert | readwrite |

### 4.4 GCS tools

For a connection `name: "assets"`, tools are prefixed `gcs_assets_`:

| Tool | Input | Description | Access |
| --- | --- | --- | --- |
| `gcs_assets_list_buckets` | — | List accessible buckets | readonly |
| `gcs_assets_list_objects` | `bucket, prefix?, delimiter?` | List objects with optional prefix filter | readonly |
| `gcs_assets_read_object` | `bucket, path` | Read content. Text as string, binary as base64. Size-capped. | readonly |
| `gcs_assets_get_metadata` | `bucket, path` | Size, content type, timestamps, custom metadata | readonly |
| `gcs_assets_upload` | `bucket, path, content, content_type?` | Upload text/JSON content | readwrite |
| `gcs_assets_delete` | `bucket, path` | Delete an object | readwrite |

### 4.5 Meta tool

| Tool | Description |
| --- | --- |
| `sooperdb_list_connections` | List all configured connections with type, name, access mode, and SSH status. Helps the LLM discover what's available. |

---

## 5. Project Structure

```
sooperdb-mcp/
├── pyproject.toml
├── SPEC.md
├── README.md
├── sooperdb-config.example.json
├── src/
│   └── sooperdb_mcp/
│       ├── __init__.py
│       ├── server.py                 # FastMCP server entry, tool registration loop
│       ├── config.py                 # Config loading, env var interpolation, validation
│       ├── types.py                  # Pydantic models (ConnectionConfig, SSHConfig, etc.)
│       ├── connection_manager.py     # Manages lifecycle of all connectors + tunnels
│       ├── connectors/
│       │   ├── __init__.py
│       │   ├── base.py              # Abstract BaseConnector class
│       │   ├── postgresql.py        # asyncpg-based connector
│       │   ├── mongodb.py           # motor-based connector
│       │   ├── bigquery.py          # google-cloud-bigquery connector
│       │   └── gcs.py               # google-cloud-storage connector
│       └── utils/
│           ├── __init__.py
│           ├── ssh_tunnel.py        # SSHTunnel class (asyncssh)
│           ├── formatters.py        # Format results as markdown tables / structured text
│           └── safety.py            # SQL parsing, DML-only enforcement, statement validation
└── tests/
    ├── __init__.py
    ├── conftest.py
    ├── test_config.py
    ├── test_safety.py
    ├── test_ssh_tunnel.py
    ├── test_postgresql.py
    ├── test_mongodb.py
    ├── test_bigquery.py
    └── test_gcs.py
```

---

## 6. Dependencies

```toml
[project]
name = "sooperdb-mcp"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
    "mcp[cli]>=1.2.0",              # MCP SDK with FastMCP
    "asyncpg>=0.30.0",              # PostgreSQL async driver
    "motor>=3.6.0",                 # MongoDB async driver (wraps pymongo)
    "google-cloud-bigquery>=3.25.0", # BigQuery client
    "google-cloud-storage>=2.18.0",  # GCS client
    "asyncssh>=2.17.0",             # Async SSH tunneling
    "pydantic>=2.9.0",              # Config validation
]

[project.scripts]
sooperdb-mcp = "sooperdb_mcp.server:main"
```

---

## 7. Key Interfaces

### 7.1 Base connector

```python
class BaseConnector(ABC):
    def __init__(self, name: str, config: ConnectionConfig): ...

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def disconnect(self) -> None: ...

    @abstractmethod
    def register_tools(self, mcp: FastMCP) -> None:
        """Register all tools for this connection on the MCP server."""

    @property
    def tool_prefix(self) -> str:
        """e.g., 'pg_prod', 'mongo_analytics'"""

    @property
    def is_writable(self) -> bool:
        return self.config.access == "readwrite"
```

### 7.2 SSH tunnel

```python
class SSHTunnel:
    def __init__(self, ssh_config: SSHConfig, remote_host: str, remote_port: int): ...

    async def start(self) -> int:
        """Establish tunnel. Returns local port."""

    async def stop(self) -> None:
        """Tear down tunnel."""
```

### 7.3 Connection lifecycle

```
startup:
  1. Load + validate config
  2. For each connection:
     a. Create connector instance
     b. connector.register_tools(mcp)  -- registers tools (lazy connect)
  3. Start MCP server (stdio)

first tool call on a connection:
  1. If SSH configured: start tunnel -> get local_port -> rewrite connection string
  2. Connect to database
  3. Execute tool logic
  4. Return formatted result

shutdown:
  1. Disconnect all database connections
  2. Stop all SSH tunnels
```

---

## 8. Safety and Guardrails

### 8.1 Access control

- **readonly** connections: write tools (`execute`, `insert`, `update`, `delete`, `upload`) are **not registered** — they don't exist, not just blocked
- **readwrite** connections: DML only. DDL is **always blocked** (CREATE, DROP, ALTER, TRUNCATE, GRANT, REVOKE)
- `safety.py` parses SQL statements before execution and rejects:
  - DDL statements
  - Multiple statements (prevents `;DROP TABLE` injection)
  - DML on readonly connections (defense in depth)

### 8.2 Result limits

- `max_rows` per connection (default: 100) truncates large result sets
- Results include `truncated: true` flag and total count when applicable
- GCS `max_file_size_mb` (default: 10MB) prevents reading huge objects

### 8.3 Timeouts

- `timeout_seconds` per connection (default: 30)
- All queries/operations wrapped in async timeout
- SSH tunnel establishment has a separate 15-second timeout

### 8.4 Credential safety

- Connection strings use `${ENV_VAR}` references — secrets never stored in config file
- SSH keys referenced by path, passphrases via env var
- BigQuery/GCS use Application Default Credentials (no keys in config)

### 8.5 Connection management

- Connections are **lazy** — established on first tool call, not at startup
- PostgreSQL uses asyncpg connection pool
- MongoDB uses motor client (connection pool built-in)
- Graceful shutdown closes all connections and tunnels

---

## 9. Result Formatting

Results are returned as structured text optimized for LLM consumption.

**Query results** — markdown table:

```
Query: SELECT id, name, email FROM users LIMIT 3
Rows: 3 of 1,247 (truncated)
Connection: pg_prod (readonly)

| id | name        | email               |
|----|-------------|---------------------|
| 1  | Alice Smith | alice@example.com   |
| 2  | Bob Jones   | bob@example.com     |
| 3  | Carol White | carol@example.com   |
```

**Schema introspection** — structured text:

```
Table: public.users
Columns:
  - id: integer (PRIMARY KEY, NOT NULL)
  - name: varchar(255) (NOT NULL)
  - email: varchar(255) (UNIQUE, NOT NULL)
  - created_at: timestamptz (DEFAULT: now())

Indexes:
  - users_pkey: PRIMARY KEY (id)
  - users_email_key: UNIQUE (email)
```

**MongoDB schema inference:**

```
Collection: events (estimated 142,837 documents)
Sampled 100 documents. Field analysis:

  - _id: ObjectId (100%)
  - event_type: string (100%)  — values: "click", "view", "purchase"
  - user_id: string (98%)
  - timestamp: datetime (100%)
  - metadata: object (85%)
    - metadata.source: string (85%)
    - metadata.device: string (72%)
```

---

## 10. Implementation Plan

### Phase 1 — Foundation

| # | Task | Files |
| --- | --- | --- |
| 1 | Project scaffolding | `pyproject.toml` |
| 2 | Pydantic config models | `types.py` |
| 3 | Config loader with env var interpolation | `config.py` |
| 4 | Abstract base connector | `connectors/base.py` |
| 5 | SSH tunnel utility | `utils/ssh_tunnel.py` |
| 6 | Query safety module | `utils/safety.py` |
| 7 | Result formatters | `utils/formatters.py` |
| 8 | Server entry point with `sooperdb_list_connections` tool | `server.py`, `connection_manager.py` |
| 9 | Example config | `sooperdb-config.example.json` |
| 10 | Config + safety tests | `tests/` |

### Phase 2 — PostgreSQL connector

| # | Task |
| --- | --- |
| 11 | Implement `PostgreSQLConnector` with all 6 tools |
| 12 | SSH tunnel integration for PG |
| 13 | Tests (with/without SSH) |

### Phase 3 — MongoDB connector

| # | Task |
| --- | --- |
| 14 | Implement `MongoDBConnector` with all 8 tools |
| 15 | SSH tunnel integration for Mongo |
| 16 | Tests |

### Phase 4 — BigQuery connector

| # | Task |
| --- | --- |
| 17 | Implement `BigQueryConnector` with all 6 tools |
| 18 | Tests |

### Phase 5 — GCS connector

| # | Task |
| --- | --- |
| 19 | Implement `GCSConnector` with all 6 tools |
| 20 | Tests |

### Phase 6 — Polish

| # | Task |
| --- | --- |
| 21 | End-to-end error handling and edge cases |
| 22 | README with setup instructions, usage examples, and OpenCode config |

# sooperdb-mcp

One MCP server for all your databases. Connect PostgreSQL, MongoDB, BigQuery, and Google Cloud Storage to [OpenCode](https://opencode.ai), [Claude Code](https://docs.anthropic.com/en/docs/claude-code), or any MCP-compatible AI agent.

```
You:     "Show me the top 10 orders from the prod database"
Agent:   → pg_prod_query("SELECT * FROM orders ORDER BY created_at DESC LIMIT 10")
```

---

## What it does

sooperdb-mcp runs locally as an MCP server. Your AI agent connects to it over stdio, discovers your databases, and uses them as tools -- querying data, introspecting schemas, and executing writes if you allow it.

```
AI Agent (OpenCode / Claude Code)
    │
    │ stdio (MCP protocol)
    │
sooperdb-mcp
    ├── pg_prod     → PostgreSQL (via SSH tunnel)
    ├── pg_staging  → PostgreSQL (direct)
    ├── mongo_logs  → MongoDB
    ├── bq_data     → BigQuery
    └── gcs_assets  → Google Cloud Storage
```

### Supported backends

| Backend | Driver | SSH tunnel | Tools |
|---------|--------|------------|-------|
| PostgreSQL | asyncpg | Yes | 6 (schema, query, sample, execute) |
| MongoDB | motor | Yes | 8 (find, aggregate, insert, update, delete) |
| BigQuery | google-cloud-bigquery | No | 6 (datasets, query, sample, insert) |
| GCS | google-cloud-storage | No | 6 (list, read, upload, delete) |

### Key features

- **Multiple connections** -- connect to N databases of any type, each with its own name and tools
- **Per-connection access control** -- `readonly` (default) or `readwrite` (DML only, DDL always blocked)
- **SSH tunneling** -- reach databases behind bastion hosts (PostgreSQL and MongoDB)
- **Schema introspection** -- the agent can explore tables, columns, indexes, and collection schemas before querying
- **Safety guardrails** -- DDL blocking, multi-statement injection prevention, row limits, query timeouts
- **Lazy connections** -- databases are only connected when a tool is first called
- **Docker support** -- build once, run anywhere

---

## Quick start

### 1. Clone and build

```bash
git clone https://github.com/sanketpisat/sooperdb-mcp.git
cd sooperdb-mcp

# Docker (recommended)
docker compose build

# Or without Docker
uv sync
```

### 2. Configure your connections

```bash
cp sooperdb-config.example.json sooperdb-config.json
```

Edit `sooperdb-config.json`. A simple example with one PostgreSQL database:

```json
{
  "connections": [
    {
      "name": "prod",
      "type": "postgresql",
      "connection_string": "${PG_PROD_URL}",
      "access": "readonly"
    }
  ]
}
```

Values wrapped in `${...}` are resolved from environment variables, so secrets never appear in the config file.

Create a `.env` file with your secrets:

```
PG_PROD_URL=postgresql://user:password@host:5432/mydb
```

### 3. Add to OpenCode

Add the MCP server to your OpenCode config (`~/.config/opencode/opencode.json` for global, or `opencode.jsonc` in your project):

**With Docker:**

```jsonc
{
  "mcp": {
    "sooperdb": {
      "type": "local",
      "command": [
        "docker", "run", "--rm", "-i",
        "--env-file", "/path/to/sooperdb-mcp/.env",
        "-v", "/path/to/sooperdb-config.json:/app/sooperdb-config.json:ro",
        "sooperdb-mcp"
      ]
    }
  }
}
```

**Without Docker:**

```jsonc
{
  "mcp": {
    "sooperdb": {
      "type": "local",
      "command": ["uv", "run", "--directory", "/path/to/sooperdb-mcp", "sooperdb-mcp"],
      "environment": {
        "SOOPERDB_CONFIG": "/path/to/sooperdb-config.json",
        "PG_PROD_URL": "postgresql://user:password@host:5432/mydb"
      }
    }
  }
}
```

### 4. Use it

Restart OpenCode and start prompting:

```
List my database connections. use sooperdb
```

```
Show me the tables in the prod database. use sooperdb
```

```
What are the top 10 users by signup date? use sooperdb
```

The agent will call `sooperdb_list_connections` to discover your databases, then use the appropriate tools to answer your question.

---

## Configuration

### Config file

The config file is a JSON file pointed to by `SOOPERDB_CONFIG` (env var) or `./sooperdb-config.json` (default). It defines your connections and global defaults.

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
      "name": "analytics",
      "type": "mongodb",
      "connection_string": "${MONGO_URL}",
      "database": "analytics",
      "access": "readonly"
    },
    {
      "name": "warehouse",
      "type": "bigquery",
      "project_id": "my-gcp-project",
      "access": "readonly"
    },
    {
      "name": "assets",
      "type": "gcs",
      "project_id": "my-gcp-project",
      "access": "readonly"
    }
  ],
  "defaults": {
    "max_rows": 100,
    "timeout_seconds": 30,
    "access": "readonly"
  }
}
```

### Connection fields

**Common (all types):**

| Field | Required | Default | Description |
|-------|----------|---------|-------------|
| `name` | Yes | -- | Unique name. Used in tool prefixes (`pg_prod_*`). |
| `type` | Yes | -- | `postgresql`, `mongodb`, `bigquery`, or `gcs` |
| `access` | No | `readonly` | `readonly` or `readwrite` |
| `options.max_rows` | No | `100` | Max rows per query result |
| `options.timeout_seconds` | No | `30` | Per-operation timeout |

**Type-specific:**

| Type | Field | Required | Description |
|------|-------|----------|-------------|
| postgresql | `connection_string` | Yes | PostgreSQL URI |
| postgresql | `options.schema` | No | Default schema (default: `public`) |
| mongodb | `connection_string` | Yes | MongoDB URI |
| mongodb | `database` | Yes | Database name |
| bigquery | `project_id` | Yes | GCP project ID (uses ADC) |
| gcs | `project_id` | Yes | GCP project ID (uses ADC) |
| gcs | `options.max_file_size_mb` | No | Max readable file size (default: `10`) |

### SSH tunneling

PostgreSQL and MongoDB connections can tunnel through a bastion host. Add an `ssh` block to the connection:

```json
{
  "name": "prod",
  "type": "postgresql",
  "connection_string": "${PG_URL}",
  "ssh": {
    "host": "bastion.example.com",
    "port": 22,
    "user": "ubuntu",
    "key_file": "/path/to/key"
  }
}
```

SSH auth is resolved in order:

1. **ssh-agent** -- keys loaded via `ssh-add`
2. **Explicit key file** -- `key_file` in config
3. **Default keys** -- `~/.ssh/id_ed25519`, `~/.ssh/id_rsa`

With Docker, mount your key into the container:

```jsonc
"command": [
  "docker", "run", "--rm", "-i",
  "-v", "/path/to/key:/keys/mykey:ro",
  // ... rest of command
]
```

And set `key_file` to `/keys/mykey` in the config.

### GCP authentication

BigQuery and GCS use [Application Default Credentials](https://cloud.google.com/docs/authentication/application-default-credentials):

```bash
gcloud auth application-default login
```

### Access modes

| Mode | Behavior |
|------|----------|
| `readonly` | Write tools are **not registered**. Only schema introspection and read queries. |
| `readwrite` | Read tools + DML (INSERT, UPDATE, DELETE). **DDL is always blocked** (CREATE, DROP, ALTER, TRUNCATE). |

---

## Tools reference

Tools are dynamically registered per connection and named `{type}_{name}_{action}`.

### `sooperdb_list_connections`

Lists all configured connections. Call this first to discover what's available.

### PostgreSQL -- `pg_{name}_*`

| Tool | Description | Access |
|------|-------------|--------|
| `list_schemas` | List all schemas in the database | read |
| `list_tables` | List tables and views in a schema | read |
| `describe_table` | Columns, types, constraints, indexes | read |
| `query` | Execute a SQL query (SELECT) | read |
| `get_sample` | Get N sample rows from a table | read |
| `execute` | Execute DML (INSERT/UPDATE/DELETE) | write |

### MongoDB -- `mongo_{name}_*`

| Tool | Description | Access |
|------|-------------|--------|
| `list_collections` | List all collections | read |
| `describe_collection` | Infer schema by sampling documents | read |
| `find` | Query with filter, projection, sort, limit | read |
| `aggregate` | Run an aggregation pipeline | read |
| `count` | Count documents matching a filter | read |
| `insert` | Insert one or many documents | write |
| `update` | Update matching documents | write |
| `delete` | Delete matching documents | write |

### BigQuery -- `bq_{name}_*`

| Tool | Description | Access |
|------|-------------|--------|
| `list_datasets` | List all datasets in the project | read |
| `list_tables` | List tables in a dataset | read |
| `describe_table` | Schema, partitioning, clustering, row count | read |
| `query` | Execute a SQL query | read |
| `get_sample` | Get N sample rows from a table | read |
| `insert` | Streaming insert rows | write |

### GCS -- `gcs_{name}_*`

| Tool | Description | Access |
|------|-------------|--------|
| `list_buckets` | List all accessible buckets | read |
| `list_objects` | List objects with optional prefix filter | read |
| `read_object` | Read file content (text or base64 for binary) | read |
| `get_metadata` | Size, content type, timestamps, custom metadata | read |
| `upload` | Upload text/JSON content | write |
| `delete` | Delete an object | write |

---

## Safety

| Guard | What it does |
|-------|-------------|
| DDL blocking | CREATE, DROP, ALTER, TRUNCATE always rejected, even on readwrite |
| Multi-statement prevention | Queries with `;` separating multiple statements are rejected |
| Row limits | Configurable per connection (default: 100). Results are truncated with a flag. |
| Timeouts | Configurable per connection (default: 30s). Operations that exceed the timeout are cancelled. |
| Write tool gating | Readonly connections don't register write tools at all -- they don't exist, not just denied |
| Secret isolation | Connection strings use `${ENV_VAR}` references. Secrets live in `.env`, never in the config file. |

---

## Project structure

```
sooperdb-mcp/
├── src/sooperdb_mcp/
│   ├── server.py              # MCP server entry point
│   ├── config.py              # Config loading + env var interpolation
│   ├── types.py               # Pydantic models
│   ├── connection_manager.py  # Connector lifecycle management
│   ├── connectors/
│   │   ├── base.py            # Abstract base connector
│   │   ├── postgresql.py      # asyncpg
│   │   ├── mongodb.py         # motor
│   │   ├── bigquery.py        # google-cloud-bigquery
│   │   └── gcs.py             # google-cloud-storage
│   └── utils/
│       ├── ssh_tunnel.py      # asyncssh tunnel management
│       ├── safety.py          # SQL validation
│       └── formatters.py      # LLM-friendly result formatting
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── uv.lock
├── sooperdb-config.example.json
└── SPEC.md                    # Full technical specification
```

## Development

```bash
# Install dependencies
uv sync

# Run the server locally
SOOPERDB_CONFIG=./sooperdb-config.json uv run sooperdb-mcp

# Build Docker image
docker compose build

# Smoke test Docker image
echo '{"connections":[]}' > /tmp/test.json
echo '{}' | docker run --rm -i -v /tmp/test.json:/app/sooperdb-config.json:ro sooperdb-mcp
```

## License

MIT

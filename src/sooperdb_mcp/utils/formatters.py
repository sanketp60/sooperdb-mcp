"""Result formatting utilities for LLM-friendly output."""

from __future__ import annotations

from typing import Any

from sooperdb_mcp.types import QueryResult


def format_query_result(result: QueryResult) -> str:
    """Format a QueryResult as a markdown table with metadata header."""
    lines: list[str] = []

    # Header with metadata
    if result.query:
        lines.append(f"Query: {result.query}")

    truncated_info = ""
    if result.truncated and result.total_count is not None:
        truncated_info = f" of {result.total_count:,} total (truncated)"
    elif result.truncated:
        truncated_info = " (truncated)"
    lines.append(f"Rows: {result.row_count:,}{truncated_info}")
    lines.append(f"Connection: {result.connection_name} ({result.access_mode})")
    lines.append("")

    if not result.columns or not result.rows:
        lines.append("(no results)")
        return "\n".join(lines)

    # Build markdown table
    # Calculate column widths
    col_widths = [len(str(c)) for c in result.columns]
    for row in result.rows:
        for i, val in enumerate(row):
            if i < len(col_widths):
                col_widths[i] = max(col_widths[i], len(_format_cell(val)))

    # Header row
    header = "| " + " | ".join(
        str(c).ljust(col_widths[i]) for i, c in enumerate(result.columns)
    ) + " |"
    separator = "|-" + "-|-".join("-" * w for w in col_widths) + "-|"
    lines.append(header)
    lines.append(separator)

    # Data rows
    for row in result.rows:
        cells = []
        for i, val in enumerate(row):
            width = col_widths[i] if i < len(col_widths) else 0
            cells.append(_format_cell(val).ljust(width))
        lines.append("| " + " | ".join(cells) + " |")

    return "\n".join(lines)


def format_table_description(
    table_name: str,
    columns: list[dict[str, Any]],
    indexes: list[dict[str, Any]] | None = None,
    extra_info: dict[str, Any] | None = None,
) -> str:
    """Format a table schema description for LLM consumption."""
    lines: list[str] = []
    lines.append(f"Table: {table_name}")

    if extra_info:
        for key, value in extra_info.items():
            lines.append(f"{key}: {value}")

    lines.append("Columns:")
    for col in columns:
        col_name = col.get("name", "?")
        col_type = col.get("type", "?")
        modifiers: list[str] = []
        if col.get("primary_key"):
            modifiers.append("PRIMARY KEY")
        if col.get("not_null") or not col.get("nullable", True):
            modifiers.append("NOT NULL")
        if col.get("unique"):
            modifiers.append("UNIQUE")
        if col.get("default") is not None:
            modifiers.append(f"DEFAULT: {col['default']}")
        if col.get("description"):
            modifiers.append(f'"{col["description"]}"')

        modifier_str = f" ({', '.join(modifiers)})" if modifiers else ""
        lines.append(f"  - {col_name}: {col_type}{modifier_str}")

    if indexes:
        lines.append("")
        lines.append("Indexes:")
        for idx in indexes:
            idx_name = idx.get("name", "?")
            idx_type = idx.get("type", "INDEX")
            idx_cols = idx.get("columns", [])
            lines.append(f"  - {idx_name}: {idx_type} ({', '.join(idx_cols)})")

    return "\n".join(lines)


def format_collection_schema(
    collection_name: str,
    doc_count: int | None,
    fields: list[dict[str, Any]],
    sample_size: int = 100,
) -> str:
    """Format a MongoDB collection schema inference for LLM consumption."""
    lines: list[str] = []

    count_str = f"{doc_count:,}" if doc_count is not None else "unknown"
    lines.append(f"Collection: {collection_name} (estimated {count_str} documents)")
    lines.append(f"Sampled {sample_size} documents. Field analysis:")
    lines.append("")

    for field in fields:
        name = field.get("name", "?")
        ftype = field.get("type", "?")
        pct = field.get("frequency", 0)
        extra = ""
        if field.get("sample_values"):
            vals = ", ".join(f'"{v}"' for v in field["sample_values"][:5])
            extra = f' -- values: {vals}'
        lines.append(f"  - {name}: {ftype} ({pct:.0%}){extra}")

    return "\n".join(lines)


def format_list(items: list[str], header: str = "") -> str:
    """Format a simple list of items."""
    lines: list[str] = []
    if header:
        lines.append(header)
        lines.append("")
    for item in items:
        lines.append(f"  - {item}")
    if not items:
        lines.append("  (none)")
    return "\n".join(lines)


def format_error(error: str, connection_name: str = "") -> str:
    """Format an error message."""
    prefix = f"[{connection_name}] " if connection_name else ""
    return f"{prefix}Error: {error}"


def _format_cell(value: Any) -> str:
    """Format a single cell value for display in a markdown table."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, bytes):
        return f"<binary {len(value)} bytes>"
    s = str(value)
    # Truncate very long values
    if len(s) > 200:
        return s[:197] + "..."
    # Replace newlines for table display
    return s.replace("\n", "\\n").replace("|", "\\|")

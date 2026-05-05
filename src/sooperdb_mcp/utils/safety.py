"""Query safety validation: SQL parsing, DML-only enforcement, statement validation."""

from __future__ import annotations

import re


# SQL keywords that indicate DDL (always blocked, even in readwrite mode)
_DDL_KEYWORDS = {
    "CREATE",
    "DROP",
    "ALTER",
    "TRUNCATE",
    "RENAME",
    "GRANT",
    "REVOKE",
    "COMMENT",
}

# SQL keywords that indicate DML (allowed in readwrite mode only)
_DML_WRITE_KEYWORDS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "MERGE",
    "UPSERT",
}

# SQL keywords that indicate read-only queries
_READ_KEYWORDS = {
    "SELECT",
    "WITH",  # CTEs typically lead to SELECT
    "EXPLAIN",
    "SHOW",
}

# Dangerous patterns to detect multi-statement injection
_MULTI_STATEMENT_PATTERN = re.compile(r";\s*\S", re.IGNORECASE)


class QuerySafetyError(Exception):
    """Raised when a query fails safety validation."""

    pass


def _get_first_keyword(sql: str) -> str | None:
    """Extract the first significant SQL keyword from a query."""
    # Strip comments and leading whitespace
    cleaned = re.sub(r"--[^\n]*", "", sql)  # line comments
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)  # block comments
    cleaned = cleaned.strip()

    if not cleaned:
        return None

    # Get first word
    match = re.match(r"(\w+)", cleaned, re.IGNORECASE)
    return match.group(1).upper() if match else None


def validate_sql(sql: str, readonly: bool = True) -> None:
    """Validate a SQL query for safety.

    Args:
        sql: The SQL query string to validate.
        readonly: If True, only SELECT queries are allowed.

    Raises:
        QuerySafetyError: If the query fails validation.
    """
    if not sql or not sql.strip():
        raise QuerySafetyError("Empty query")

    stripped = sql.strip()

    # Check for multiple statements (;-separated)
    # Allow trailing semicolons but not mid-query ones
    without_trailing = stripped.rstrip(";").strip()
    if _MULTI_STATEMENT_PATTERN.search(without_trailing):
        raise QuerySafetyError(
            "Multiple SQL statements detected. Only single statements are allowed."
        )

    first_keyword = _get_first_keyword(stripped)
    if first_keyword is None:
        raise QuerySafetyError("Could not parse SQL statement")

    # Always block DDL
    if first_keyword in _DDL_KEYWORDS:
        raise QuerySafetyError(
            f"DDL statement '{first_keyword}' is not allowed. "
            "Only data queries and DML (INSERT/UPDATE/DELETE) are permitted."
        )

    # In readonly mode, only allow read queries
    if readonly:
        if first_keyword in _DML_WRITE_KEYWORDS:
            raise QuerySafetyError(
                f"Write operation '{first_keyword}' is not allowed on a readonly connection."
            )
        if first_keyword not in _READ_KEYWORDS:
            raise QuerySafetyError(
                f"Statement '{first_keyword}' is not allowed on a readonly connection. "
                "Only SELECT queries are permitted."
            )
    else:
        # Readwrite mode: allow reads + DML, still block DDL
        allowed = _READ_KEYWORDS | _DML_WRITE_KEYWORDS
        if first_keyword not in allowed:
            raise QuerySafetyError(
                f"Statement '{first_keyword}' is not allowed. "
                "Only SELECT and DML (INSERT/UPDATE/DELETE) statements are permitted."
            )


def validate_mongo_readonly(operation: str) -> None:
    """Validate that a MongoDB operation is allowed in readonly mode.

    Args:
        operation: The operation name (e.g., 'find', 'insert', 'update', 'delete').

    Raises:
        QuerySafetyError: If the operation is a write operation.
    """
    write_ops = {"insert", "update", "delete", "replace", "drop", "create", "rename"}
    if operation.lower() in write_ops:
        raise QuerySafetyError(
            f"Write operation '{operation}' is not allowed on a readonly connection."
        )

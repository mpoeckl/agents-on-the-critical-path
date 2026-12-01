"""Person-operated sample system-of-record interface (section 15.5)."""

import argparse
import json
import os
from collections.abc import Mapping
from typing import Any
from uuid import uuid4


def commit_sample_change(
    connection: Any,
    *,
    changes: Mapping[str, Mapping[str, Any]],
    author: str,
    handoff_id: str | None = None,
    commit_ref: str | None = None,
) -> str:
    """Commit changes and their feed entries atomically (sections 5.4 and 15.5).

    The caller supplies a fresh, dedicated non-autocommit connection with person-operated
    write access. This function owns the transaction and returns the shared commit reference.
    """
    if getattr(connection, "autocommit", False):
        raise ValueError("A non-autocommit connection is required")
    commit_ref = commit_ref if commit_ref is not None else f"sample-commit:{uuid4()}"
    for value in (author, commit_ref):
        if not isinstance(value, str) or not value.strip() or len(value) > 255:
            raise ValueError("Author and commit reference must be non-empty strings")
    if handoff_id is not None and (
        not isinstance(handoff_id, str) or not handoff_id.strip() or len(handoff_id) > 255
    ):
        raise ValueError("Hand-off ID must be a non-empty string")
    if not isinstance(changes, Mapping) or not changes:
        raise ValueError("At least one record change is required")
    for object_id, fields in changes.items():
        if not isinstance(object_id, str) or not object_id.strip() or len(object_id) > 255:
            raise ValueError("Invalid object ID")
        if (
            not isinstance(fields, Mapping)
            or not fields
            or not all(isinstance(key, str) and key for key in fields)
        ):
            raise ValueError("Fields must be a non-empty mapping with non-empty string keys")
        if "plannedEffort" in fields and (
            type(fields["plannedEffort"]) is not int
            or not -(2**31) <= fields["plannedEffort"] < 2**31
        ):
            raise ValueError("plannedEffort must be a SQL integer")
        json.dumps(dict(fields), allow_nan=False)

    try:
        cursor = connection.cursor()
        # A transaction-owned lock serialises identity allocation until commit or rollback.
        cursor.execute(
            """
            IF @@TRANCOUNT = 0 BEGIN TRANSACTION;
            DECLARE @result int;
            EXEC @result = sys.sp_getapplock
                @Resource = N'sample.change.commit', @LockMode = N'Exclusive',
                @LockOwner = N'Transaction', @LockTimeout = 10000;
            IF @result < 0 THROW 51100, 'sample-commit-lock-failed', 1;
            """
        )
        if cursor.execute(
            "SELECT TOP (1) 1 FROM sample.change WHERE commit_ref = ?", commit_ref
        ).fetchone():
            raise ValueError("Commit reference already exists")
        records = {}
        for object_id in changes:
            row = cursor.execute(
                "SELECT version, fields, source_id, organisational_unit, data_class, "
                "restrictions, planned_effort FROM sample.record WITH (UPDLOCK, HOLDLOCK) "
                "WHERE object_id = ?",
                object_id,
            ).fetchone()
            if row is None:
                raise ValueError("Sample record not found")
            records[object_id] = row
        committed_at = cursor.execute(
            "SELECT CONVERT(nvarchar(33), SYSUTCDATETIME(), 126) + N'+00:00'"
        ).fetchone()[0]
        for object_id, fields in changes.items():
            row = records[object_id]
            version_before = int(row[0])
            current_fields = json.loads(row[1])
            current_fields.update(fields)
            current_json = json.dumps(current_fields, allow_nan=False, separators=(",", ":"))
            changes_json = json.dumps(dict(fields), allow_nan=False, separators=(",", ":"))
            version_after = version_before + 1
            cursor.execute(
                "UPDATE sample.record SET version = ?, fields = ?, planned_effort = ?, "
                "handoff_id = ?, author = ?, committed_at = ? WHERE object_id = ?",
                version_after,
                current_json,
                fields.get("plannedEffort", row[6]),
                handoff_id,
                author,
                committed_at,
                object_id,
            )
            cursor.execute(
                "INSERT INTO sample.change "
                "(commit_ref, object_id, source_id, organisational_unit, data_class, "
                "restrictions, handoff_id, committed_at, author, changed_fields, "
                "version_before, version_after) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                commit_ref,
                object_id,
                row[2],
                row[3],
                row[4],
                row[5],
                handoff_id,
                committed_at,
                author,
                changes_json,
                version_before,
                version_after,
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return commit_ref


def main() -> None:
    """Run the person-operated commit interface from section 15.5."""
    parser = argparse.ArgumentParser(description="Commit synthetic sample record changes.")
    parser.add_argument(
        "--connection-string", default=os.environ.get("SAMPLE_ADMIN_CONNECTION_STRING")
    )
    parser.add_argument("--author", required=True)
    parser.add_argument("--handoff-id")
    parser.add_argument("--changes", required=True, help="JSON object mapping record IDs to fields")
    args = parser.parse_args()
    if not args.connection_string:
        parser.error(
            "Provide an administrative connection string or set SAMPLE_ADMIN_CONNECTION_STRING"
        )
    try:
        import mssql_python

        changes = json.loads(args.changes)
        connection = mssql_python.connect(args.connection_string, autocommit=False)
        try:
            commit_sample_change(
                connection, changes=changes, author=args.author, handoff_id=args.handoff_id
            )
        finally:
            connection.close()
    except Exception:
        parser.exit(1, "Sample commit failed.\n")
    print("Sample commit completed.")


if __name__ == "__main__":
    main()

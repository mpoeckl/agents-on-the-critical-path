"""Read-only sample system connector from sections 5.4 and 11.6."""

import json
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from typing import Any, Protocol

from critical_path.connectors import (
    ChangeBatch,
    ChangedField,
    CommittedChange,
    FeedPosition,
    MatchRule,
    ObjectVersion,
    Query,
    ReferenceCheck,
    SourceChange,
    SourceRecord,
)
from critical_path.core.errors import ContentFreeError
from critical_path.security.labels import DataClass, Label
from critical_path.security.scope import AccessScope, can_see


class Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> Any: ...

    def fetchall(self) -> list[Any]: ...

    def close(self) -> None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def close(self) -> None: ...


def _label(data_class: int, restrictions: str) -> Label:
    value = json.loads(restrictions)
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError("Invalid source label")
    return Label(DataClass(data_class), frozenset(value))


def _fields(value: str) -> dict[str, Any]:
    result = json.loads(value)
    if not isinstance(result, dict):
        raise ValueError("Invalid source fields")
    return result


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Source time must be timezone aware")
    return value.astimezone(UTC)


class SqlReadConnector:
    """Query the sample tables without any write or commit operations (section 11.6)."""

    def __init__(
        self, connection_factory: Callable[[], Connection], batch_limit: int = 500
    ) -> None:
        """Use fresh read-only connections and bound change batches under section 11.6."""
        if type(batch_limit) is not int or not 1 <= batch_limit <= 2147483647:
            raise ValueError("Batch limit must be a positive SQL integer")
        self._connection_factory = connection_factory
        self._batch_limit = batch_limit

    def _select(self, sql: str, *parameters: object) -> list[Any]:
        connection = self._connection_factory()
        try:
            with closing(connection.cursor()) as cursor:
                cursor.execute(sql, *parameters)
                return cursor.fetchall()
        finally:
            connection.close()

    def read(self, query: Query, scope: AccessScope) -> list[SourceRecord]:
        """Filter sample records by their labels and object IDs (section 11.6)."""
        if len(query.object_ids) > 2000:
            raise ContentFreeError("validation")
        placeholders = ", ".join("?" for _ in query.object_ids)
        sql = (
            "SELECT object_id, source_id, version, fields, data_class, restrictions, "  # noqa: S608
            "organisational_unit FROM sample.record WHERE object_id IN (" + placeholders + ")"
        )
        rows = self._select(sql, *query.object_ids)
        retrieved_at = datetime.now(UTC)
        records = []
        for object_id, source_id, version, fields, data_class, restrictions, unit in rows:
            source_label = _label(data_class, restrictions)
            label = Label(source_label.data_class, source_label.restrictions | {unit})
            if unit in scope.organisational_units and can_see(scope, label):
                records.append(
                    SourceRecord(
                        source_system=source_id,
                        source_id=object_id,
                        source_version=str(version),
                        retrieved_at=retrieved_at,
                        fields=_fields(fields),
                        label=label,
                        organisational_unit=unit,
                    )
                )
        return records

    def validate(self, object_ids: list[str], sender: str) -> list[ReferenceCheck]:
        """Check each reference and its reporter without returning fields, section 11.6."""
        if (
            not 1 <= len(object_ids) <= 10
            or any(not item for item in object_ids)
            or not sender.strip()
        ):
            raise ContentFreeError("validation")
        placeholders = ", ".join("?" for _ in object_ids)
        rows = self._select(
            "SELECT object_id, version, organisational_unit, fields FROM sample.record "  # noqa: S608
            f"WHERE object_id IN ({placeholders})",
            *object_ids,
        )
        records = {str(row[0]): row for row in rows}
        checks = []
        for object_id in object_ids:
            row = records.get(object_id)
            if row is None:
                checks.append(
                    ReferenceCheck(
                        objectId=object_id,
                        exists=False,
                        version=None,
                        organisationalUnit=None,
                        senderPermitted=False,
                    )
                )
                continue
            fields = _fields(row[3])
            reporters = fields.get("reporters")
            checks.append(
                ReferenceCheck(
                    objectId=object_id,
                    exists=True,
                    version=str(row[1]),
                    organisationalUnit=row[2],
                    senderPermitted=isinstance(reporters, list) and sender in reporters,
                )
            )
        return checks

    def changes(self, since: FeedPosition) -> ChangeBatch:
        """Return a bounded batch after the position in order under section 11.6."""
        value = since.value
        if not value.isascii() or not value.isdecimal() or len(value) > 19:
            raise ContentFreeError("validation")
        position = int(value)
        if position > 9223372036854775807:
            raise ContentFreeError("validation")
        rows = self._select(
            f"SELECT TOP ({self._batch_limit}) position, object_id, version_before, "  # noqa: S608
            "version_after, committed_at, data_class, restrictions, handoff_id, "
            "source_id, organisational_unit "
            "FROM sample.change WHERE position > ? ORDER BY position",
            position,
        )
        records = tuple(
            SourceChange(
                source_system=row[8],
                organisational_unit=row[9],
                object_id=row[1],
                version_before=str(row[2]),
                version_after=str(row[3]),
                committed_at=_utc(row[4]),
                label=_label(row[5], row[6]),
                reference_field=row[7],
            )
            for row in rows
        )
        last = rows[-1][0] if rows else position
        return ChangeBatch(changes=records, position=FeedPosition(value=str(last)))

    def read_back(self, match: MatchRule) -> list[CommittedChange]:
        """Find every candidate without comparing values under section 5.4."""
        if match.handoff_id is not None:
            where = "handoff_id = ?"
            args: tuple[object, ...] = (match.handoff_id,)
        else:
            if match.objects is None:
                raise ContentFreeError("validation")
            if len(match.objects) > 1997:
                raise ContentFreeError("validation")
            placeholders = ", ".join("?" for _ in match.objects)
            where = (
                "object_id IN (" + placeholders + ") AND committed_at >= ? AND committed_at <= ?"
            )
            args = (*match.objects, match.start, match.end)
            if match.user is not None:
                where += " AND author = ?"
                args += (match.user,)
        rows = self._select(
            "SELECT commit_ref, object_id, committed_at, author, changed_fields, version_before, "  # noqa: S608
            "version_after, handoff_id FROM sample.change WHERE commit_ref IN "
            "(SELECT commit_ref FROM sample.change WHERE " + where + ") ORDER BY position",
            *args,
        )
        grouped: dict[str, list[Any]] = {}
        for row in rows:
            grouped.setdefault(row[0], []).append(row)
        result = []
        for commit_ref, items in grouped.items():
            first = items[0]
            if any((row[2], row[3], row[7]) != (first[2], first[3], first[7]) for row in items):
                raise ValueError("Inconsistent commit evidence")
            result.append(
                CommittedChange(
                    commitRef=commit_ref,
                    committedAt=_utc(first[2]),
                    author=first[3],
                    changedFields=tuple(
                        ChangedField(object=row[1], field=field, value=value)
                        for row in items
                        for field, value in _fields(row[4]).items()
                    ),
                    versionsBefore=tuple(
                        ObjectVersion(object=row[1], version=str(row[5])) for row in items
                    ),
                    versionsAfter=tuple(
                        ObjectVersion(object=row[1], version=str(row[6])) for row in items
                    ),
                    referenceField=first[7],
                )
            )
        return result

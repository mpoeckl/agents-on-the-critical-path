"""Sample guidance indexing and retrieval under sections 4.6 and 4.13."""

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from critical_path.connectors import Query
from critical_path.connectors.interfaces import ReadConnector
from critical_path.core.errors import ContentFreeError
from critical_path.models import EmbeddingModel, ModelRole
from critical_path.security.labels import DataClass
from critical_path.security.scope import AccessScope, can_see

from tool_gateway.sample_tools import _RESULT_SCHEMA
from tool_gateway.tools import Tool, ToolResult


@contextmanager
def _document_connection(connection_factory: Callable[[], Any], object_id: str) -> Iterator[Any]:
    resource = "guidance-index:" + object_id
    if len(resource.encode("utf-16-le")) > 510:
        resource = "guidance-index-hash:" + hashlib.sha256(object_id.encode("utf-8")).hexdigest()
    connection = connection_factory()
    cursor_stack = ExitStack()
    locked = False
    try:
        row = (
            cursor_stack.enter_context(closing(connection.cursor()))
            .execute(
                "DECLARE @result int; EXEC @result = sys.sp_getapplock @Resource = ?, "
                "@LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 60000; "
                "SELECT @result",
                resource,
            )
            .fetchone()
        )
        if row is None or row[0] < 0:
            raise ContentFreeError("source-unavailable")
        locked = True
        connection.commit()
        yield connection
    finally:
        try:
            if locked:
                cursor_stack.enter_context(closing(connection.cursor())).execute(
                    "EXEC sys.sp_releaseapplock @Resource = ?, @LockOwner = 'Session'",
                    resource,
                )
        finally:
            cursor_stack.close()
            connection.close()


def _segments(text: str) -> list[str]:
    result: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text.strip()):
        paragraph = paragraph.strip()
        while len(paragraph) > 1000:
            boundaries = list(re.finditer(r"\s+", paragraph[:1001]))
            split = boundaries[-1].start() if boundaries else 0
            if split <= 0:
                split = 1000
            result.append(paragraph[:split].strip())
            paragraph = paragraph[split:].strip()
        if paragraph:
            result.append(paragraph)
    return result


def index_documents(
    connection_factory: Callable[[], Any],
    connector: ReadConnector,
    embeddings: EmbeddingModel,
    documents: Iterable[tuple[str, str, Iterable[str]]],
    *,
    role: ModelRole,
) -> dict[str, str | None]:
    """Replace each document's segments from connector reads under section 4.6."""
    results: dict[str, str | None] = {}
    for object_id, unit, restrictions in documents:
        with _document_connection(connection_factory, object_id) as connection:
            processed, version = _index_document(
                connection, connector, embeddings, role, object_id, unit, restrictions
            )
            if processed:
                results[object_id] = version
    return results


def _index_document(
    connection: Any,
    connector: ReadConnector,
    embeddings: EmbeddingModel,
    role: ModelRole,
    object_id: str,
    unit: str,
    restrictions: Iterable[str],
) -> tuple[bool, str | None]:
    try:
        record, title, segments, vectors = _prepare_document(
            connector, embeddings, role, object_id, unit, restrictions
        )
        deleted = _delete_document(connection, object_id)
        _replace_document(connection, role, record, title, segments, vectors)
        connection.commit()
        return record is not None or deleted, record.source_version if segments else None
    except Exception:
        connection.rollback()
        raise


def _delete_document(connection: Any, object_id: str) -> bool:
    with closing(connection.cursor()) as cursor:
        cursor.execute(
            "DELETE FROM retrieval.segment WHERE source = ? "
            "AND source_id COLLATE Latin1_General_100_BIN2 = ? COLLATE Latin1_General_100_BIN2 "
            "AND DATALENGTH(source_id) = DATALENGTH(CAST(? AS nvarchar(255)))",
            "sample-guidance",
            object_id,
            object_id,
        )
        return bool(cursor.rowcount > 0)


def _prepare_document(
    connector: ReadConnector,
    embeddings: EmbeddingModel,
    role: ModelRole,
    object_id: str,
    unit: str,
    restrictions: Iterable[str],
) -> tuple[Any, str, list[str], list[list[float]]]:
    scope = AccessScope(frozenset({unit}), DataClass.DC4, frozenset(restrictions))
    records = connector.read(Query(object_ids=(object_id,)), scope)
    if len(records) > 1:
        raise ContentFreeError("source-refused")
    if any(
        record.source_id != object_id
        or record.organisational_unit != unit
        or not can_see(scope, record.label)
        for record in records
    ):
        return None, "", [], []
    record = records[0] if records and records[0].source_system == "sample-guidance" else None
    segments: list[str] = []
    vectors: list[list[float]] = []
    title = ""
    if record is not None:
        raw_title, raw_text = record.fields.get("title"), record.fields.get("text")
        if (
            record.fields.get("withdrawn") is True
            or not isinstance(raw_title, str)
            or not raw_title
            or len(raw_title) > 2000
            or not isinstance(raw_text, str)
            or record.label.data_class.name not in role.data_classes
        ):
            return record, "", [], []
        title = raw_title
        segments = _segments(raw_text)
        for offset in range(0, len(segments), 64):
            vectors.extend(
                embeddings.embed([f"{title}\n{part}" for part in segments[offset : offset + 64]])
            )
    return record, title, segments, vectors


def _replace_document(
    connection: Any,
    role: ModelRole,
    record: Any,
    title: str,
    segments: list[str],
    vectors: list[list[float]],
) -> None:
    if record is not None:
        with closing(connection.cursor()) as cursor:
            for ordinal, (segment, vector) in enumerate(zip(segments, vectors, strict=True)):
                cursor.execute(
                    "INSERT INTO retrieval.segment "
                    "(segment_id, source, source_id, source_version, ordinal, "
                    "organisational_unit, data_class, restrictions, title, text, embedding, "
                    "embedding_model, indexed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CAST(? AS vector(384)), ?, ?)",
                    str(uuid4()),
                    record.source_system,
                    record.source_id,
                    record.source_version,
                    ordinal,
                    record.organisational_unit,
                    int(record.label.data_class),
                    json.dumps(sorted(record.label.restrictions)),
                    title,
                    segment,
                    json.dumps(vector, allow_nan=False),
                    role.model,
                    datetime.now(UTC),
                )


def remove_documents(connection_factory: Callable[[], Any], object_ids: Iterable[str]) -> None:
    """Remove indexed guidance documents under section 4.6."""
    for object_id in object_ids:
        with _document_connection(connection_factory, object_id) as connection:
            try:
                _delete_document(connection, object_id)
                connection.commit()
            except Exception:
                connection.rollback()
                raise


def search(
    connection_factory: Callable[[], Any],
    embeddings: EmbeddingModel,
    scope: AccessScope,
    text: str,
    limit: int,
    *,
    role: ModelRole,
) -> list[dict[str, Any]]:
    """Filter before exact vector and keyword ranking and fuse results under section 4.6."""
    if not scope.organisational_units or not text.strip():
        return []
    vector = embeddings.embed([text])[0]
    words = re.findall(r"[^\W\d_]{3,}", text.casefold())[:8]
    patterns = [
        "%" + word.replace("~", "~~").replace("%", "~%").replace("_", "~_").replace("[", "~[") + "%"
        for word in words
    ]
    connection = connection_factory()
    try:
        connection.commit()
        with closing(connection.cursor()) as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
        connection.commit()
        with closing(connection.cursor()) as cursor:
            rows = cursor.execute(
                """
            DECLARE @model nvarchar(255) = ?, @clearance int = ?,
                    @units nvarchar(max) = ?, @held nvarchar(max) = ?,
                    @vector vector(384) = CAST(? AS vector(384)), @words nvarchar(max) = ?,
                    @limit int = ?;
            WITH permitted AS (
                SELECT * FROM retrieval.segment AS s
                WHERE s.embedding_model COLLATE Latin1_General_100_BIN2 =
                      @model COLLATE Latin1_General_100_BIN2
                  AND DATALENGTH(s.embedding_model) = DATALENGTH(@model)
                  AND s.data_class <= @clearance
                  AND EXISTS (
                      SELECT 1 FROM OPENJSON(@units) AS u
                      WHERE u.value COLLATE Latin1_General_100_BIN2 =
                            s.organisational_unit COLLATE Latin1_General_100_BIN2
                        AND DATALENGTH(u.value) = DATALENGTH(s.organisational_unit)
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM OPENJSON(s.restrictions) AS r
                      WHERE NOT EXISTS (
                          SELECT 1 FROM OPENJSON(@held) AS h
                          WHERE h.value COLLATE Latin1_General_100_BIN2 =
                                r.value COLLATE Latin1_General_100_BIN2
                            AND DATALENGTH(h.value) = DATALENGTH(r.value)
                      )
                  )
            ),
            nearest AS (
                SELECT TOP (20) segment_id,
                    ROW_NUMBER() OVER (
                        ORDER BY VECTOR_DISTANCE('cosine', embedding, @vector), segment_id
                    ) AS rank
                FROM permitted
                ORDER BY VECTOR_DISTANCE('cosine', embedding, @vector), segment_id
            ),
            keyword_scores AS (
                SELECT s.segment_id, (
                    SELECT COUNT(*) FROM OPENJSON(@words) AS w
                    WHERE LOWER(s.title) LIKE w.value ESCAPE '~'
                       OR LOWER(s.text) LIKE w.value ESCAPE '~'
                ) AS matches
                FROM permitted AS s
            ),
            keywords AS (
                SELECT TOP (20) segment_id,
                    ROW_NUMBER() OVER (ORDER BY matches DESC, segment_id) AS rank
                FROM keyword_scores WHERE matches > 0
                ORDER BY matches DESC, segment_id
            ),
            fused AS (
                SELECT COALESCE(n.segment_id, k.segment_id) AS segment_id,
                    COALESCE(CAST(1 AS float) / (60 + n.rank), 0)
                    + COALESCE(CAST(1 AS float) / (60 + k.rank), 0) AS score
                FROM nearest AS n FULL OUTER JOIN keywords AS k ON n.segment_id = k.segment_id
            )
            SELECT TOP (@limit) s.segment_id, s.source, s.source_id, s.source_version,
                s.data_class, s.restrictions, s.title, s.text
            FROM fused AS f JOIN permitted AS s ON s.segment_id = f.segment_id
            ORDER BY f.score DESC, s.segment_id;
            """,
                role.model,
                int(scope.clearance),
                json.dumps(sorted(scope.organisational_units)),
                json.dumps(sorted(scope.held_restrictions | scope.organisational_units)),
                json.dumps(vector, allow_nan=False),
                json.dumps(patterns),
                limit,
            ).fetchall()
    finally:
        connection.close()
    retrieved_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return [
        {
            "source": row[1],
            "sourceId": row[2],
            "sourceVersion": row[3],
            "retrievedAt": retrieved_at,
            "dataClass": DataClass(row[4]).name,
            "restrictions": json.loads(row[5]),
            "fields": {"segmentId": row[0], "title": row[6], "text": row[7]},
        }
        for row in rows
    ]


def make_search_guidance(
    connection_factory: Callable[[], Any], embeddings: EmbeddingModel, role: ModelRole
) -> Tool:
    """Create the bounded guidance retrieval tool under sections 4.6 and 11.4."""

    def invoke(
        arguments: dict[str, object], scope: AccessScope, connector: ReadConnector
    ) -> ToolResult:
        records = search(
            connection_factory,
            embeddings,
            scope,
            cast(str, arguments["text"]),
            cast(int, arguments.get("limit", 3)),
            role=role,
        )
        if not records:
            raise ContentFreeError("not-found")
        return ToolResult(
            records=records,
            sources=[
                {key: value for key, value in record.items() if key != "fields"}
                for record in records
            ],
        )

    return Tool(
        name="search_guidance",
        description="Search accessible sample guidance for relevant segments.",
        category="retrieval",
        argument_schema={
            "type": "object",
            "properties": {
                "text": {"type": "string", "minLength": 1, "maxLength": 200},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        result_schema=_RESULT_SCHEMA,
        timeout_seconds=120,
        max_result_bytes=1048576,
        implementation=invoke,
        argument_model_role=role.name,
    )

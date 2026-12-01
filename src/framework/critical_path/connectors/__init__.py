"""Read connectors and action adapter contracts under section 15.4."""

from critical_path.connectors.client import ConnectorClient
from critical_path.connectors.interfaces import ActionAdapter, ReadConnector
from critical_path.connectors.types import (
    ActionOutcome,
    ActionParameters,
    ActionState,
    ChangeBatch,
    ChangedField,
    CommittedChange,
    FeedPosition,
    MatchRule,
    ObjectVersion,
    Query,
    SourceChange,
    SourceRecord,
)

__all__ = [
    "ActionAdapter",
    "ActionOutcome",
    "ActionParameters",
    "ActionState",
    "ChangeBatch",
    "ChangedField",
    "CommittedChange",
    "ConnectorClient",
    "FeedPosition",
    "MatchRule",
    "ObjectVersion",
    "Query",
    "ReadConnector",
    "SourceChange",
    "SourceRecord",
]

"""Connector contracts and provenance from sections 4.8, 5.4 and 11.6."""

import re
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_serializer,
    model_validator,
)

from critical_path.security.labels import Label


class _ConnectorModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Query(_ConnectorModel):
    """Typed record identifiers for a read under section 11.6."""

    object_ids: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_ids(self) -> "Query":
        """Refuse empty record identifiers under section 11.6."""
        if any(not item for item in self.object_ids):
            raise ValueError("Object identifiers must not be empty")
        return self


class SourceRecord(_ConnectorModel):
    """A source result with provenance and its access label under sections 4.8 and 4.13."""

    source_system: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    source_version: str = Field(min_length=1)
    retrieved_at: AwareDatetime
    fields: dict[str, JsonValue]
    label: Label
    organisational_unit: str = Field(min_length=1)


class ReferenceCheck(_ConnectorModel):
    """Validate one reference and sender without returning record content, section 11.6."""

    object_id: str = Field(alias="objectId", min_length=1)
    exists: bool
    version: str | None = Field(default=None, min_length=1)
    organisational_unit: str | None = Field(default=None, alias="organisationalUnit", min_length=1)
    sender_permitted: bool = Field(alias="senderPermitted")

    @model_validator(mode="after")
    def validate_result(self) -> "ReferenceCheck":
        """Require provenance only for an existing record under section 11.6."""
        if self.exists:
            if self.version is None or self.organisational_unit is None:
                raise ValueError("Existing references require a version and organisational unit")
        elif (
            self.version is not None
            or self.organisational_unit is not None
            or self.sender_permitted
        ):
            raise ValueError("Unknown references cannot have record details")
        return self


class FeedPosition(_ConnectorModel):
    """An opaque position in a connector's change feed under section 11.6."""

    value: str = Field(min_length=1)


class SourceChange(_ConnectorModel):
    """A source object's versioned change under section 11.6."""

    source_system: str = Field(min_length=1)
    organisational_unit: str = Field(min_length=1)
    object_id: str = Field(min_length=1)
    version_before: str = Field(min_length=1)
    version_after: str = Field(min_length=1)
    committed_at: AwareDatetime
    label: Label
    reference_field: str | None = Field(default=None, min_length=1)


class ChangeBatch(_ConnectorModel):
    """Changes with their source versions and the next position under section 11.6."""

    changes: tuple[SourceChange, ...]
    position: FeedPosition


class MatchRule(_ConnectorModel):
    """Locate candidates by reference or object and time, never by values, under section 5.4."""

    handoff_id: str | None = Field(default=None, min_length=1)
    objects: tuple[str, ...] | None = Field(default=None, min_length=1)
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    user: str | None = Field(default=None, min_length=1)

    @classmethod
    def by_reference(cls, handoff_id: str) -> "MatchRule":
        """Match a hand-off reference under section 5.4."""
        return cls(handoff_id=handoff_id)

    @classmethod
    def by_window(
        cls, objects: tuple[str, ...], start: datetime, end: datetime, user: str | None = None
    ) -> "MatchRule":
        """Match objects and a time window with optional author under section 5.4."""
        return cls(objects=objects, start=start, end=end, user=user)

    @model_validator(mode="after")
    def validate_match(self) -> "MatchRule":
        """Require one documented matching method and an ordered time window."""
        if self.handoff_id is not None:
            if any(value is not None for value in (self.objects, self.start, self.end, self.user)):
                raise ValueError("Reference matching cannot include other criteria")
        elif self.objects is None or self.start is None or self.end is None:
            raise ValueError("Object matching requires a time window")
        elif any(not item for item in self.objects) or self.start > self.end:
            raise ValueError("Invalid time window")
        return self


class ChangedField(_ConnectorModel):
    """One changed object field and its value under section 5.4."""

    object: str = Field(min_length=1)
    field: str = Field(min_length=1)
    value: JsonValue


class ObjectVersion(_ConnectorModel):
    """The version of one object in a commit under section 5.4."""

    object: str = Field(min_length=1)
    version: str = Field(min_length=1)


class CommittedChange(_ConnectorModel):
    """System-recorded commit evidence for reconciliation under section 5.4."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    commit_ref: str = Field(min_length=1, alias="commitRef")
    committed_at: AwareDatetime = Field(alias="committedAt")
    author: str = Field(min_length=1)
    changed_fields: tuple[ChangedField, ...] = Field(alias="changedFields")
    versions_before: tuple[ObjectVersion, ...] = Field(alias="versionsBefore")
    versions_after: tuple[ObjectVersion, ...] = Field(alias="versionsAfter")
    reference_field: str | None = Field(default=None, min_length=1, alias="referenceField")

    @field_serializer("committed_at", when_used="json")
    def serialise_committed_at(self, value: datetime) -> str:
        """Write the contract's UTC timestamp under section 5.4."""
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")

    def to_contract(self) -> dict[str, object]:
        """Return the committed-change schema representation under section 5.4."""
        contract = self.model_dump(mode="json", by_alias=True)
        if self.reference_field is None:
            del contract["referenceField"]
        return contract

    @classmethod
    def from_contract(cls, payload: object) -> "CommittedChange":
        """Parse the committed-change schema representation under section 5.4."""
        required = {
            "commitRef",
            "committedAt",
            "author",
            "changedFields",
            "versionsBefore",
            "versionsAfter",
        }
        if not isinstance(payload, dict) or not required <= payload.keys():
            raise ValueError("Invalid committed-change contract")
        if payload.keys() - (required | {"referenceField"}):
            raise ValueError("Invalid committed-change contract")
        timestamp = payload["committedAt"]
        if (
            not isinstance(timestamp, str)
            or re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z", timestamp) is None
        ):
            raise ValueError("Invalid committed-change contract")
        if "referenceField" in payload and payload["referenceField"] is None:
            raise ValueError("Invalid committed-change contract")
        return cls.model_validate(payload)


class ActionState(StrEnum):
    """Counterparty outcomes for non-binding actions under section 5.5."""

    REQUESTED = "Requested"
    ACCEPTED = "Accepted"
    REFUSED = "Refused"
    OUTCOME_UNKNOWN = "OutcomeUnknown"
    CANCELLATION_PENDING = "CancellationPending"
    CANCELLED = "Cancelled"
    EXPIRED = "Expired"
    CONVERTED = "Converted"
    NOT_FOUND = "not-found"


class ActionParameters(_ConnectorModel):
    """Structured parameters of a non-binding action under section 11.7."""

    values: dict[str, JsonValue]


class ActionOutcome(_ConnectorModel):
    """The status reported for a non-binding action under section 5.5."""

    state: ActionState

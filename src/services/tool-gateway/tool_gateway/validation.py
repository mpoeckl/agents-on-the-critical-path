"""Candidate reference validation under sections 4.6 and 11.6."""

from collections.abc import Callable
from typing import Annotated

from critical_path.connectors import ConnectorClient, ReferenceCheck
from critical_path.core.errors import ContentFreeError
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.service import require_service
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

router = APIRouter(prefix="/validations")


class _ValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow: str = Field(min_length=1)
    object_ids: list[str] = Field(alias="objectIds", min_length=1, max_length=10)
    sender: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_inputs(self) -> "_ValidationRequest":
        """Require non-empty references and a non-blank sender under section 4.6."""
        if any(not item for item in self.object_ids) or not self.sender.strip():
            raise ValueError("Invalid validation request")
        return self


def _validate_reference(
    connector: ConnectorClient, object_ids: list[str], sender: str
) -> list[ReferenceCheck]:
    return connector.validate(object_ids, sender)


_VALIDATORS: dict[str, Callable[[ConnectorClient, list[str], str], list[ReferenceCheck]]] = {
    "get_reference_record": _validate_reference
}


@router.post("")
def validate_candidate(
    body: _ValidationRequest,
    request: Request,
    identity: Annotated[ServiceIdentity, Depends(require_service("validation.check"))],
) -> dict[str, object]:
    """Validate candidate references under the workflow definition without a run scope."""
    if not request.app.state.configuration_valid:
        raise ContentFreeError("not-ready")
    if identity.unit != "workflow-host":
        raise ContentFreeError("forbidden")
    definition = next(
        (
            item
            for item in request.app.state.workflows.values()
            if f"{item.workflow}@{item.version}" == body.workflow
        ),
        None,
    )
    if definition is None:
        raise ContentFreeError("not-found")
    implementation = _VALIDATORS.get(definition.validation)
    if implementation is None or definition.validation not in request.app.state.tools:
        raise ContentFreeError("not-ready")
    connector = request.app.state.connector_client
    if connector is None:
        raise ContentFreeError("not-ready")
    checks = implementation(connector, body.object_ids, body.sender)
    if (
        len(checks) != len(body.object_ids)
        or [check.object_id for check in checks] != body.object_ids
    ):
        raise ContentFreeError("source-unavailable")
    if any(not check.exists for check in checks):
        return {"valid": False, "outcome": "not-found"}
    if any(not check.sender_permitted for check in checks):
        return {"valid": False, "outcome": "sender-refused"}
    units = {check.organisational_unit for check in checks}
    if len(units) != 1:
        return {"valid": False, "outcome": "units-differ"}
    return {
        "valid": True,
        "objects": [
            {
                "objectId": check.object_id,
                "version": check.version,
                "organisationalUnit": check.organisational_unit,
            }
            for check in checks
        ],
    }

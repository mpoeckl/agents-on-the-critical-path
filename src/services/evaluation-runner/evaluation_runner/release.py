"""Release records and independent approvals, section 14.7."""

from datetime import date

from pydantic import Field

from evaluation_runner.model import ConfigurationVersions, Model


class Approval(Model):
    """Record a role and an opaque person reference, section 14.7."""

    role: str = Field(min_length=1)
    person: str = Field(min_length=1)


class ExceptionRecord(Model):
    """Record the scope and controls of a release exception, section 14.7."""

    measure: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    compensating_controls: list[str] = Field(min_length=1)
    expiry: date
    re_test: str = Field(min_length=1)
    approvals: list[Approval]


class ReleaseRecord(Model):
    """Record versions, report, authors, approvals and exceptions, section 14.7."""

    configuration_versions: ConfigurationVersions
    evaluation_report: str = Field(min_length=1)
    authors: list[str] = Field(min_length=1)
    approvals: list[Approval]
    exceptions: list[ExceptionRecord]


def check_release_record(record: ReleaseRecord) -> None:
    """Refuse author approval and exceptions without independent approvals, section 14.7."""
    authors = set(record.authors)
    evaluation_approvals = [a for a in record.approvals if a.role == "evaluation-result"]
    if any(approval.person in authors for approval in evaluation_approvals):
        raise ValueError("refused:approver-is-author")
    if not evaluation_approvals:
        raise ValueError("refused:missing-evaluation-approval")
    for exception in record.exceptions:
        roles = {approval.role for approval in exception.approvals}
        if not {"use-case-owner", "design-authority"} <= roles or any(
            approval.person in authors for approval in exception.approvals
        ):
            raise ValueError("refused:exception-approval")

from pathlib import Path

import yaml


def test_azure_operations_continuation_workflow_contract() -> None:
    workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/azure-ops.yml").read_text(
        encoding="utf-8"
    )
    parsed = yaml.safe_load(workflow)
    assert "concurrency" not in parsed
    assert parsed["jobs"]["run"]["concurrency"] == {
        "group": "azure-operations",
        "cancel-in-progress": False,
    }
    for required in (
        "github.event.issue.pull_request == null",
        "github.event.issue.title == 'Azure operations'",
        "github.event.comment.user.login == github.repository_owner",
        "startsWith(github.event.comment.body, '/azure ')",
        "workflow_dispatch:",
        "command:",
        "continuation:",
        "origin:",
        "github.event_name == 'workflow_dispatch'",
        "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)",
        "github.actor == github.repository_owner",
        "github.actor == 'github-actions[bot]'",
        "actions: write",
        "scripts/azure-ops-dispatch.sh",
    ):
        assert required in workflow, f"Missing workflow contract: {required}"

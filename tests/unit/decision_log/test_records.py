from dataclasses import replace

from critical_path.core.ids import new_id
from critical_path.decision_log.records import AuditRecord, chain_id_for, record_hash


def make_record() -> AuditRecord:
    return AuditRecord(
        chain_id="dec-00000000000000000000000000",
        record_id=new_id("ar"),
        recorded_at="2026-11-30T09:41:07.412Z",
        event_type="decision.approved",
        zone="local",
        correlation_id="cor-00000000000000000000000000",
        decision_id="dec-00000000000000000000000000",
        actor={"type": "workload", "ref": "decision-service"},
        versions={"workflow": "hello-workflow@1"},
        evidence=("sha256:" + "0" * 64,),
        outcome="approved",
        previous_hash=None,
    )


def test_chain_id_precedence() -> None:
    assert chain_id_for("act-1", "dec-1", "case-1", "workflow-host") == "act-1"
    assert chain_id_for(None, "dec-1", "case-1", "workflow-host") == "dec-1"
    assert chain_id_for(None, None, "case-1", "workflow-host") == "case-1"
    assert chain_id_for(None, None, None, "workflow-host") == "unit:workflow-host"


def test_record_hash_ignores_sequence_and_is_deterministic() -> None:
    record = make_record()

    assert record_hash(record) == record_hash(record)
    assert record_hash(replace(record, record_sequence=42)) == record_hash(record)


def test_record_hash_changes_for_each_hashed_field() -> None:
    record = make_record()
    changes = (
        {"chain_id": "unit:workflow-host"},
        {"event_type": "decision.closed"},
        {"zone": "cloud"},
        {"subject_ref": "per-11111111111111111111111111"},
        {"correlation_id": "cor-11111111111111111111111111"},
        {"decision_id": "dec-11111111111111111111111111"},
        {"actor": {"type": "workload", "ref": "workflow-host"}},
        {"versions": {"workflow": "hello-workflow@2"}},
        {"evidence": ("sha256:" + "1" * 64,)},
        {"outcome": "refused"},
        {"previous_hash": "sha256:" + "2" * 64},
        {"record_id": "ar-11111111111111111111111111"},
        {"recorded_at": "2026-11-30T09:41:08.412Z"},
        {"occurred_at": "2026-11-30T09:41:08.412Z"},
        {"late_entry": True},
        {"case_id": "case-11111111111111111111111111"},
        {"run_id": "run-11111111111111111111111111"},
        {"version": 2},
        {"action_id": "act-11111111111111111111111111"},
        {"message_id": "msg-11111111111111111111111111"},
        {"from_state": "Pending"},
        {"to_state": "Approved"},
        {"report_sequence": 1},
    )

    for change in changes:
        assert record_hash(replace(record, **change)) != record_hash(record)

"""Scheduled ledger verification for section 6.3."""

from __future__ import annotations

import json
import os
from contextlib import closing, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

import mssql_python

from critical_path.core.clock import Clock, SystemClock, utc_timestamp
from critical_path.decision_log.digests import FileDigestStore, generate_digest
from critical_path.decision_log.verification import VerificationResult, store_result, verify


def _verify_and_store(
    cursor: Any, store: FileDigestStore, clock: Clock
) -> tuple[VerificationResult, int]:
    failures: list[str] = []
    try:
        digest = generate_digest(cursor)
    except Exception:
        failures.append("ledger-digest-generation-failed")
    else:
        try:
            store.put(digest)
        except FileExistsError:
            try:
                # SQL Server gives an unchanged block a new digest_time on each generation.
                matching = [
                    {
                        key: value
                        for key, value in item.items()
                        if key not in ("location", "digest_time")
                    }
                    for item in store.all()
                    if str(item.get("block_id")) == str(digest.get("block_id"))
                ]
                comparable = {key: value for key, value in digest.items() if key != "digest_time"}
                if matching != [comparable]:
                    failures.append("ledger-digest-conflict")
            except Exception:
                failures.append("ledger-digest-conflict")
        except Exception:
            failures.append("ledger-digest-storage-failed")

    try:
        digest_count = len(store.all())
        result = verify(cursor, store, clock)
    except Exception:
        digest_count = 0
        result = VerificationResult(
            passed=False,
            record_count=0,
            chain_count=0,
            failure_codes=("ledger-verification-failed",),
            failed_chains=(),
            verified_at=utc_timestamp(clock.now()),
        )
    if failures:
        result = replace(
            result,
            passed=False,
            failure_codes=tuple(dict.fromkeys((*result.failure_codes, *failures))),
        )
    store_result(cursor, result)
    return result, digest_count


def run(cursor: Any, store: FileDigestStore, clock: Clock) -> tuple[VerificationResult, int]:
    """Serialise digest generation and verification across jobs for section 6.3."""
    row = cursor.execute(
        "DECLARE @result int; "
        "EXEC @result = sys.sp_getapplock @Resource = N'ledger-verification', "
        "@LockMode = N'Exclusive', @LockOwner = N'Session', @LockTimeout = 600000; "
        "SELECT @result"
    ).fetchone()
    if row is None or row[0] not in (0, 1):
        raise RuntimeError("Ledger verification lock unavailable")
    try:
        return _verify_and_store(cursor, store, clock)
    finally:
        cursor.execute(
            "EXEC sys.sp_releaseapplock @Resource = N'ledger-verification', @LockOwner = N'Session'"
        )


def main() -> int:
    """Run section 6.3 verification with content-free output."""
    try:
        connection = mssql_python.connect(os.environ["DATABASE_CONNECTION_STRING"], autocommit=True)
    except Exception:
        print('{"verification":"ledger","error":"database-unavailable"}')
        return 1
    try:
        try:
            with closing(connection.cursor()) as cursor:
                result, count = run(
                    cursor,
                    FileDigestStore(Path(os.environ["DIGEST_STORE_DIRECTORY"])),
                    SystemClock(),
                )
        except Exception:
            print('{"verification":"ledger","error":"verification-unavailable"}')
            return 1
        print(
            json.dumps(
                {
                    "verification": "ledger",
                    "passed": result.passed,
                    "records": result.record_count,
                    "chains": result.chain_count,
                    "digests": count,
                    "failureCodes": result.failure_codes,
                },
                separators=(",", ":"),
            )
        )
        return 0 if result.passed else 1
    finally:
        with suppress(Exception):
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())

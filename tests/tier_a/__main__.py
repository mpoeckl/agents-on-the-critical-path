"""Run Tier A infrastructure checks."""

import json
import os
import sys

from tier_a.checks import run_checks


def main() -> int:
    """Print content-free check results for sections 12.5 and 15.7."""
    run = os.environ.get("SITE_TEST_RUN", "")
    results, failed = run_checks(os.environ)
    for result in results:
        print(json.dumps({"run": run, **result}, separators=(",", ":"), sort_keys=True))
    print(
        json.dumps(
            {
                "run": run,
                "summary": "tier-a-tests",
                "passed": len(results) - failed,
                "failed": failed,
            },
            separators=(",", ":"),
            sort_keys=True,
        )
    )
    return int(failed > 0)


if __name__ == "__main__":
    sys.exit(main())

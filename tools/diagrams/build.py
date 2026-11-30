"""Regenerate every diagram in docs/images; with --check, report drift without writing."""
import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

MODULES = [
    "architecture_overview", "building_blocks", "bounded_agent_anatomy", "decision_log_flows", "zone_exchange",
    "azure_service_mapping", "cloud_zone_network", "local_zone_deployment", "planes", "test_environment",
]

if __name__ == "__main__":
    if "--check" in sys.argv:
        os.environ["DIAGRAM_CHECK"] = "1"
    for name in MODULES:
        importlib.import_module(name)
    import dlib
    if os.environ.get("DIAGRAM_CHECK"):
        if dlib.DRIFT:
            sys.exit("Out of date: " + ", ".join(dlib.DRIFT))
        print("All diagrams match their sources.")
    else:
        print(f"Generated {len(MODULES)} diagrams.")

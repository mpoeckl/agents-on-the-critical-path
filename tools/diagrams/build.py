"""Regenerate every diagram in docs/images."""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

MODULES = [
    "architecture_overview", "building_blocks", "bounded_agent_anatomy", "decision_log_flows", "zone_exchange",
    "azure_service_mapping", "cloud_zone_network", "local_zone_deployment", "planes", "test_environment",
]

if __name__ == "__main__":
    for name in MODULES:
        importlib.import_module(name)
        print(f"generated {name}")

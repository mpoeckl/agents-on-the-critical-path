import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

MANIFEST = Path(os.environ.get("MODEL_MANIFEST_FILE", "/config/models.json"))
MODELS = Path(os.environ.get("MODEL_WEIGHTS_DIRECTORY", "/models"))


def _entry_digest(entry: dict[str, Any]) -> str:
    """Hash a canonical manifest entry to detect model revision changes (section 8.4)."""
    encoded = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _manifest_digest(manifest: dict[str, Any]) -> str:
    """Hash the full model set so pods wait for the fetch job to finish (section 8.4)."""
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _file_digest(path: Path) -> str:
    """Hash a pinned model weight before the vLLM process starts (section 8.4)."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    """Refuse to start vLLM unless the fetched model matches its manifest (section 8.4)."""
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        if (MODELS / ".fetch-complete").read_text(encoding="utf-8").strip() != _manifest_digest(
            manifest
        ):
            return 1
        role = sys.argv[1]
        entry = next(model for model in manifest["models"] if model["role"] == role)
        directory = MODELS / entry["directory"]
        if (directory / ".manifest").read_text(encoding="utf-8").strip() != _entry_digest(entry):
            return 1
        for file in entry["files"]:
            expected = file.get("sha256")
            if expected and _file_digest(directory / file["path"]) != expected:
                return 1
        return 0
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main())

import hashlib
import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

MANIFEST = Path(os.environ.get("MODEL_MANIFEST_FILE", "/config/models.json"))
MODELS = Path(os.environ.get("MODEL_WEIGHTS_DIRECTORY", "/models"))
BASE_URL = os.environ.get("MODEL_FETCH_BASE_URL", "https://huggingface.co")


def _entry_digest(entry: dict[str, Any]) -> str:
    """Hash a canonical manifest entry before writing its marker (sections 8.4 and 12.5)."""
    encoded = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _manifest_digest(manifest: dict[str, Any]) -> str:
    """Hash the complete manifest before marking the fetch job complete (section 8.4)."""
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _file_digest(path: Path) -> str:
    """Hash a downloaded model file before accepting it (section 8.4)."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fetch(entry: dict[str, Any], file: dict[str, str]) -> str:
    """Fetch one revision-pinned file and reject any mismatched weight hash (section 8.4)."""
    directory = MODELS / entry["directory"]
    destination = directory / file["path"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    expected = file.get("sha256")
    if expected and destination.is_file() and _file_digest(destination) == expected:
        return "ok"

    url = "/".join(
        (
            BASE_URL.rstrip("/"),
            urllib.parse.quote(entry["repository"], safe="/"),
            "resolve",
            urllib.parse.quote(entry["revision"], safe=""),
            urllib.parse.quote(file["path"], safe="/"),
        )
    )
    parsed_url = urllib.parse.urlsplit(url)
    if parsed_url.scheme != "https" and not (
        parsed_url.scheme == "http" and parsed_url.hostname in {"127.0.0.1", "localhost", "::1"}
    ):
        return "failed"
    temporary_path: Path | None = None
    try:
        with (
            urllib.request.urlopen(url, timeout=300) as response,  # noqa: S310
            tempfile.NamedTemporaryFile(dir=directory, delete=False) as temporary,
        ):
            temporary_path = Path(temporary.name)
            while chunk := response.read(1024 * 1024):
                temporary.write(chunk)
        if expected and _file_digest(temporary_path) != expected:
            destination.unlink(missing_ok=True)
            return "failed"
        temporary_path.replace(destination)
        return "downloaded"
    except Exception:
        destination.unlink(missing_ok=True)
        return "failed"
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main() -> int:
    """Fetch the cloud test profile's pinned files before vLLM starts (section 12.5)."""
    try:
        MODELS.mkdir(parents=True, exist_ok=True)
        (MODELS / ".fetch-complete").unlink(missing_ok=True)
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        for entry in manifest["models"]:
            directory = MODELS / entry["directory"]
            directory.mkdir(parents=True, exist_ok=True)
            entry_marker = directory / ".manifest"
            entry_marker.unlink(missing_ok=True)
            for file in entry["files"]:
                status = _fetch(entry, file)
                print(f"model-fetch: {entry['directory']} {file['path']} {status}")
                if status == "failed":
                    return 1
            entry_marker.write_text(_entry_digest(entry) + "\n", encoding="utf-8")
        (MODELS / ".fetch-complete").write_text(_manifest_digest(manifest) + "\n", encoding="utf-8")
        return 0
    except Exception:
        print("model-fetch: manifest failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())

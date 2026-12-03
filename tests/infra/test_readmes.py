from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
IGNORED_DIRECTORIES = {".git", ".venv", ".pytest_cache", "node_modules", "__pycache__"}
REVIEWED_FOOTER = re.compile(r"\n---\n\nReviewed and curated with the help of AI\.\n?\Z")


def repository_readmes() -> list[Path]:
    return sorted(
        path
        for path in ROOT.rglob("README.md")
        if not (set(path.relative_to(ROOT).parts) & IGNORED_DIRECTORIES)
        and "docs" not in path.relative_to(ROOT).parts
    )


def test_readmes_follow_repository_conventions() -> None:
    for path in repository_readmes():
        text = path.read_text(encoding="utf-8")
        assert re.search(r"\bM\d+-\d+\b", text) is None, path
        assert "—" not in text, path
        assert "–" not in text, path
        assert REVIEWED_FOOTER.search(text), path

        for raw_target in re.findall(r"\]\(([^)]+)\)", text):
            target = raw_target.strip().split(maxsplit=1)[0].strip("<>")
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
                continue
            destination = (path.parent / unquote(parsed.path)).resolve()
            try:
                destination.relative_to(ROOT)
            except ValueError:
                raise AssertionError(f"{path} links outside the repository: {target}") from None
            assert destination.exists(), f"{path} links to missing repository path: {target}"

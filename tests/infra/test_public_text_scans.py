from __future__ import annotations

import ast
import io
import re
import tokenize
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IGNORED_DIRECTORIES = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".tools",
    ".github",
    "fixtures",
}

LEGACY_AZURE_PREFIX = re.compile(r"(?<![\w/])/azure(?=\s|$)", re.IGNORECASE)
SUPERVISOR = re.compile(r"\bsupervisor\b", re.IGNORECASE)
COPILOT = re.compile(r"\bcopilot\b", re.IGNORECASE)
ISSUE_REFERENCE = re.compile(r"\bM\d+-\d+\b|(?<![\w/])#\d+(?![\w-])", re.IGNORECASE)
GUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
GUID_LITERAL = re.compile(rf"\b{GUID}\b")
GENERATED_RESOURCE_OR_RUN_NAME = re.compile(
    r"\b(?:resource(?:\s+group)?(?:\s+name)?|deployment(?:\s+name)?|run(?:\s+(?:name|id))?)"
    r"\s*(?:(?:is|named|called)\s+|[:=]\s*|\(\s*)[`\"']?"
    r"(?P<name>[a-z][a-z0-9-]{1,45}-(?:[0-9a-f]{6,12}(?:-[0-9]{3,5})?|[0-9]{6,14}|[a-z0-9]{8,12}))"
    r"\b(?![a-z0-9-])",
    re.IGNORECASE,
)
GENERATED_RUN_ID = re.compile(
    r"\brun(?:\s+(?:id|identifier))?\s*(?:(?:is|named|called)\s+|[:=]\s*|\(\s*|\s+)"
    r"[`\"']?(?P<name>r[0-9a-f]{6})\b(?![0-9a-f])",
    re.IGNORECASE,
)
INLINE_CODE = re.compile(r"(?<!`)`+[^`]*`+(?!`)", re.DOTALL)
MARKDOWN_LINK = re.compile(
    r"(?P<image>!)?\[(?P<label>[^\]]*)\]\((?P<destination>[^)]*)\)", re.DOTALL
)
MARKDOWN_AUTOLINK = re.compile(r"<(?:https?://|#)[^>]*>", re.IGNORECASE)
MARKDOWN_REFERENCE = re.compile(r"(?P<image>!)?\[(?P<label>[^\]]*)\]\[[^\]]*\]", re.DOTALL)
MARKDOWN_LINK_DEFINITION = re.compile(r"(?m)^\s*\[[^\]]+\]:\s*\S+.*$")
MARKDOWN_FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
SHELL_OUTPUT = re.compile(r"^\s*(?:printf|echo|cp_fail)\b(?!\s+-v)(.*)$")
SHELL_STRING = re.compile(r"'([^']*)'|\"((?:\\.|[^\"\\])*)\"")
SHELL_COMMENT = re.compile(r"^\s*#\s+(.+)$")
SHELL_FORMAT_COMMENT = re.compile(r"""\bprintf\s+(?:'[^']*'|"(?:(?:\\.)|[^"\\])*")""")
SCRIPT_IDENTIFIER = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
PYTHON_USER_CALLS = {
    "print",
    "error",
    "warning",
    "info",
    "critical",
    "add_argument",
    "ArgumentParser",
}
SCRIPT_TEXT_ALLOWLIST = {
    "scripts/dev-setup.sh": (
        "removed together with copilot-setup-steps.yml in the release preparation"
    )
}
PUBLIC_AUTOMATION_WORDING = re.compile(
    r"\bGitHub Actions\b|\brepository variables?\b|\boperation workflow\b"
    r"|\boperations issue\b|\bon the runner\b",
    re.IGNORECASE,
)
ALLOWED_MARKDOWN_GUIDS = {
    (
        "docs/10-api-reference.md",
        "6f1d1c1e-7a4b-4f0e-9c55-2c1f0d9f8a10",
    ): "sample Idempotency-Key, not a subscription identifier",
}


def public_markdown_files() -> list[Path]:
    """Return repository Markdown while excluding private metadata and fixtures."""
    return sorted(
        path
        for path in ROOT.rglob("*.md")
        if not (set(path.relative_to(ROOT).parts) & IGNORED_DIRECTORIES)
    )


def _blank_preserving_lines(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", match.group())


def _visible_link_label(match: re.Match[str]) -> str:
    return "" if match.group("image") else match.group("label")


def markdown_prose_lines(text: str) -> list[tuple[int, str]]:
    """Return Markdown prose lines, excluding complete fenced blocks and linked/code spans."""
    prose_lines: list[str] = []
    fence_character: str | None = None
    fence_length = 0
    for line in text.splitlines():
        fence = MARKDOWN_FENCE_OPEN.match(line)
        if fence_character is None and fence is not None:
            marker = fence.group(1)
            fence_character, fence_length = marker[0], len(marker)
            prose_lines.append("")
        elif fence_character is not None:
            if re.match(rf"^\s{{0,3}}{re.escape(fence_character)}{{{fence_length},}}\s*$", line):
                fence_character = None
                fence_length = 0
            prose_lines.append("")
        else:
            prose_lines.append(line)

    prose = "\n".join(prose_lines)
    prose = MARKDOWN_LINK.sub(_visible_link_label, prose)
    prose = MARKDOWN_REFERENCE.sub(_visible_link_label, prose)
    for pattern in (MARKDOWN_LINK_DEFINITION, MARKDOWN_AUTOLINK, INLINE_CODE):
        prose = pattern.sub(_blank_preserving_lines, prose)
    return [
        (line_number, re.sub(r"^\s{0,3}#{1,6}\s+", "", line))
        for line_number, line in enumerate(prose.splitlines(), start=1)
    ]


def _script_comment_text(line: str) -> str | None:
    comment = SHELL_COMMENT.match(line)
    if comment is None or comment.group(1).startswith(("!", "shellcheck")):
        return None
    text = SHELL_FORMAT_COMMENT.sub(" ", comment.group(1)).strip()
    return text or None


def _python_user_text(path: Path, source: str) -> Iterator[tuple[int, str]]:
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            comment = token.string[1:].strip()
            if comment:
                yield token.start[0], comment

    tree = ast.parse(source, filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = (
            node.func.attr
            if isinstance(node.func, ast.Attribute)
            else node.func.id
            if isinstance(node.func, ast.Name)
            else ""
        )
        if name not in PYTHON_USER_CALLS:
            continue
        values = list(node.args)
        values.extend(
            keyword.value
            for keyword in node.keywords
            if keyword.arg in {"help", "description", "epilog"}
        )
        for value in values:
            for item in ast.walk(value):
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    yield item.lineno if hasattr(item, "lineno") else node.lineno, item.value


def _shell_user_text(source: str) -> Iterator[tuple[int, str]]:
    for line_number, line in enumerate(source.splitlines(), start=1):
        comment = _script_comment_text(line)
        if comment is not None:
            yield line_number, comment
        output = SHELL_OUTPUT.match(line)
        if output is not None:
            for match in SHELL_STRING.finditer(output.group(1)):
                yield line_number, match.group(1) or match.group(2) or ""


def user_facing_script_texts() -> Iterator[tuple[str, int, str]]:
    """Yield script comments and literal command output/help, not internal source identifiers."""
    script_paths = sorted(
        path
        for path in (ROOT / "scripts").rglob("*.sh")
        if not (set(path.parts) & IGNORED_DIRECTORIES)
    )
    script_paths.extend(
        sorted(
            path
            for path in (ROOT / "scripts").rglob("*.py")
            if not (set(path.parts) & IGNORED_DIRECTORIES)
        )
    )
    script_paths.append(ROOT / "deploy.sh")

    for path in script_paths:
        relative_path = str(path.relative_to(ROOT))
        if relative_path in SCRIPT_TEXT_ALLOWLIST:
            continue
        source = path.read_text(encoding="utf-8")
        if path.suffix == ".py":
            items = _python_user_text(path, source)
        else:
            items = _shell_user_text(source)
        for line_number, text in items:
            yield str(path.relative_to(ROOT)), line_number, SCRIPT_IDENTIFIER.sub(" ", text)


def generated_resource_or_run_suffixes(line: str) -> list[str]:
    """Return generated-looking names and run IDs only in explicit label contexts."""
    return [
        match.group("name")
        for pattern in (GENERATED_RESOURCE_OR_RUN_NAME, GENERATED_RUN_ID)
        for match in pattern.finditer(line)
    ]


def unapproved_markdown_guids(relative_path: str, text: str) -> list[str]:
    return [
        match.group()
        for match in GUID_LITERAL.finditer(text)
        if (relative_path, match.group().lower()) not in ALLOWED_MARKDOWN_GUIDS
    ]


def markdown_findings(pattern: re.Pattern[str], *, prose_only: bool = False) -> list[str]:
    findings: list[str] = []
    for path in public_markdown_files():
        text = path.read_text(encoding="utf-8")
        lines = (
            markdown_prose_lines(text)
            if prose_only
            else list(enumerate(text.splitlines(), start=1))
        )
        for line_number, checked_line in lines:
            findings.extend(
                f"{path.relative_to(ROOT)}:{line_number}: {match.group()}"
                for match in pattern.finditer(checked_line)
            )
    return findings


def script_findings(pattern: re.Pattern[str]) -> list[str]:
    return [
        f"{path}:{line_number}: {match.group()}"
        for path, line_number, text in user_facing_script_texts()
        for match in pattern.finditer(text)
    ]


def _optional_federation_context(relative_path: str, line: str, section: str) -> bool:
    if relative_path == "docs/16-getting-started.md":
        return section == "Optional GitHub federation"
    return relative_path == "scripts/README.md" and "./deploy.sh github-federation" in line


def public_automation_wording_findings() -> list[str]:
    findings: list[str] = []
    for path in public_markdown_files():
        relative_path = str(path.relative_to(ROOT))
        section = ""
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            heading = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
            if heading:
                section = heading.group(1).lstrip("0123456789. ").strip()
            if _optional_federation_context(relative_path, line, section):
                continue
            findings.extend(
                f"{relative_path}:{line_number}: {match.group()}"
                for match in PUBLIC_AUTOMATION_WORDING.finditer(line)
            )
    return findings


def test_public_markdown_has_no_legacy_azure_prefix() -> None:
    findings = markdown_findings(LEGACY_AZURE_PREFIX) + script_findings(LEGACY_AZURE_PREFIX)
    assert not findings, "\n".join(findings)


def test_public_markdown_has_no_supervisor_or_copilot_mentions() -> None:
    findings = (
        markdown_findings(SUPERVISOR)
        + markdown_findings(COPILOT)
        + script_findings(SUPERVISOR)
        + script_findings(COPILOT)
    )
    assert not findings, "\n".join(findings)


def test_public_markdown_avoids_internal_automation_wording() -> None:
    findings = public_automation_wording_findings()
    assert not findings, "\n".join(findings)


def test_automation_wording_is_only_allowlisted_for_federation() -> None:
    examples = [
        "GitHub Actions",
        "repository variable",
        "operation workflow",
        "operations issue",
        "on the runner",
    ]
    for example in examples:
        assert PUBLIC_AUTOMATION_WORDING.search(example)
    assert _optional_federation_context(
        "docs/16-getting-started.md",
        "Optional GitHub federation",
        "Optional GitHub federation",
    )
    assert _optional_federation_context(
        "scripts/README.md",
        "`./deploy.sh github-federation` prints repository variables",
        "Azure operations command table",
    )
    assert not _optional_federation_context(
        "docs/16-getting-started.md",
        "GitHub Actions",
        "Prepare the subscription",
    )


def test_development_setup_is_allowlisted_for_release_preparation() -> None:
    assert SCRIPT_TEXT_ALLOWLIST["scripts/dev-setup.sh"] == (
        "removed together with copilot-setup-steps.yml in the release preparation"
    )


def test_public_markdown_uses_no_em_or_en_dashes() -> None:
    findings = markdown_findings(re.compile(r"[—–]"))
    findings += script_findings(re.compile(r"[—–]"))
    assert not findings, "\n".join(findings)


def test_public_markdown_has_no_issue_references_in_prose() -> None:
    findings = markdown_findings(ISSUE_REFERENCE, prose_only=True)
    assert not findings, "\n".join(findings)


def test_public_markdown_has_no_unapproved_guid_literals() -> None:
    findings: list[str] = []
    for path in public_markdown_files():
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            findings.extend(
                f"{path.relative_to(ROOT)}:{line_number}: GUID {guid}"
                for guid in unapproved_markdown_guids(str(path.relative_to(ROOT)), line)
            )
    assert not findings, "\n".join(findings)


def test_public_markdown_has_no_generated_resource_or_run_suffixes() -> None:
    findings: list[str] = []
    for path in public_markdown_files():
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            findings.extend(
                f"{path.relative_to(ROOT)}:{line_number}: {name}"
                for name in generated_resource_or_run_suffixes(line)
            )
    assert not findings, "\n".join(findings)


def test_generated_suffix_scan_is_context_bound() -> None:
    assert generated_resource_or_run_suffixes(
        "The resource group name is `rg-example-a1b2c3`."
    ) == ["rg-example-a1b2c3"]
    assert generated_resource_or_run_suffixes(
        "The resource group name is `rg-example-7bcbe12-845`."
    ) == ["rg-example-7bcbe12-845"]
    assert generated_resource_or_run_suffixes("The run is described in version 20260630.") == []
    assert generated_resource_or_run_suffixes("The run ID is `r1a2b3c`.") == ["r1a2b3c"]
    assert generated_resource_or_run_suffixes("Run r1a2b3c completed.") == ["r1a2b3c"]
    assert generated_resource_or_run_suffixes("RFC 9110 uses anchor #r1a2b3c.") == []
    assert generated_resource_or_run_suffixes("Past-run label: release 7bcbe12-845.") == []
    assert (
        generated_resource_or_run_suffixes(
            "Create the resource group (`rg-critical-path-test` by default)."
        )
        == []
    )
    assert (
        generated_resource_or_run_suffixes(
            "Deployment and operations document `deployment-and-operations`."
        )
        == []
    )
    assert generated_resource_or_run_suffixes("AKS can run semi-connected for up to 30 days.") == []


def test_guid_scan_catches_literals_except_exact_documented_example() -> None:
    guid = "01234567-89ab-cdef-0123-456789abcdef"
    assert unapproved_markdown_guids("docs/example.md", f"subscriptionId: {guid}") == [guid]
    allowed_path, allowed_guid = next(iter(ALLOWED_MARKDOWN_GUIDS))
    assert unapproved_markdown_guids(allowed_path, allowed_guid) == []


def test_issue_scanner_checks_prose_but_ignores_fences_and_links() -> None:
    content = """Issue #123 and M7-63 are prose references.

```text
Example #456 and M8-90
```

See [issue #789](https://example.invalid/issues/789) and [section](#79-heading).
"""
    prose = "\n".join(line for _, line in markdown_prose_lines(content))
    assert [match.group() for match in ISSUE_REFERENCE.finditer(prose)] == [
        "#123",
        "M7-63",
        "#789",
    ]


def test_script_scanner_checks_comments_and_output_but_not_identifiers() -> None:
    comment = _script_comment_text("# Use /azure for the Copilot — command.")
    assert comment is not None
    assert LEGACY_AZURE_PREFIX.search(comment)
    assert COPILOT.search(comment)
    assert re.search(r"[—–]", comment)
    assert not SUPERVISOR.search(SCRIPT_IDENTIFIER.sub(" ", "SUPERVISOR_WEBHOOK_URL"))
    source = """\
echo 'Copilot /azure — single-quoted echo'
echo "Supervisor /azure – double-quoted echo"
printf 'Copilot /azure — single-quoted printf'
printf "Supervisor /azure – double-quoted printf"
cp_fail "Copilot /azure — command failure"
SUPERVISOR_WEBHOOK_URL=value
"""
    output = [text for _, text in _shell_user_text(source)]
    assert len(output) == 5
    for text in output:
        assert LEGACY_AZURE_PREFIX.search(text)
        assert SUPERVISOR.search(text) or COPILOT.search(text)
        assert re.search(r"[—–]", text)

    assert (
        _script_comment_text("# printf 'Copilot /azure — %s' writes a format string.")
        == "writes a format string."
    )


def test_python_script_scanner_checks_comments_output_and_help() -> None:
    source = """\
# Use /azure for Copilot — migration instructions.
print("Supervisor – output")
parser.add_argument("--mode", help="Copilot — help text")
"""
    texts = [text for _, text in _python_user_text(ROOT / "example.py", source)]
    assert any(LEGACY_AZURE_PREFIX.search(text) for text in texts)
    assert any(SUPERVISOR.search(text) for text in texts)
    assert any(COPILOT.search(text) for text in texts)
    assert sum(bool(re.search(r"[—–]", text)) for text in texts) == 3

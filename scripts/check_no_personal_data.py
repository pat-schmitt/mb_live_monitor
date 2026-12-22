#!/usr/bin/env python3
"""Fail if the repository contains personal data or machine-specific values.

The product repository is public. Server paths, e-mail addresses, health
check UUIDs or tokens belong into ``glacier.yml`` files, environment
variables or a private repository, never here. Run locally with

    python scripts/check_no_personal_data.py

and in CI (see .github/workflows/ci.yml). Add a new pattern whenever a new
kind of secret or machine-specific value shows up.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

PATTERNS: dict[str, re.Pattern[str]] = {
    "e-mail address": re.compile(
        r"[A-Za-z0-9._%+-]+@(?!example\.(?:com|org))[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    ),
    "absolute path on a private server": re.compile(
        r"/mnt/data/workspace|/home/[a-z]\d{7}\b|/mnt/cosmo"
    ),
    "university user id": re.compile(r"\b[a-z]\d{7}\b"),
    "healthchecks.io ping URL": re.compile(r"hc-ping\.com/"),
    "netrc credentials": re.compile(r"^\s*machine\s+\S+.*\n?\s*password\s+\S+", re.M),
    "generic token assignment": re.compile(
        r"(?i)\b(api[_-]?key|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-]{12,}['\"]"
    ),
}

# Paths (relative to the repo root) that are exempt. Keep this list short and
# give a reason; every entry is temporary.
ALLOWLIST: dict[str, str] = {
    "scripts/check_no_personal_data.py": "contains the patterns themselves",
    "mb_live_monitor/forcing/acinn_archive/build_dataset_from_acinn_server.py": (
        "legacy script with hard-coded server paths; cleaned up in the ACINN PR"
    ),
}

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "_build",  # local Sphinx output
}
TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".rst",
    ".txt",
    ".toml",
    ".yml",
    ".yaml",
    ".cfg",
    ".ini",
    ".json",
    ".sh",
    ".example",
    "",
}


def iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        yield path


def scan(root: Path = REPO) -> list[str]:
    findings: list[str] = []
    for path in iter_files(root):
        rel = path.relative_to(root).as_posix()
        if rel in ALLOWLIST:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for label, pattern in PATTERNS.items():
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                findings.append(f"{rel}:{line}: {label}: {match.group(0)!r}")
    return findings


def main() -> int:
    findings = scan()
    if findings:
        print("Personal or machine-specific data found:")
        for item in findings:
            print("  " + item)
        print(
            "\nMove such values into glacier.yml, environment variables or a "
            "private repository. See docs/architecture.md."
        )
        return 1
    print("No personal data found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

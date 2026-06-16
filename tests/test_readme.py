"""README smoke tests for stale user-facing docs."""

from pathlib import Path


README = Path("README.md").read_text(encoding="utf-8")


def test_readme_no_longer_references_removed_rules_engine():
    assert "config/rules.json" not in README
    assert "/setrule" not in README
    assert "/rules" not in README


def test_readme_mentions_current_operational_commands():
    for cmd in ("fx schedule", "fx validate-outcomes",
                "fx backup-db", "fx retention-cleanup"):
        assert cmd in README

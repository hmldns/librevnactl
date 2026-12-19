"""Tests for packaged Agent Skill installation, status, conflict handling, and uninstall."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from librevnactl import skills
from librevnactl.cli import build_parser
from librevnactl.errors import ControlError


def test_packaged_skill_frontmatter_and_repo_symlink():
    text = skills.packaged_skill_text()
    assert text.startswith("---\n")
    assert "\nname: librevnactl\n" in text
    assert "\ndescription:" in text
    assert "librevnactl --as agent" in text
    assert "SOLR" in text

    repo_link = Path(__file__).resolve().parent.parent / "skills" / "librevnactl" / "SKILL.md"
    assert repo_link.is_file()
    assert repo_link.read_text(encoding="utf-8") == text


def test_skill_install_autodetect_idempotent_and_uninstall(tmp_path: Path):
    # Simulate a user machine with Codex, Claude, Gemini/Antigravity, Pi, and Hermes present
    for d in (".claude", ".codex", ".gemini", ".pi", ".hermes"):
        (tmp_path / d).mkdir()

    res = skills.install_skill(home=tmp_path)
    assert res["canonical_status"] == "installed"
    canonical = tmp_path / ".agents" / "skills" / "librevnactl"
    assert (canonical / "SKILL.md").is_file()

    # Every detected agent harness gets a relative symlink pointing to canonical
    by_agent = {t["agent"]: t for t in res["targets"]}
    assert set(by_agent) == set(skills.TARGET_NAMES)
    for agent, info in by_agent.items():
        assert info["detected"] is True
        assert info["status"] == "linked"
        link = Path(info["path"])
        assert link.is_symlink()
        assert not Path(os.readlink(link)).is_absolute()
        assert link.resolve() == canonical.resolve()

    # Idempotent second install reports unchanged
    res2 = skills.install_skill(home=tmp_path)
    assert res2["canonical_status"] == "unchanged"
    assert all(t["status"] == "unchanged" for t in res2["targets"])

    # Status reports installed & up_to_date across all targets
    st = skills.skill_status(home=tmp_path)
    assert st["installed"] is True and st["up_to_date"] is True
    assert all(t["linked"] for t in st["targets"])

    # Uninstall cleans up all links and canonical directory
    un = skills.uninstall_skill(home=tmp_path)
    assert un["removed_canonical"] is True
    assert len(un["removed_links"]) == len(skills.TARGET_NAMES)
    assert not canonical.exists()
    assert all(not Path(t["path"]).exists() for t in res["targets"])


def test_skill_install_skips_absent_agents_and_guards_conflicts(tmp_path: Path):
    # Only Claude is present -> only Claude is linked (plus canonical ~/.agents/skills/librevnactl)
    (tmp_path / ".claude").mkdir()

    res = skills.install_skill(home=tmp_path)
    by_agent = {t["agent"]: t for t in res["targets"]}
    assert by_agent["claude"]["status"] == "linked"
    for absent in ("codex", "gemini", "antigravity", "pi", "hermes"):
        assert by_agent[absent]["status"] == "skipped"
        assert not (tmp_path / f".{absent}").exists()

    # Conflict protection: unrelated existing directory is never overwritten unless --force
    codex_link = tmp_path / ".codex" / "skills" / "librevnactl"
    codex_link.mkdir(parents=True)
    (codex_link / "custom.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(ControlError) as exc:
        skills.install_skill(home=tmp_path, targets=["codex"])
    assert exc.value.code == "conflict"
    assert (codex_link / "custom.txt").is_file()

    # --force replaces conflicting target cleanly
    forced = skills.install_skill(home=tmp_path, targets=["codex"], force=True)
    assert {t["agent"]: t["status"] for t in forced["targets"]}["codex"] == "replaced"
    assert codex_link.is_symlink()

    # Unknown target fails cleanly
    with pytest.raises(ControlError) as bad:
        skills.install_skill(home=tmp_path, targets=["unknown_agent"])
    assert bad.value.code == "invalid_argument"

    # CLI parser accepts all skill subcommands cleanly
    p = build_parser()
    assert p.parse_args(["skill", "status", "--json"]).skill_command == "status"
    ns = p.parse_args(["skill", "install", "--targets", "claude,codex", "--force", "--json"])
    assert ns.skill_command == "install" and ns.targets == "claude,codex" and ns.force is True
    assert p.parse_args(["skill", "uninstall"]).skill_command == "uninstall"
    assert p.parse_args(["skill", "show"]).skill_command == "show"

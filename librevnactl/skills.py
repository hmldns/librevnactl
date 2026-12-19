"""Installable Agent Skill management for Codex, Claude, Gemini/Antigravity, Pi, Hermes, and ~/.agents."""
from __future__ import annotations

from importlib.resources import files
import os
from pathlib import Path
import shutil
import tempfile

from .errors import ControlError

SKILL_NAME = "librevnactl"

# Conventional user-level skill locations across AI coding agents (mirrors Omarchy & Agent Skills spec).
# Tuple: (target_name, detect_root_rel, skills_dir_rel)
AGENT_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("claude", ".claude", ".claude/skills"),
    ("codex", ".codex", ".codex/skills"),
    ("gemini", ".gemini", ".gemini/skills"),
    ("antigravity", ".gemini", ".gemini/config/skills"),
    ("pi", ".pi", ".pi/agent/skills"),
    ("hermes", ".hermes", ".hermes/skills"),
)
TARGET_NAMES: tuple[str, ...] = tuple(name for name, _, _ in AGENT_TARGETS)


def packaged_skill_text() -> str:
    """Return the bundled SKILL.md content from package data."""
    return files("librevnactl").joinpath("data/skills/librevnactl/SKILL.md").read_text(encoding="utf-8")


def canonical_skill_dir(home: Path | None = None) -> Path:
    root = Path(home) if home is not None else Path.home()
    return root / ".agents" / "skills" / SKILL_NAME


def _target_paths(home: Path) -> list[tuple[str, Path, Path]]:
    return [(name, home / detect_rel, home / skills_rel / SKILL_NAME) for name, detect_rel, skills_rel in AGENT_TARGETS]


def _atomic_write_text(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=dest.parent, prefix=f".{dest.name}-", suffix=".tmp", delete=False
    ) as staged:
        staged.write(text)
        staged.flush()
        tmp_path = Path(staged.name)
    try:
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _points_to(link: Path, canonical: Path) -> bool:
    if not link.is_symlink():
        return False
    try:
        return link.resolve() == canonical.resolve()
    except OSError:
        return False


def _ensure_symlink(link: Path, canonical: Path, *, force: bool) -> str:
    """Create or verify a relative symlink from `link` to `canonical`."""
    link.parent.mkdir(parents=True, exist_ok=True)
    rel_target = os.path.relpath(canonical, start=link.parent)
    if link.is_symlink():
        if _points_to(link, canonical):
            if os.readlink(link) != rel_target:
                link.unlink()
                os.symlink(rel_target, link)
                return "updated"
            return "unchanged"
        if not force:
            raise ControlError(
                "conflict",
                f"refusing to overwrite unrelated symlink {link} -> {os.readlink(link)} (pass --force to replace)",
            )
        link.unlink()
        os.symlink(rel_target, link)
        return "replaced"
    if link.exists():
        if not force:
            raise ControlError(
                "conflict",
                f"refusing to overwrite existing path {link} (pass --force to replace)",
            )
        if link.is_dir():
            shutil.rmtree(link)
        else:
            link.unlink()
        os.symlink(rel_target, link)
        return "replaced"
    os.symlink(rel_target, link)
    return "linked"


def install_skill(
    *,
    home: Path | None = None,
    targets: list[str] | None = None,
    all_targets: bool = False,
    force: bool = False,
) -> dict:
    """Install the canonical ~/.agents/skills/librevnactl/SKILL.md and link detected agent harnesses."""
    root = Path(home) if home is not None else Path.home()
    canonical = canonical_skill_dir(root)
    text = packaged_skill_text()

    if targets is not None:
        unknown = [t for t in targets if t not in TARGET_NAMES]
        if unknown:
            raise ControlError(
                "invalid_argument",
                f"unknown skill target(s): {', '.join(unknown)}; valid: {', '.join(TARGET_NAMES)}",
            )

    if canonical.is_symlink():
        if not force:
            raise ControlError(
                "conflict",
                f"canonical skill path {canonical} is a symlink -> {os.readlink(canonical)} (pass --force to replace)",
            )
        canonical.unlink()
    elif canonical.exists() and not canonical.is_dir():
        if not force:
            raise ControlError("conflict", f"canonical skill path {canonical} is not a directory (pass --force to replace)")
        canonical.unlink()

    skill_md = canonical / "SKILL.md"
    existed_before = skill_md.is_file()
    canonical_state = "unchanged"
    if not existed_before or skill_md.read_text(encoding="utf-8") != text:
        _atomic_write_text(skill_md, text)
        canonical_state = "updated" if existed_before else "installed"

    selected = set(targets) if targets is not None else None
    results: list[dict] = []
    for name, detect_root, link_path in _target_paths(root):
        detected = detect_root.exists()
        should_link = all_targets or (selected is not None and name in selected) or (selected is None and detected)
        if not should_link:
            results.append({
                "agent": name,
                "path": str(link_path),
                "detected": detected,
                "status": "skipped",
            })
            continue
        state = _ensure_symlink(link_path, canonical, force=force)
        results.append({
            "agent": name,
            "path": str(link_path),
            "detected": detected,
            "status": state,
            "target": os.readlink(link_path),
        })

    return {
        "skill": SKILL_NAME,
        "canonical": str(canonical),
        "skill_md": str(skill_md),
        "canonical_status": canonical_state,
        "targets": results,
    }


def uninstall_skill(*, home: Path | None = None) -> dict:
    """Remove librevnactl skill symlinks pointing to canonical and remove canonical install dir."""
    root = Path(home) if home is not None else Path.home()
    canonical = canonical_skill_dir(root)
    removed_links: list[str] = []
    skipped_links: list[str] = []

    for _, _, link_path in _target_paths(root):
        if link_path.is_symlink():
            if _points_to(link_path, canonical) or os.readlink(link_path).endswith(f".agents/skills/{SKILL_NAME}"):
                link_path.unlink()
                removed_links.append(str(link_path))
            else:
                skipped_links.append(str(link_path))

    removed_canonical = False
    if canonical.is_symlink():
        canonical.unlink()
        removed_canonical = True
    elif canonical.is_dir():
        skill_md = canonical / "SKILL.md"
        if skill_md.is_file():
            skill_md.unlink()
        try:
            canonical.rmdir()
            removed_canonical = True
        except OSError:
            # Leave non-empty user-customized directory intact after removing SKILL.md.
            pass

    return {
        "skill": SKILL_NAME,
        "canonical": str(canonical),
        "removed_canonical": removed_canonical,
        "removed_links": removed_links,
        "skipped_links": skipped_links,
    }


def skill_status(*, home: Path | None = None) -> dict:
    """Inspect whether the librevnactl skill is installed and which agent harnesses see it."""
    root = Path(home) if home is not None else Path.home()
    canonical = canonical_skill_dir(root)
    skill_md = canonical / "SKILL.md"
    expected = packaged_skill_text()
    installed = skill_md.is_file()
    up_to_date = installed and (skill_md.read_text(encoding="utf-8") == expected)

    targets: list[dict] = []
    for name, detect_root, link_path in _target_paths(root):
        linked = _points_to(link_path, canonical)
        targets.append({
            "agent": name,
            "path": str(link_path),
            "detected": detect_root.exists(),
            "linked": linked,
        })
    return {
        "skill": SKILL_NAME,
        "canonical": str(canonical),
        "installed": installed,
        "up_to_date": up_to_date,
        "targets": targets,
    }

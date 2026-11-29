"""Safe skill loading: YAML parsing, prompt path containment, no code execution.

Loading a skill never imports a module named by the manifest and never runs a
script or hook. ``runner`` is a *symbol name* resolved against the build-time
registry (design sections 6 and 10).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from paper_assistant.core.errors import AppError, ErrorCode
from paper_assistant.core.logging import get_logger
from paper_assistant.skills.manifest import SkillManifest

logger = get_logger(__name__)

MAX_MANIFEST_BYTES = 64 * 1024
MAX_PROMPT_BYTES = 256 * 1024


class SkillLoadError(AppError):
    code = ErrorCode.SKILL_NOT_REGISTERED
    status_code = 400


@dataclass(frozen=True)
class SkillBundle:
    manifest: SkillManifest
    prompt: str
    directory: Path


def load_skill(directory: Path, *, manifest_name: str = "manifest.yaml") -> SkillBundle:
    root = directory.resolve()
    if not root.is_dir():
        raise SkillLoadError("skill directory does not exist", details={"path": str(directory)})

    manifest_path = (root / manifest_name).resolve()
    if not manifest_path.is_relative_to(root) or not manifest_path.is_file():
        raise SkillLoadError("manifest not found inside the skill directory")
    if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise SkillLoadError("manifest is too large")

    try:
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SkillLoadError(
            "manifest is not valid YAML", details={"reason": type(exc).__name__}
        ) from exc
    if not isinstance(raw, dict):
        raise SkillLoadError("manifest must be a YAML mapping")

    manifest = SkillManifest.model_validate(raw)

    prompt_path = (root / manifest.prompt_file).resolve()
    if not prompt_path.is_relative_to(root):
        raise SkillLoadError("prompt_file escapes the skill directory")
    if not prompt_path.is_file():
        raise SkillLoadError(
            "prompt file is missing",
            details={"prompt_file": manifest.prompt_file},
        )
    if prompt_path.stat().st_size > MAX_PROMPT_BYTES:
        raise SkillLoadError("prompt is too large")

    prompt = prompt_path.read_text(encoding="utf-8")
    logger.info(
        "skill_loaded",
        extra={"event_type": "skill.loaded", "skill_id": manifest.id},
    )
    return SkillBundle(manifest=manifest, prompt=prompt, directory=root)


def load_skills(root: Path) -> list[SkillBundle]:
    """Load every ``<root>/*/manifest.yaml``; broken skills fail the build."""
    bundles: list[SkillBundle] = []
    if not root.is_dir():
        return bundles
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        manifest_file = child / "manifest.yaml"
        if not manifest_file.is_file():
            continue
        bundles.append(load_skill(child))
    return bundles

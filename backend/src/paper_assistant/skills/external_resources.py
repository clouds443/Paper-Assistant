"""The registered network tool accepts only a server-issued versioned run grant."""

from __future__ import annotations

import json
from pathlib import Path

from paper_assistant.agent.input_protocol import snapshot_of
from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Run
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.jobs.execution_guard import CancelledError
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.evidence import ToolResult
from paper_assistant.schemas.resource_lookup import (
    SKILL,
    STEP,
    TASK,
    ResourceIdentity,
    ResourceResult,
)
from paper_assistant.skills.loader import load_skill
from paper_assistant.skills.registry import SkillRegistry
from paper_assistant.skills.runner import SkillContext


def register_resource_lookup(
    registry: SkillRegistry, skills_dir: Path, database: Database, store: ArtifactStore
) -> None:
    bundle = load_skill(skills_dir / "paper-external-resources")

    def execute(ctx: SkillContext, identity: ResourceIdentity) -> ToolResult[ResourceResult]:
        from paper_assistant.external_resources import PaperMetadata, SourceLink, lookup_resources

        ctx.ensure_not_cancelled()
        with database.session() as session:
            run = session.get(Run, ctx.run_id)
            if not (
                run
                and run.operation == "agent.run"
                and run.task_type == TASK
                and run.project_id == ctx.project_id
                and ctx.step_id == STEP
            ):
                raise ValidationFailedError("缺少专用资料查找任务授权")
            frozen = snapshot_of(run).get("_resource_request") or {}
        if any(frozen.get(k) != v for k, v in identity.model_dump().items()):
            raise ValidationFailedError("资料查找任务与授权论文版本不匹配")
        meta = dict(frozen["metadata"])
        meta["authors"] = tuple(meta["authors"])
        meta["local_authors"] = tuple(meta["local_authors"])

        def cancelled() -> bool:
            try:
                ctx.ensure_not_cancelled()
            except CancelledError:
                return True
            return False

        def save_result(result: ResourceResult) -> str:
            envelope = {
                "run_id": ctx.run_id,
                **identity.model_dump(),
                "result": result.model_dump(mode="json"),
            }
            artifact = store.put_bytes(
                ctx.project_id,
                ArtifactKind.EXTERNAL_RESOURCES_JSON,
                json.dumps(envelope, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                metadata=identity.model_dump(),
                run_id=ctx.run_id,
            )
            return artifact.artifact_id

        def record_call(call: dict) -> None:
            ctx.emit("step.progress", {"step_id": STEP, "skill_id": SKILL, "call": call})

        output = ResourceResult.model_validate(
            lookup_resources(
                PaperMetadata(**meta),
                [SourceLink(**item) for item in frozen["links"]],
                cancelled=cancelled,
                progress=record_call,
                started=record_call,
                checkpoint=lambda value: save_result(ResourceResult.model_validate(value)),
            )
        )
        ctx.ensure_not_cancelled()
        if output.status == "cancelled":
            raise CancelledError("资料查找已取消")
        return ToolResult[ResourceResult](
            status="partial" if output.status == "partial" else "ok",
            data=output,
            warnings=output.warnings,
            artifact_ids=[save_result(output)],
        )

    registry.register(
        bundle.manifest,
        input_model=ResourceIdentity,
        output_model=ResourceResult,
        runner=execute,
        prompt=bundle.prompt,
    )

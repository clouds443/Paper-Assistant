"""Freeze the version and explicit scope before publishing a reader task."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from paper_assistant.agent.planner import DeterministicPlanner
from paper_assistant.agent.policy import PlanStep
from paper_assistant.core.errors import NotFoundError, ValidationFailedError
from paper_assistant.schemas.reading_scope import (
    DeepReadingOptionsInput,
    FullDocument,
    PageRange,
    ReadingOptionsInput,
    TranslationOptionsInput,
    scoped_document,
)
from paper_assistant.schemas.runs import CreateRunRequest

if TYPE_CHECKING:
    from paper_assistant.application import ApplicationRuntime


def requested_scope(request: CreateRunRequest) -> ReadingOptionsInput | None:
    if request.task_type not in {"deep_read", "translate"}:
        return None
    if request.task_type == "translate" and request.options.get("input_token_budget") is not None:
        raise ValidationFailedError("翻译暂不支持 input_token_budget; 请移除此选项, 可设置 max_llm_calls")
    if ("scope" in request.options or "document_version_id" in request.options
            or (request.task_type == "translate" and "max_llm_calls" in request.options)):
        try:
            if request.task_type == "deep_read":
                values = dict(request.options)
                if (values.get("scope") == {"kind": "document"}
                        and values.get("input_token_budget") is None):
                    values.setdefault("reading_mode", "full_document")
                return DeepReadingOptionsInput.model_validate(values)
            schema = TranslationOptionsInput
            return schema.model_validate(request.options)
        except ValidationError as exc:
            raise ValidationFailedError("请检查文档版本和阅读范围") from exc
    if re.search(r"本页|当前页|这一页|this page|current page", request.message, re.I):
        raise ValidationFailedError("请填写具体页码 / 在阅读器点击本页操作")
    numbered = re.fullmatch(r"\s*(?:请)?(?:精读|翻译)\s*第\s*(一|[1-9]\d*)\s*页[。\uFF01!]?\s*", request.message)
    if numbered:
        page = 0 if numbered[1] == "一" else int(numbered[1]) - 1
        return ReadingOptionsInput(scope=PageRange(start_page_index=page, end_page_index=page))
    if request.task_type == "translate" and re.search(r"译成中文|翻译成中文|中文翻译", request.message):
        return ReadingOptionsInput(scope=FullDocument())
    if request.task_type == "deep_read" and re.search(r"全文精读|精读全文|通读全文|full.document", request.message, re.I):
        return DeepReadingOptionsInput(scope=FullDocument(), reading_mode="full_document")
    return None


def freeze_reading_request(request: CreateRunRequest, project_id: str, runtime: ApplicationRuntime) -> dict[str, Any] | None:
    version_only = request.task_type in {"deep_read", "translate"} and set(request.options) == {"document_version_id"}
    if version_only:
        version_id = request.options["document_version_id"]
        if not isinstance(version_id, str) or not 1 <= len(version_id) <= 64:
            raise ValidationFailedError("请检查所选文档版本")
        # Keep the ordinary message-based scope rules, including explicit page numbers.
        options = requested_scope(request.model_copy(update={"options": {}}))
    else:
        options = requested_scope(request)
        version_id = options.document_version_id if options else None
    if options is None and not version_only:
        return None
    if len(request.paper_ids) != 1 or request.dataset_ids:
        raise ValidationFailedError("请选择一篇论文执行此范围操作")
    paper_id = request.paper_ids[0]
    paper = runtime.documents.get_paper(paper_id)
    if paper.project_id != project_id:
        raise NotFoundError("paper not found in project")
    parsed = runtime.documents.get_parsed_document(paper_id, version_id)
    if not any(v.document_version_id == parsed.document_version_id and v.status not in {"failed", "deleted"}
               for v in paper.versions):
        raise ValidationFailedError("所选论文版本不可用")
    if options is None:
        return {"document_version_id": parsed.document_version_id}
    scoped_document(parsed, options.scope)
    return {**options.model_dump(mode="json"), "document_version_id": parsed.document_version_id}


def reading_planner(task_type: str, paper_ids: list[str], accepted: dict[str, Any], *, generation: int = 0) -> DeterministicPlanner:
    schema = TranslationOptionsInput if task_type == "translate" else DeepReadingOptionsInput
    options = schema.model_validate(accepted)
    if task_type not in {"deep_read", "translate"} or len(paper_ids) != 1 or not options.document_version_id:
        raise ValidationFailedError("invalid stored reading scope")
    args = {"paper_id": paper_ids[0], **options.model_dump(mode="json", exclude={"target_language"})}
    if task_type == "deep_read" and "reading_mode" not in accepted:
        args.pop("reading_mode", None)
    if task_type == "translate":
        if options.input_token_budget is not None:
            raise ValidationFailedError("翻译暂不支持 input_token_budget; 请移除此选项")
        args.pop("input_token_budget", None)
        args["target_language"] = options.target_language
    return DeterministicPlanner(
        steps=[PlanStep(id=f"{task_type}_{generation}" if generation else task_type,
                        skill_id=f"paper.{task_type}", input=args)],
        goal="执行已确认的文档范围",
    )


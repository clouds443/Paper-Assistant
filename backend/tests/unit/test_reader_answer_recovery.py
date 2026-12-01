import json

import httpx
import pytest
from pydantic import BaseModel, Field, ValidationError

from paper_assistant.providers.deepseek import DeepSeekProvider
from paper_assistant.providers.protocols import (
    GenerationBudget,
    ModelMessage,
    OutputValidationError,
)
from paper_assistant.providers.request_budget import request_budget_scope


class Answer(BaseModel):
    value: int


def reply(content, reason="stop", tokens=30, prompt=250):
    return {
        "choices": [{"message": {"content": content}, "finish_reason": reason}],
        "usage": {"completion_tokens": tokens, "prompt_tokens": prompt},
    }


def run(captured, replies, *, repairs=1, context=65536, requested=1500, configured=4096):
    def respond(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, json=replies[len(captured) - 1])

    provider = DeepSeekProvider(
        "test", transport=httpx.MockTransport(respond), context_window=context, max_output_tokens=configured
    )
    return provider.generate_structured(
        [ModelMessage.user("original question and E1")],
        Answer,
        schema_name="ReaderCompactAnswer",
        budget=GenerationBudget(max_output_tokens=requested, max_repairs=repairs),
    )


@pytest.mark.parametrize(
    ("first", "second_cap", "strategy"),
    [
        (reply('{"value": "BAD_DRAFT', "length"), 3000, "regenerate_after_length"),
        (reply('{"value": "BAD_DRAFT', tokens=1500), 3000, "regenerate_after_length"),
        (reply('{"value": 5 "BAD_DRAFT": 1}'), 1500, "correct_fields"),
        (reply('{"value": "BAD_DRAFT"}'), 1500, "correct_fields"),
    ],
)
def test_reader_recovers_once_without_echoing_broken_draft(first, second_cap, strategy):
    calls = []
    result = run(calls, [first, reply('{"value": 4}')])
    assert [c["max_tokens"] for c in calls] == [1500, second_cap]
    assert all(
        m["role"] != "assistant" and "BAD_DRAFT" not in m["content"] for m in calls[1]["messages"]
    )
    assert calls[1]["messages"][: len(calls[0]["messages"])] == calls[0]["messages"]
    assert result.data.value == 4 and result.usage.llm_calls == 2
    assert [d["outcome"] for d in result.diagnostics] == ["invalid", "valid"]
    assert result.diagnostics[-1]["strategy"] == strategy
    if strategy == "correct_fields":
        assert (
            result.diagnostics[0].get("error_position") is not None
            or "value" in calls[1]["messages"][-1]["content"]
        )


def test_valid_json_at_token_cap_with_stop_succeeds_first_try():
    calls = []
    result = run(calls, [reply('{"value": 3}', tokens=1500)])
    assert len(calls) == 1 and result.diagnostics[0]["outcome"] == "valid"


@pytest.mark.parametrize(("repairs", "attempt_count"), [(0, 1), (1, 2), (5, 2)])
def test_exhausted_recovery_is_terminal_without_exposing_content(repairs, attempt_count):
    calls = []
    with pytest.raises(OutputValidationError) as err:
        run(calls, [reply('{"value": "BAD_DRAFT')] * 2, repairs=repairs)
    assert len(calls) == attempt_count
    assert err.value.code == "ANSWER_FORMAT_INVALID"
    assert len(err.value.details["diagnostics"]) == attempt_count
    assert "BAD_DRAFT" not in str(err.value.details)


def test_length_recovery_fits_reported_context_headroom():
    calls = []
    run(calls, [reply("incomplete", "length", prompt=1800), reply('{"value": 1}')], context=3600)
    assert calls[1]["max_tokens"] == 1800


def test_recovery_never_dispatches_past_request_limit():
    calls = []
    with request_budget_scope(max_requests=1), pytest.raises(OutputValidationError) as err:
        run(calls, [reply("incomplete", "length")])
    assert len(calls) == 1
    assert err.value.details["diagnostics"][-1]["outcome"] == "budget_exhausted"


def test_decoder_limits_use_the_reader_failure_receipt():
    calls = []
    with pytest.raises(OutputValidationError) as err:
        run(calls, [reply('{"value":' + "7" * 5000 + "}")], repairs=0)
    assert err.value.details["diagnostics"][0]["error_type"] == "json_limits"


def test_schema_repair_explains_the_actual_bound_without_echoing_values():
    from paper_assistant.providers.reader_json import _schema_feedback

    class Limited(BaseModel):
        refs: list[str] = Field(max_length=2)

    with pytest.raises(ValidationError) as error:
        Limited(refs=["BAD_DRAFT", "B", "C"])
    feedback = _schema_feedback(error.value)
    assert "refs" in feedback and "max_length=2" in feedback and "BAD_DRAFT" not in feedback

@pytest.mark.parametrize(("configured", "window"), [(4096, 65536), (1800, 65536), (4096, 2200)])
def test_quick_formula_output_respects_settings_and_prompt_headroom(configured, window):
    from paper_assistant.providers.reader_json import _input_bound

    calls = []
    result = run(calls, [reply('{"value": 4}')], repairs=0,
                 context=window, requested=3000, configured=configured)
    assert len(calls) == result.usage.llm_calls == 1
    messages = [ModelMessage(**m) for m in calls[0]["messages"]]
    assert calls[0]["max_tokens"] == min(3000, configured, window - _input_bound(messages))

from typing import Any

import pytest
from pydantic import ValidationError

from app.api.openai.schemas import ChatCompletionRequest, ChatMessage


def test_accepts_valid_tool_history_and_normalizes_text_parts() -> None:
    request = ChatCompletionRequest.model_validate(
        {
            "model": "coding",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "hello"}]},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "lookup", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_1", "content": "done"},
            ],
            "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {}}}],
            "stream": True,
            "stream_options": {"include_usage": True},
        }
    )
    assert request.messages[0].content == "hello"
    assert request.messages[1].content is None


@pytest.mark.parametrize(
    "message",
    [
        {"role": "user"},
        {"role": "user", "content": None},
        {"role": "system", "content": None},
        {"role": "assistant", "content": None},
        {"role": "tool", "content": None, "tool_call_id": "c"},
        {"role": "user", "content": "hi", "tool_call_id": "c"},
        {"role": "tool", "content": "x"},
        {"role": "tool", "content": "x", "tool_call_id": "c", "tool_calls": []},
        {"role": "user", "content": "x", "tool_calls": []},
    ],
)
def test_rejects_invalid_message_fields(message: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ChatMessage.model_validate(message)


def test_accepts_user_assistant_and_tool_messages() -> None:
    assert ChatMessage(role="system", content="system").content == "system"
    assert ChatMessage(role="assistant", content="answer").content == "answer"
    assert ChatMessage(role="tool", content="result", tool_call_id="c").content == "result"


@pytest.mark.parametrize(
    "history",
    [
        [{"role": "tool", "tool_call_id": "missing", "content": "x"}],
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c", "content": "x"},
            {"role": "tool", "tool_call_id": "c", "content": "again"},
        ],
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}],
            },
            {"role": "user", "content": "continued"},
        ],
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}],
            }
        ],
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}],
            },
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c", "type": "function", "function": {"name": "g", "arguments": "{}"}}],
            },
        ],
    ],
)
def test_rejects_invalid_tool_history(history: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate({"model": "coding", "messages": history})


def test_rejects_duplicate_tool_call_ids() -> None:
    call = {"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}
    with pytest.raises(ValidationError, match="duplicate tool call id"):
        ChatCompletionRequest.model_validate(
            {
                "model": "coding",
                "messages": [
                    {"role": "assistant", "content": None, "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": "c", "content": "result"},
                    {"role": "assistant", "content": None, "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": "c", "content": "result"},
                ],
            }
        )


def test_rejects_unsupported_and_non_strict_values() -> None:
    body = {"model": "coding", "messages": [{"role": "user", "content": "hi"}]}
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate({**body, "n": 2})
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate({**body, "stream": 1})
    with pytest.raises(ValidationError):
        ChatCompletionRequest.model_validate({**body, "temperature": "0.3"})


def test_stream_options_require_stream() -> None:
    body = {"model": "coding", "messages": [{"role": "user", "content": "hi"}]}
    with pytest.raises(ValidationError, match="stream_options require stream=true"):
        ChatCompletionRequest.model_validate({**body, "stream_options": {"include_usage": True}})
    assert ChatCompletionRequest.model_validate({**body, "stream": True}).stream


def test_accepts_opencode_max_tokens_alias() -> None:
    request = ChatCompletionRequest.model_validate(
        {"model": "coding", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 24}
    )
    assert request.max_completion_tokens == 24

"""Strict OpenAI Chat Completions request schemas."""

from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TextPart(StrictModel):
    type: Literal["text"]
    text: str


MessageContent = str | list[TextPart] | None


class FunctionDefinition(StrictModel):
    name: Annotated[str, Field(min_length=1)]
    description: str | None = None
    parameters: dict[str, object] | None = None
    strict: bool | None = None


class ChatTool(StrictModel):
    type: Literal["function"]
    function: FunctionDefinition


class FunctionCall(StrictModel):
    name: Annotated[str, Field(min_length=1)]
    arguments: str


class ToolCall(StrictModel):
    id: Annotated[str, Field(min_length=1)]
    type: Literal["function"]
    function: FunctionCall


class ChatMessage(StrictModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: MessageContent
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[ToolCall] | None = None

    @model_validator(mode="before")
    @classmethod
    def allow_missing_assistant_call_content(cls, value: object) -> object:
        if isinstance(value, dict) and value.get("role") == "assistant" and value.get("tool_calls"):
            value = {**value}
            value.setdefault("content", None)
        return value

    @model_validator(mode="after")
    def check_role_fields(self) -> ChatMessage:
        if self.role == "tool":
            if not self.tool_call_id:
                raise ValueError("tool messages require tool_call_id")
            if self.tool_calls is not None:
                raise ValueError("tool messages cannot contain tool_calls")
        elif self.tool_call_id is not None:
            raise ValueError("tool_call_id is only valid for tool messages")
        if self.tool_calls is not None and self.role != "assistant":
            raise ValueError("tool_calls are only valid for assistant messages")
        if self.role == "assistant" and self.content is None and not self.tool_calls:
            raise ValueError("assistant messages require content or tool_calls")
        if self.role != "assistant" and self.content is None:
            raise ValueError(f"{self.role} messages require content")
        return self

    @model_validator(mode="after")
    def normalize_content(self) -> ChatMessage:
        if isinstance(self.content, list):
            self.content = "".join(part.text for part in self.content)
        return self


class StreamOptions(StrictModel):
    include_usage: bool | None = None


class ChatCompletionRequest(StrictModel):
    model: Annotated[str, Field(min_length=1)]
    messages: Annotated[list[ChatMessage], Field(min_length=1)]
    tools: list[ChatTool] | None = None
    tool_choice: Literal["auto", "none"] | None = None
    stream: bool = False
    stream_options: StreamOptions | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_completion_tokens: int | None = Field(
        default=None, gt=0, validation_alias=AliasChoices("max_completion_tokens", "max_tokens")
    )

    @model_validator(mode="after")
    def validate_request_options(self) -> ChatCompletionRequest:
        if self.stream_options is not None and not self.stream:
            raise ValueError("stream_options require stream=true")
        return self

    @model_validator(mode="after")
    def validate_history(self) -> ChatCompletionRequest:
        pending: set[str] = set()
        seen: set[str] = set()
        for message in self.messages:
            if pending and message.role != "tool":
                raise ValueError("each tool call must have a tool result before continuing the conversation")
            if message.role == "assistant" and message.tool_calls:
                for call in message.tool_calls:
                    if call.id in seen:
                        raise ValueError(f"duplicate tool call id: {call.id}")
                    seen.add(call.id)
                    pending.add(call.id)
            elif message.role == "tool":
                call_id = message.tool_call_id
                if call_id not in pending:
                    raise ValueError(f"unknown or duplicate tool_call_id: {call_id}")
                pending.remove(call_id)
        if pending:
            raise ValueError("each tool call must have exactly one tool result")
        return self

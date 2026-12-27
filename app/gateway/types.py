"""What a model is asked and what it answers, in no provider's format."""

from dataclasses import dataclass
from typing import Literal

type FinishReason = Literal["stop", "length"]
"""Why the model stopped writing: it was done, or the token limit cut the answer."""


@dataclass(frozen=True, slots=True)
class UserMessage:
    """What the user wrote."""

    text: str


@dataclass(frozen=True, slots=True)
class AssistantMessage:
    """What a model answered earlier."""

    text: str


type Message = UserMessage | AssistantMessage


@dataclass(frozen=True, slots=True)
class InferenceRequest:
    """Everything a model needs to answer.

    Clients only translate it into their API's format: role names and where the
    instructions go differ between providers, the content does not.

    Attributes:
        messages: The conversation, oldest first, ending with the new question.
        instructions: What the model has to know or follow besides the conversation, if anything.
        model: Public id of the model, or None for the default one. Read by the gateway; a client
            asks the one model it was made for.
    """

    messages: tuple[Message, ...]
    instructions: str | None = None
    model: str | None = None

    @property
    def estimated_tokens(self) -> int:
        """Roughly how many tokens the request has: 3 characters each, on the safe side for most languages."""
        return (len(self.instructions or "") + sum(len(message.text) for message in self.messages)) // 3 + 1


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Tokens the provider counted.

    Attributes:
        input_tokens: Tokens of the request.
        output_tokens: Tokens the model wrote, its reasoning included.
    """

    input_tokens: int
    output_tokens: int

    @property
    def total_tokens(self) -> int:
        """Tokens of the request and the answer together: what a call costs."""
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class Completion:
    """What a model answered.

    Attributes:
        text: The answer exactly as the model wrote it; may be empty.
        finish_reason: Why the model stopped.
        usage: What the call took, or None if the provider did not tell: that is not the same as nothing.
    """

    text: str
    finish_reason: FinishReason
    usage: TokenUsage | None


@dataclass(frozen=True, slots=True)
class InferenceResponse:
    """The answer to a request.

    Attributes:
        model: Public id of the model that answered.
        completion: What it answered.
    """

    model: str
    completion: Completion

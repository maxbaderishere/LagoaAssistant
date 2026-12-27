"""The OpenAI chat format, which Groq and Ollama follow."""

from app.gateway.types import InferenceRequest, UserMessage


def openai_messages(request: InferenceRequest) -> list[dict[str, str]]:
    """Return the instructions and the conversation as OpenAI chat messages."""
    system = [{"role": "system", "content": request.instructions}] if request.instructions else []
    return system + [
        {"role": "user" if isinstance(message, UserMessage) else "assistant", "content": message.text}
        for message in request.messages
    ]

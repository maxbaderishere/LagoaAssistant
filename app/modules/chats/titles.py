"""Names of new chats, made up by a model from the first question and answer."""

import re

from app.infrastructure.ai.client import AIClient
from app.infrastructure.ai.context import Context

GENERATED_TITLE_MAX_LENGTH = 60
"""Longest title taken from a model; users may give longer ones."""

_READ_CHARS = 1000
"""How much of the question and of the answer the model reads."""

_PROMPT = """\
Come up with a short title for a chat from its first message and the answer.
2 to 5 words, in the language of the user's message, without quotes, without a period at the end \
and without explanations. Reply with the title only.

User's message:
{prompt}

Assistant's answer:
{answer}"""

_LABEL = re.compile(r"^(?:title|t[ií]tulo|название)\s*:\s*", re.IGNORECASE)
_QUOTES = " \t*`\"'«»“”„"


async def write_title(client: AIClient, prompt: str, answer: str) -> str:
    """Return a title for a chat, or an empty string if the model gave nothing usable.

    Raises:
        ModelError: The model did not answer.
    """
    request = _PROMPT.format(prompt=prompt[:_READ_CHARS], answer=answer[:_READ_CHARS])
    return clean_title((await client.generate(Context.build(request))).text)


def clean_title(raw: str) -> str:
    """Turn a model's reply into a one-line title without Markdown, quotes, a label or a final period."""
    line = next((line for line in raw.splitlines() if line.strip()), "")
    title = _LABEL.sub("", _unwrap(line))
    title = " ".join(_unwrap(title).split())
    if len(title) > GENERATED_TITLE_MAX_LENGTH:
        title = title[:GENERATED_TITLE_MAX_LENGTH].rsplit(" ", 1)[0] + "…"
    return title


def _unwrap(line: str) -> str:
    # "#" opens a Markdown heading, but at the end it belongs to the title, as in "C#"
    return line.lstrip(_QUOTES + "#").rstrip(_QUOTES + ".!")

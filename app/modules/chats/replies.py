"""Quick replies: short answers to the assistant's question, to send with one tap."""

import re

from app.infrastructure.ai.client import AIClient
from app.infrastructure.ai.context import Context

MAX_REPLIES = 3
REPLY_MAX_LENGTH = 40

_READ_CHARS = 600
"""How much of the end of the answer the model reads."""

# The examples matter: without them small models answer as the assistant
# ("Here's how...") instead of suggesting what the user could say.
_PROMPT = """\
You suggest what a user can reply to an assistant with one tap.
Write up to 3 short replies FROM THE USER'S POINT OF VIEW to the assistant's last question: \
1-4 words each, in the language of the assistant.
If the question can be answered with yes or no, the first two replies are "Yes" and "No" in that language.
Put each reply on its own line, without numbers and explanations.

Example. Assistant: Quer que eu adicione comentários ao código?
Sim
Não
Só nas partes difíceis

Example. Assistant: Which film genre do you like most?
Comedies
Science fiction
Detective stories

Assistant: {ending}"""

# Not before a digit: "-5" and "1.5" are numbers, not list items
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]|\d+[.)])(?!\d)\s*")
_SEPARATOR = re.compile(r"[;,](?!\d)")
_QUOTES = " \t\"'«»“”„*`"


def asks_question(answer: str) -> bool:
    """Whether the end of the answer asks the user something."""
    return "?" in _ending(answer)


async def suggest_replies(client: AIClient, answer: str) -> list[str]:
    """Return a few short replies to an answer that ends with a question.

    Raises:
        ModelError: The model did not answer.
    """
    context = Context.build(_PROMPT.format(ending=_ending(answer)))
    return parse_replies((await client.generate(context)).text)


def parse_replies(raw: str) -> list[str]:
    """Turn a model's reply into a short list of distinct quick replies.

    Expects one reply per line; a single line is split at commas and semicolons.
    Drops list markers and quotes, and skips replies too long for a button.
    """
    lines = [line for line in raw.splitlines() if line.strip()]
    parts = _SEPARATOR.split(lines[0]) if len(lines) == 1 else lines
    replies: dict[str, str] = {}
    for part in parts:
        reply = _LIST_MARKER.sub("", part).lstrip(_QUOTES).rstrip(_QUOTES + ".")
        reply = " ".join(reply.split())
        if reply and len(reply) <= REPLY_MAX_LENGTH:
            replies.setdefault(reply.lower(), reply[0].upper() + reply[1:])
    return list(replies.values())[:MAX_REPLIES]


def _ending(answer: str) -> str:
    return answer.strip()[-_READ_CHARS:]

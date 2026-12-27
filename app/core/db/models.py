"""Every table, from the modules that own them.

Importing this module registers the tables in ``Base.metadata``, which Alembic's
autogenerate compares with the database. A module with a new table adds it here.
"""

from app.modules.auth.models import UserModel
from app.modules.chats.models import ChatModel, MessageModel, SummaryModel
from app.modules.limits.models import AnswerSlotModel, CounterModel
from app.modules.projects.models import ApiKeyModel, ProjectModel

__all__ = [
    "AnswerSlotModel",
    "ApiKeyModel",
    "ChatModel",
    "CounterModel",
    "MessageModel",
    "ProjectModel",
    "SummaryModel",
    "UserModel",
]

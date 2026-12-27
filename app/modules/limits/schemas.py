"""Bodies of the usage endpoint."""

from pydantic import BaseModel, ConfigDict


class QuotaOut(BaseModel):
    """How much of a limit is used.

    Attributes:
        limit: Most that may be used in a day.
        used: Used so far.
        resets_in: Seconds until it starts over; 0 if nothing was used yet.
    """

    model_config = ConfigDict(from_attributes=True)

    limit: int
    used: int
    resets_in: int


class UsageOut(BaseModel):
    """What the signed-in user has used of the day's limits."""

    model_config = ConfigDict(from_attributes=True)

    messages: QuotaOut
    tokens: QuotaOut

from app.core.db import models
from app.core.db.base import Base


def test_list_of_models_has_every_table() -> None:
    listed = {getattr(models, name).__tablename__ for name in models.__all__}

    assert listed == set(Base.metadata.tables)

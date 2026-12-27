# Database migrations

Alembic migrations of the Lagoa database. The URL comes from `DATABASE_URL`.

After changing a module's `models.py`, generate a migration, read it and apply it:

```bash
uv run alembic revision --autogenerate -m "Describe the change"
uv run alembic upgrade head
```

A new table also has to be listed in `app/core/db/models.py`, otherwise Alembic does not see it.

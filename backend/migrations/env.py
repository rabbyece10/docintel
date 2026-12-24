from alembic import context

from app.db import get_engine
from app.models import Base

# These PostgreSQL indexes are written by hand in the migration, so autogenerate skips them.
SEARCH_INDEXES = {"ix_search_chunks_text", "ix_search_chunks_embedding"}


def include_object(_object, name, _type, _reflected, _compare_to) -> bool:
    return name not in SEARCH_INDEXES


if context.is_offline_mode():
    raise SystemExit("Offline migrations are not supported. Connect to a database instead.")

with get_engine().connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        include_object=include_object,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()

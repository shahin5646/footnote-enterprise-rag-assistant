import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import settings, to_sqlalchemy_url
from app.db.models import Base

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = getattr(context, "config", None)

# Interpret the config file for Python logging.
if config is not None and config.config_file_name is not None:
    fileConfig(config.config_file_name)

# target metadata for 'autogenerate' support
target_metadata = Base.metadata


PARTITION_TABLES = {
    "chunks_technology",
    "chunks_consumer_cyclical",
    "chunks_communication_services",
    "chunks_default",
}


def include_object(
    object: object,
    name: str | None,
    type_: str,
    reflected: bool,
    compare_to: object | None,
) -> bool:
    """Exclude external schemas like auth and child table partitions from autogenerate."""
    schema = getattr(object, "schema", None)
    if schema is None and hasattr(object, "table"):
        schema = getattr(object.table, "schema", None)
    if schema == "auth":
        return False

    table_name = name if type_ == "table" else getattr(getattr(object, "table", None), "name", None)
    return table_name not in PARTITION_TABLES


def get_url() -> str:
    """Retrieve synchronous database URL from settings."""
    override = os.getenv("ALEMBIC_DATABASE_URL")
    if override:
        return to_sqlalchemy_url(override, "psycopg2")
    return settings.sync_database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = get_url()

    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
        )

        with context.begin_transaction():
            context.run_migrations()


if config is not None:
    if context.is_offline_mode():
        run_migrations_offline()
    else:
        run_migrations_online()

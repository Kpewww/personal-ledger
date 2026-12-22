import os

from alembic import context
from sqlalchemy import engine_from_config, pool

from finance_api.db.models import Base

config = context.config
url = config.get_main_option("sqlalchemy.url")
if os.environ.get("DATABASE_URL") and url == "sqlite:///var/finance.sqlite":
    url = os.environ["DATABASE_URL"]


def run_migrations_online():
    engine = engine_from_config({"sqlalchemy.url": url}, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with engine.connect() as connection:
        if connection.dialect.name == "postgresql":  # 多个冷启动实例同时迁移时串行化
            connection.exec_driver_sql("SELECT pg_advisory_lock(727274)")
            connection.commit()
        try:
            context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
            with context.begin_transaction():
                context.run_migrations()
        finally:
            if connection.dialect.name == "postgresql":
                connection.exec_driver_sql("SELECT pg_advisory_unlock(727274)")
                connection.commit()


run_migrations_online()

from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from app.config import settings
from app.shared.infrastructure.database import Base

# IMPORTANT: as business modules add ORM models, import them here (or from a single
# aggregator module) so they register on Base.metadata and autogenerate can see them.
from app.modules.auth.infrastructure.persistence import models as _auth_models  # noqa: E402, F401
from app.modules.closing.infrastructure import models as _closing_models  # noqa: E402, F401
from app.modules.intake.infrastructure import models as _intake_models  # noqa: E402, F401
from app.modules.vocabulary.infrastructure import models as _vocabulary_models  # noqa: E402, F401
from app.modules.companies.infrastructure.persistence import models as _companies_models  # noqa: E402, F401
from app.modules.products.infrastructure.persistence import models as _products_models  # noqa: E402, F401
from app.modules.sales.infrastructure.persistence import models as _sales_models  # noqa: E402, F401
from app.modules.inventory.infrastructure.persistence import models as _inventory_models  # noqa: E402, F401
from app.modules.kpis.infrastructure.persistence import models as _kpis_models  # noqa: E402, F401
from app.modules.recommendations.infrastructure.persistence import models as _recommendations_models  # noqa: E402, F401
from app.modules.ingestion.infrastructure.persistence import models as _ingestion_models  # noqa: E402, F401
from app.modules.data_preparation.infrastructure.persistence import models as _data_prep_models  # noqa: E402, F401
from app.modules.forecasting.infrastructure.persistence import models as _forecasting_models  # noqa: E402, F401
from app.modules.notifications.infrastructure.persistence import models as _notifications_models  # noqa: E402, F401
from app.modules.files.infrastructure.persistence import models as _files_models  # noqa: E402, F401
from app.modules.reports.infrastructure.persistence import models as _reports_models  # noqa: E402, F401
from app.modules.audit.infrastructure.persistence import models as _audit_models  # noqa: E402, F401
from app.modules.dashboard.infrastructure.persistence import models as _dashboard_models  # noqa: E402, F401
from app.modules.admin.infrastructure.persistence import models as _admin_models  # noqa: E402, F401
from app.modules.billing.infrastructure.persistence import models as _billing_models  # noqa: E402, F401
from app.modules.validation.infrastructure.persistence import models as _validation_models  # noqa: E402, F401
from app.shared.infrastructure.storage import models as _storage_models  # noqa: E402, F401
# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Set sqlalchemy.url from our application settings
config.set_main_option("sqlalchemy.url", settings.database_url)

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
target_metadata = Base.metadata


# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

"""Engine/session plumbing + the tenant-scoping pattern.

Multi-tenancy is enforced twice (defense in depth):

1. In code: every repository query filters by clinic_id explicitly.
2. In Postgres: row-level security (RLS) policies compare each row's
   clinic_id to the `app.current_clinic_id` session variable. The policies
   use current_setting('app.current_clinic_id', true), which is NULL when
   the variable is unset — NULL never equals anything, so a session that
   forgot to set the tenant sees (and can write) NOTHING. Fail closed.

The variable is set with set_config(..., is_local => true), which is
*transaction-scoped*: it evaporates on commit/rollback. So instead of setting
it once, tenant_session() installs an event listener that re-sets it at the
start of every transaction the session opens. Handlers should do all work for
one inbound message/job inside one tenant_session().

SQLite (unit tests) has no RLS or session variables; the listener no-ops
there and tests exercise the repository-layer scoping. RLS enforcement itself
is verified against real Postgres — see tests/test_persistence.py (Postgres
tests run when TEST_POSTGRES_URL is set, e.g. to the docker-compose DB).
"""
import uuid
from contextlib import contextmanager
from functools import lru_cache
from typing import Iterator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings

# The Postgres GUC ("grand unified configuration" variable) naming the active
# tenant. Referenced by name in the RLS policies (alembic migration 0001).
TENANT_GUC = "app.current_clinic_id"


@lru_cache
def get_engine() -> Engine:
    return create_engine(settings.database_url, pool_pre_ping=True)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def bind_tenant(session: Session, clinic_id: uuid.UUID) -> None:
    """Make `session` operate as tenant `clinic_id` (Postgres only).

    Installs an after_begin listener so the GUC is (re-)set on every
    transaction this session opens — required because set_config(...,
    is_local=true) only lives until the surrounding transaction ends.
    """
    if session.get_bind().dialect.name != "postgresql":
        return  # SQLite unit tests: no GUCs/RLS; repo-layer scoping applies.

    @event.listens_for(session, "after_begin")
    def _set_tenant(sess: Session, transaction, connection) -> None:
        connection.execute(
            text("SELECT set_config(:guc, :clinic_id, true)"),
            {"guc": TENANT_GUC, "clinic_id": str(clinic_id)},
        )


@contextmanager
def tenant_session(
    clinic_id: uuid.UUID,
    *,
    session_factory: sessionmaker[Session] | None = None,
) -> Iterator[Session]:
    """A unit-of-work Session scoped to one clinic.

    Usage:
        with tenant_session(clinic.id) as session:
            patient = patients.get_patient_by_phone(session, ...)
    Commits on clean exit, rolls back on exception.
    """
    factory = session_factory or get_session_factory()
    session = factory()
    bind_tenant(session, clinic_id)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

"""Declarative base + shared column types for all models.

Conventions (see docs/architecture.md):
- UUID primary keys, generated client-side (uuid4). Client-side matters:
  the row-level-security pattern needs to know a clinic's id *before* the
  INSERT, so it can set the tenant session variable first.
- Every table carries clinic_id (on `clinics` itself, `id` plays that role).
- created_at is set by the database (server_default), not the app.
"""
from sqlalchemy import JSON, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


# JSON on SQLite (unit tests), JSONB on Postgres (real deployments).
JSONPayload = JSON().with_variant(JSONB(astext_type=Text()), "postgresql")

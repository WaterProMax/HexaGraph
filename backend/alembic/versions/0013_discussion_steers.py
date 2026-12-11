"""discussion proposals: keep superseded versions

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-04

A steered round may need a second proposal from the same author in the same
round while the superseded one stays visible as history.  Drop the
``(session_id, author_bot_id, round)`` unique constraint and add a JSON
``payload`` column holding ``stale``/``steer_id`` flags.
"""

import sqlalchemy as sa

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    existing = _columns("discussion_proposals")
    if not existing or "payload" in existing:
        return
    with op.batch_alter_table("discussion_proposals", recreate="always") as batch:
        batch.drop_constraint("uq_discussion_proposals_author_round", type_="unique")
        batch.add_column(
            sa.Column("payload", sa.JSON(), nullable=False, server_default="{}")
        )
        batch.create_index(
            "ix_discussion_proposals_session_round", ["session_id", "round"]
        )


def downgrade() -> None:
    existing = _columns("discussion_proposals")
    if not existing or "payload" not in existing:
        return
    with op.batch_alter_table("discussion_proposals", recreate="always") as batch:
        batch.drop_index("ix_discussion_proposals_session_round")
        batch.drop_column("payload")
        batch.create_unique_constraint(
            "uq_discussion_proposals_author_round",
            ["session_id", "author_bot_id", "round"],
        )

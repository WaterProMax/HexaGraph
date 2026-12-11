"""rework closed loop

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-10

Expands ``defects`` into the unified problem store and adds the diagnosis,
decision, execution, blocker, verification, command receipt and outbox tables.
The migration refuses a downgrade that would silently drop new problems or
convert a stage-level problem (``task_code IS NULL``) back to the old schema.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

_DEFECT_COLUMNS = {
    "defect_id",
    "run_id",
    "task_code",
    "payload",
    "project_id",
    "kind",
    "workflow_state",
    "signature",
    "revision",
    "schema_version",
    "created_at",
    "updated_at",
}

_NEW_TABLES = (
    "rework_diagnoses",
    "rework_decisions",
    "rework_executions",
    "task_blockers",
    "rework_verifications",
    "command_receipts",
    "rework_outbox",
)


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _create_new_tables() -> None:
    tables = _tables()
    if "rework_diagnoses" not in tables:
        op.create_table(
            "rework_diagnoses",
            sa.Column("diagnosis_id", sa.String(), primary_key=True),
            sa.Column("problem_id", sa.String(), nullable=False),
            sa.Column("run_id", sa.String(), server_default=""),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        )
        op.create_index("ix_rework_diagnoses_problem", "rework_diagnoses", ["problem_id"])
    if "rework_decisions" not in tables:
        op.create_table(
            "rework_decisions",
            sa.Column("decision_id", sa.String(), primary_key=True),
            sa.Column("problem_id", sa.String(), nullable=False),
            sa.Column("run_id", sa.String(), server_default=""),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        )
        op.create_index("ix_rework_decisions_problem", "rework_decisions", ["problem_id"])
    if "rework_executions" not in tables:
        op.create_table(
            "rework_executions",
            sa.Column("execution_id", sa.String(), primary_key=True),
            sa.Column("problem_id", sa.String(), nullable=False),
            sa.Column("run_id", sa.String(), server_default=""),
            sa.Column("active_problem_id", sa.String(), nullable=True),
            sa.Column("status", sa.String(), server_default="pending"),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
            sa.UniqueConstraint("active_problem_id", name="uq_rework_executions_active_problem"),
        )
        op.create_index("ix_rework_executions_problem", "rework_executions", ["problem_id"])
    if "task_blockers" not in tables:
        op.create_table(
            "task_blockers",
            sa.Column("blocker_id", sa.String(), primary_key=True),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("problem_id", sa.String(), server_default=""),
            sa.Column("task_code", sa.String(), server_default=""),
            sa.Column("owner_kind", sa.String(), server_default="problem"),
            sa.Column("owner_id", sa.String(), server_default=""),
            sa.Column("reason", sa.Text(), server_default=""),
            sa.Column("generation", sa.String(), server_default=""),
            sa.Column("active", sa.Integer(), server_default="1"),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
        )
        op.create_index("ix_task_blockers_run_task", "task_blockers", ["run_id", "task_code"])
        op.create_index("ix_task_blockers_problem", "task_blockers", ["problem_id"])
    if "rework_verifications" not in tables:
        op.create_table(
            "rework_verifications",
            sa.Column("verification_id", sa.String(), primary_key=True),
            sa.Column("problem_id", sa.String(), nullable=False),
            sa.Column("run_id", sa.String(), server_default=""),
            sa.Column("check_id", sa.String(), server_default=""),
            sa.Column("task_code", sa.String(), server_default=""),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        )
        op.create_index("ix_rework_verifications_problem", "rework_verifications", ["problem_id"])
    if "command_receipts" not in tables:
        op.create_table(
            "command_receipts",
            sa.Column("receipt_id", sa.String(), primary_key=True),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("command_id", sa.String(), nullable=False),
            sa.Column("idempotency_key", sa.String(), nullable=False),
            sa.Column("request_hash", sa.String(), server_default=""),
            sa.Column("expected_revision", sa.Integer(), server_default="0"),
            sa.Column("status", sa.String(), server_default="completed"),
            sa.Column("active_execution_id", sa.String(), server_default=""),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.UniqueConstraint("run_id", "command_id", "idempotency_key", name="uq_command_receipts_key"),
        )
        op.create_index("ix_command_receipts_run", "command_receipts", ["run_id"])
    if "rework_outbox" not in tables:
        op.create_table(
            "rework_outbox",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("event_key", sa.String(), nullable=False),
            sa.Column("seq", sa.Integer(), server_default="0"),
            sa.Column("kind", sa.String(), server_default=""),
            sa.Column("subject", sa.String(), server_default=""),
            sa.Column("actor", sa.String(), server_default="system"),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(), server_default="pending"),
            sa.Column("attempts", sa.Integer(), server_default="0"),
            sa.Column("last_error", sa.Text(), server_default=""),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.Column("delivered_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("run_id", "event_key", name="uq_rework_outbox_event_key"),
        )
        op.create_index("ix_rework_outbox_pending", "rework_outbox", ["run_id", "status"])


def upgrade() -> None:
    existing = _columns("defects")
    if existing and "workflow_state" not in existing:
        with op.batch_alter_table("defects", recreate="always") as batch:
            batch.alter_column("task_code", existing_type=sa.String(), nullable=True)
            batch.add_column(sa.Column("project_id", sa.String(), server_default=""))
            batch.add_column(sa.Column("kind", sa.String(), server_default="unknown"))
            batch.add_column(sa.Column("workflow_state", sa.String(), server_default="reported"))
            batch.add_column(sa.Column("signature", sa.String(), server_default=""))
            batch.add_column(sa.Column("revision", sa.Integer(), server_default="1"))
            batch.add_column(sa.Column("schema_version", sa.Integer(), server_default="1"))
            batch.add_column(sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()))
            batch.add_column(sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()))
    elif not existing:
        op.create_table(
            "defects",
            sa.Column("defect_id", sa.String(), primary_key=True),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("task_code", sa.String(), nullable=True),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("project_id", sa.String(), server_default=""),
            sa.Column("kind", sa.String(), server_default="unknown"),
            sa.Column("workflow_state", sa.String(), server_default="reported"),
            sa.Column("signature", sa.String(), server_default=""),
            sa.Column("revision", sa.Integer(), server_default="1"),
            sa.Column("schema_version", sa.Integer(), server_default="1"),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
        )
    _create_new_tables()
    indexes = {item["name"] for item in sa.inspect(op.get_bind()).get_indexes("defects")}
    if "ix_defects_run_state" not in indexes:
        op.create_index("ix_defects_run_state", "defects", ["run_id", "workflow_state"])
    if "ix_defects_run_signature" not in indexes:
        op.create_index("ix_defects_run_signature", "defects", ["run_id", "signature"])
    # Preserve the old resolved fact instead of treating every legacy row as a
    # fresh report.  Adapters still mark rows without source/attempt/version as
    # ``legacy_unbound`` and read-only until they are located.
    connection = op.get_bind()
    connection.execute(
        sa.text(
            "update defects set workflow_state = 'resolved' "
            "where json_valid(payload) and json_extract(payload, '$.status') = 'resolved'"
        )
    )


def _has_data(table: str) -> bool:
    connection = op.get_bind()
    return bool(connection.execute(sa.text(f"select 1 from {table} limit 1")).fetchone())


def downgrade() -> None:
    """Only an explicitly lossless copy may go back to 0013."""
    tables = _tables()
    for table in _NEW_TABLES:
        if table in tables and _has_data(table):
            raise RuntimeError(
                f"downgrade refused: {table} contains rework data; export it before downgrading"
            )
    if "defects" in tables:
        connection = op.get_bind()
        incompatible = connection.execute(
            sa.text(
                "select 1 from defects where task_code is null "
                "or coalesce(schema_version, 1) > 1 limit 1"
            )
        ).fetchone()
        if incompatible:
            raise RuntimeError(
                "downgrade refused: defects contains stage-level or new-schema problems"
            )
    for table in reversed(_NEW_TABLES):
        if table in _tables():
            op.drop_table(table)
    if "defects" in _tables():
        columns = _columns("defects")
        if "workflow_state" in columns:
            existing_indexes = {
                item["name"] for item in sa.inspect(op.get_bind()).get_indexes("defects")
            }
            for name in ("ix_defects_run_state", "ix_defects_run_signature"):
                if name in existing_indexes:
                    op.drop_index(name, table_name="defects")
            with op.batch_alter_table("defects", recreate="always") as batch:
                for column in (
                    "updated_at",
                    "created_at",
                    "schema_version",
                    "revision",
                    "signature",
                    "workflow_state",
                    "kind",
                    "project_id",
                ):
                    if column in columns:
                        batch.drop_column(column)
                batch.alter_column("task_code", existing_type=sa.String(), nullable=False)
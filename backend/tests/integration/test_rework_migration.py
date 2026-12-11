from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from alembic import command
from app.storage.migrate import alembic_config

HEAD = "0014"
PREVIOUS = "0013"


def _version(db: Path) -> str:
    connection = sqlite3.connect(db)
    try:
        row = connection.execute("select version_num from alembic_version").fetchone()
        return str(row[0]) if row else ""
    finally:
        connection.close()


def _tables(db: Path) -> set[str]:
    connection = sqlite3.connect(db)
    try:
        return {
            str(row[0])
            for row in connection.execute("select name from sqlite_master where type='table'")
        }
    finally:
        connection.close()


def _columns(db: Path, table: str) -> set[str]:
    connection = sqlite3.connect(db)
    try:
        return {str(row[1]) for row in connection.execute(f"pragma table_info({table})")}
    finally:
        connection.close()


def _assert_head_schema(db: Path) -> None:
    assert _version(db) == HEAD
    assert {
        "defects",
        "rework_diagnoses",
        "rework_decisions",
        "rework_executions",
        "task_blockers",
        "rework_verifications",
        "command_receipts",
        "rework_outbox",
    } <= _tables(db)
    columns = _columns(db, "defects")
    assert {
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
    } <= columns
    # task_code must be nullable for pre-task problems.
    connection = sqlite3.connect(db)
    try:
        info = {row[1]: row for row in connection.execute("pragma table_info(defects)")}
        assert info["task_code"][3] == 0
    finally:
        connection.close()


def test_empty_database_upgrades_and_empty_downgrade_is_lossless(tmp_path: Path) -> None:
    db = tmp_path / "empty.db"
    command.upgrade(alembic_config(db), "head")
    _assert_head_schema(db)
    command.upgrade(alembic_config(db), "head")  # repeated run is a no-op
    _assert_head_schema(db)
    command.downgrade(alembic_config(db), PREVIOUS)
    assert _version(db) == PREVIOUS
    assert not ({"rework_diagnoses", "rework_decisions"} & _tables(db))
    command.upgrade(alembic_config(db), "head")
    _assert_head_schema(db)


def test_0013_copy_imports_old_open_and_resolved_defects(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    command.upgrade(alembic_config(db), PREVIOUS)
    connection = sqlite3.connect(db)
    try:
        connection.execute(
            "insert into defects (defect_id, run_id, task_code, payload) values (?, ?, ?, ?)",
            ("D-OPEN", "R-1", "T-01", '{"defect_id":"D-OPEN","run_id":"R-1","task_code":"T-01","detail":"open"}'),
        )
        connection.execute(
            "insert into defects (defect_id, run_id, task_code, payload) values (?, ?, ?, ?)",
            ("D-DONE", "R-1", "T-02", '{"defect_id":"D-DONE","run_id":"R-1","task_code":"T-02","status":"resolved","detail":"done"}'),
        )
        connection.commit()
    finally:
        connection.close()
    command.upgrade(alembic_config(db), "head")
    _assert_head_schema(db)
    connection = sqlite3.connect(db)
    try:
        rows = connection.execute(
            "select defect_id, task_code, workflow_state, schema_version from defects order by defect_id"
        ).fetchall()
    finally:
        connection.close()
    assert rows == [
        ("D-DONE", "T-02", "resolved", 1),
        ("D-OPEN", "T-01", "reported", 1),
    ]


def test_stage_problem_without_task_is_allowed_after_upgrade(tmp_path: Path) -> None:
    db = tmp_path / "stage.db"
    command.upgrade(alembic_config(db), "head")
    connection = sqlite3.connect(db)
    try:
        connection.execute(
            "insert into defects (defect_id, run_id, task_code, payload, workflow_state, kind, schema_version) "
            "values (?, ?, ?, ?, ?, ?, ?)",
            (
                "P-STAGE",
                "R-1",
                None,
                '{"problem_id":"P-STAGE","run_id":"R-1","workflow_state":"needs_triage"}',
                "needs_triage",
                "spec_ambiguity",
                2,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    command.downgrade(alembic_config(db), PREVIOUS) if False else None
    with pytest.raises(RuntimeError, match="refused"):
        command.downgrade(alembic_config(db), PREVIOUS)
    assert _version(db) == HEAD


def test_new_rework_data_blocks_downgrade(tmp_path: Path) -> None:
    db = tmp_path / "data.db"
    command.upgrade(alembic_config(db), "head")
    connection = sqlite3.connect(db)
    try:
        connection.execute(
            "insert into rework_diagnoses (diagnosis_id, problem_id, run_id, payload) values (?, ?, ?, ?)",
            ("DG-1", "P-1", "R-1", "{}"),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(RuntimeError, match="refused"):
        command.downgrade(alembic_config(db), PREVIOUS)
    assert _version(db) == HEAD
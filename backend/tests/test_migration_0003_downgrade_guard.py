"""Focused tests for migration 20261222_0003 downgrade safety guard (online lock & offline SQL)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "20261222_0003_action_leases_and_immutability.py"
)


def _load_migration_module():
    spec = importlib.util.spec_from_file_location("migration_20261222_0003", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_offline_downgrade_sql_emits_executable_guard_before_destructive_ddl() -> None:
    backend_root = Path(__file__).resolve().parents[1]
    # Run in a subprocess so Alembic's logging fileConfig never disables app.* loggers in pytest.
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "20261222_0003:20261222_0002", "--sql"],
        cwd=str(backend_root),
        capture_output=True,
        text=True,
        check=True,
    )
    sql = proc.stdout

    lock_pos = sql.find("LOCK TABLE action_requests IN ACCESS EXCLUSIVE MODE")
    do_pos = sql.find("DO $$")
    check_pos = sql.find("verification_status = 'MANUALLY_VERIFIED'")
    raise_pos = sql.find("RAISE EXCEPTION 'Downgrade aborted:")
    drop_trigger_pos = sql.find("DROP TRIGGER")
    drop_col_pos = sql.find("DROP COLUMN")

    assert do_pos != -1
    assert lock_pos != -1
    assert check_pos != -1
    assert raise_pos != -1
    assert drop_trigger_pos != -1
    assert drop_col_pos != -1
    assert do_pos < lock_pos < check_pos < raise_pos < drop_trigger_pos < drop_col_pos


def test_online_downgrade_acquires_access_exclusive_lock_before_count_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_migration_module()
    executed_sql: list[str] = []

    class FakeResult:
        def scalar_one(self) -> int:
            return 2

    class FakeBind:
        def execute(self, stmt):
            executed_sql.append(str(stmt))
            return FakeResult()

    fake_ctx = MagicMock()
    fake_ctx.as_sql = False

    monkeypatch.setattr(module.op, "get_context", lambda: fake_ctx)
    monkeypatch.setattr(module.op, "get_bind", lambda: FakeBind())
    monkeypatch.setattr(
        module.op,
        "execute",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Destructive DDL must not execute when MANUALLY_VERIFIED rows exist")
        ),
    )

    with pytest.raises(RuntimeError, match="2 action_requests row\\(s\\)"):
        module.downgrade()

    assert len(executed_sql) == 2
    assert executed_sql[0].strip() == "LOCK TABLE action_requests IN ACCESS EXCLUSIVE MODE"
    assert "COUNT(*)" in executed_sql[1]
    assert "MANUALLY_VERIFIED" in executed_sql[1]

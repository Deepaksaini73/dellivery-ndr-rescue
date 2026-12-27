"""Offline SQL guard ordering test for migration 20261222_0004 downgrade."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_migration_0004_offline_downgrade_sql_emits_guard_before_ddl() -> None:
    backend_root = Path(__file__).resolve().parents[1]
    # Run in subprocess so Alembic fileConfig() does not disable pytest app.* loggers.
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "20261222_0004:20261222_0003", "--sql"],
        cwd=backend_root,
        capture_output=True,
        text=True,
        check=True,
    )
    sql = proc.stdout
    guard_pos = sql.find("LOCK TABLE messages IN ACCESS EXCLUSIVE MODE")
    raise_pos = sql.find("RAISE EXCEPTION 'Downgrade aborted:")
    drop_idx_pos = sql.find("DROP INDEX ix_messages_inflight_lease")
    drop_col_pos = sql.find("DROP COLUMN dispatch_started_at")
    assert guard_pos != -1
    assert raise_pos > guard_pos
    assert drop_idx_pos > raise_pos
    assert drop_col_pos > drop_idx_pos

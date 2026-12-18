from __future__ import annotations

import sqlite3

from app.services.backup import create_backup, list_backups, restore_backup, system_health


def test_backup_contains_database_and_market_manifest_and_can_restore(tmp_path):
    database = tmp_path / "app.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute("create table sample (value text)")
        connection.execute("insert into sample values ('before')")
        # Core schema tables required by restore validation.
        connection.execute("create table instruments (symbol text primary key)")
        connection.execute("create table candles (id integer primary key)")
        connection.execute("create table training_sessions (id text primary key)")
        connection.commit()
    finally:
        connection.close()
    market = tmp_path / "market" / "BTCUSDT" / "2025" / "01"
    market.mkdir(parents=True)
    (market / "1m.parquet").write_bytes(b"market-data")

    created = create_backup(tmp_path)
    second = create_backup(tmp_path)
    assert second["filename"] != created["filename"]
    assert created["market_file_count"] == 1
    assert {item["filename"] for item in list_backups(tmp_path)} >= {created["filename"], second["filename"]}
    assert system_health(tmp_path)["market"]["file_count"] == 1

    connection = sqlite3.connect(database)
    try:
        connection.execute("update sample set value = 'after'")
        connection.commit()
    finally:
        connection.close()
    restored = restore_backup(tmp_path, created["filename"])
    assert restored["restored"] is True
    assert (tmp_path / restored["safety_database"]).exists()
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("select value from sample").fetchone()[0] == "before"
    finally:
        connection.close()

import json
import math
import random
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

DB_PATH = Path(__file__).resolve().parent / "wattwise.db"

DEFAULT_SLABS = [
    {"upto": 100, "rate": 4.50, "label": "0 - 100 kWh"},
    {"upto": 300, "rate": 6.80, "label": "101 - 300 kWh"},
    {"upto": 500, "rate": 8.50, "label": "301 - 500 kWh"},
    {"upto": None, "rate": 10.00, "label": "500+ kWh"},
]


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {r["name"] for r in rows}


def init_db() -> None:
    with db_session() as conn:
        # Preserve auth tables across schema checks
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                remember_me INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                code_hash TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )

        # If devices table had multi-tenant user_id, reset energy demo tables cleanly (keeping users)
        existing_tables = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "devices" in existing_tables and "user_id" in _table_columns(conn, "devices"):
            conn.executescript(
                """
                DROP TABLE IF EXISTS alerts;
                DROP TABLE IF EXISTS consumption_records;
                DROP TABLE IF EXISTS devices;
                DROP TABLE IF EXISTS user_settings;
                DROP TABLE IF EXISTS settings;
                """
            )
        else:
            conn.execute("DROP TABLE IF EXISTS user_settings;")

        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                room TEXT NOT NULL,
                rated_watts REAL NOT NULL,
                standby_watts REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL CHECK (status IN ('ON', 'OFF')),
                runtime_hours_today REAL NOT NULL DEFAULT 0.0,
                max_expected_hours REAL NOT NULL DEFAULT 8.0,
                is_essential INTEGER NOT NULL DEFAULT 0,
                energy_rating_stars INTEGER NOT NULL DEFAULT 4,
                iot_node_id TEXT NOT NULL,
                last_updated TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS consumption_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id INTEGER NOT NULL,
                timestamp TEXT NOT NULL,
                date_str TEXT NOT NULL,
                kwh REAL NOT NULL,
                wasted_kwh REAL NOT NULL DEFAULT 0.0,
                power_watts REAL NOT NULL,
                source TEXT NOT NULL DEFAULT 'simulator',
                FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_consumption_date
                ON consumption_records(date_str);
            CREATE INDEX IF NOT EXISTS idx_consumption_device
                ON consumption_records(device_id);

            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id INTEGER,
                alert_type TEXT NOT NULL,
                severity TEXT NOT NULL CHECK (severity IN ('critical', 'warning', 'info')),
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                wasted_kwh REAL NOT NULL DEFAULT 0.0,
                is_resolved INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                tariff_per_kwh REAL NOT NULL DEFAULT 7.50,
                fixed_monthly_charge REAL NOT NULL DEFAULT 150.0,
                daily_threshold_kwh REAL NOT NULL DEFAULT 18.0,
                monthly_threshold_kwh REAL NOT NULL DEFAULT 450.0,
                demo_mode INTEGER NOT NULL DEFAULT 1,
                tariff_slabs_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )

    seed_if_empty()


def seed_if_empty(force_reset: bool = False) -> None:
    now = datetime.now()
    now_iso = now.isoformat(timespec="seconds")

    with db_session() as conn:
        if force_reset:
            conn.execute("DELETE FROM alerts;")
            conn.execute("DELETE FROM consumption_records;")
            conn.execute("DELETE FROM devices;")
            conn.execute("DELETE FROM settings;")
            conn.execute(
                "DELETE FROM sqlite_sequence WHERE name IN ('devices','consumption_records','alerts');"
            )

        settings_count = conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
        if settings_count == 0:
            conn.execute(
                """
                INSERT INTO settings (
                    id, tariff_per_kwh, fixed_monthly_charge,
                    daily_threshold_kwh, monthly_threshold_kwh,
                    demo_mode, tariff_slabs_json, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    7.50,
                    150.0,
                    18.0,
                    450.0,
                    1,
                    json.dumps(DEFAULT_SLABS),
                    now_iso,
                ),
            )

        device_count = conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        if device_count > 0:
            return

        seed_devices = [
            ("Living Room LED Lights", "Lights", "Living Room", 65.0, 0.0, "ON", 9.5, 6.0, 0, 5, "WW-NODE-01", now_iso),
            ("Corridor & Porch Lights", "Lights", "Exterior", 55.0, 0.0, "ON", 13.2, 5.0, 0, 4, "WW-NODE-02", now_iso),
            ("Bedroom Ceiling Fans (3x)", "Fans", "Bedrooms", 210.0, 0.0, "ON", 11.4, 10.0, 0, 4, "WW-NODE-03", now_iso),
            ("Master Split Air Conditioner", "Air Conditioners", "Master Bedroom", 1550.0, 14.0, "ON", 10.2, 6.0, 0, 3, "WW-NODE-04", now_iso),
            ("Kitchen Double-Door Refrigerator", "Refrigerators", "Kitchen", 185.0, 0.0, "ON", 24.0, 24.0, 1, 5, "WW-NODE-05", now_iso),
            ("Home Office Computer Setup", "Computers", "Study Room", 320.0, 18.0, "ON", 8.8, 8.0, 0, 4, "WW-NODE-06", now_iso),
            ("4K Smart Television", "Television", "Living Room", 145.0, 15.0, "OFF", 5.2, 4.0, 0, 4, "WW-NODE-07", now_iso),
            ("Guest Room Inverter AC", "Air Conditioners", "Guest Room", 1350.0, 12.0, "OFF", 2.5, 5.0, 0, 5, "WW-NODE-08", now_iso),
        ]

        conn.executemany(
            """
            INSERT INTO devices (
                name, category, room, rated_watts, standby_watts,
                status, runtime_hours_today, max_expected_hours,
                is_essential, energy_rating_stars, iot_node_id, last_updated
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            seed_devices,
        )

        devices = conn.execute("SELECT * FROM devices ORDER BY id").fetchall()
        rng = random.Random(42)

        records = []
        for days_ago in range(29, -1, -1):
            day_dt = now - timedelta(days=days_ago)
            date_str = day_dt.strftime("%Y-%m-%d")
            efficiency_wave = 1.0 + 0.08 * math.sin(days_ago / 4.0)
            is_weekend = day_dt.weekday() >= 5
            weekend_factor = 1.12 if is_weekend else 1.0

            for dev in devices:
                dev_id = dev["id"]
                watts = dev["rated_watts"]
                max_h = dev["max_expected_hours"]

                if days_ago == 0:
                    hours = dev["runtime_hours_today"]
                    kwh = round((watts / 1000.0) * hours, 3)
                    excess_hours = max(0.0, hours - max_h)
                    wasted = round((watts / 1000.0) * excess_hours, 3)
                    if dev["status"] == "OFF" and dev["standby_watts"] > 0:
                        standby_hours = max(0.0, 24.0 - hours)
                        standby_kwh = round((dev["standby_watts"] / 1000.0) * standby_hours, 3)
                        kwh = round(kwh + standby_kwh, 3)
                        wasted = round(wasted + standby_kwh, 3)
                    active_watts = watts if dev["status"] == "ON" else dev["standby_watts"]
                else:
                    base_ratio = 0.85 if dev["category"] != "Refrigerators" else 1.0
                    jitter = rng.uniform(0.75, 1.35) if dev["is_essential"] == 0 else rng.uniform(0.95, 1.03)
                    hours = min(24.0, round(max_h * base_ratio * jitter * efficiency_wave * weekend_factor, 2))
                    kwh = round((watts / 1000.0) * hours, 3)
                    excess_hours = max(0.0, hours - max_h)
                    standby_kwh = 0.0
                    if dev["standby_watts"] > 0:
                        standby_kwh = round((dev["standby_watts"] / 1000.0) * max(0.0, 24.0 - hours) * 0.65, 3)
                        kwh = round(kwh + standby_kwh, 3)
                    wasted = round((watts / 1000.0) * excess_hours + standby_kwh, 3)
                    active_watts = watts

                record_ts = day_dt.replace(hour=12, minute=0, second=0).isoformat(timespec="seconds")
                records.append((dev_id, record_ts, date_str, kwh, wasted, active_watts, "simulator"))

        conn.executemany(
            """
            INSERT INTO consumption_records (
                device_id, timestamp, date_str, kwh, wasted_kwh, power_watts, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            records,
        )

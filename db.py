"""SQLite database layer, leave day calculation, and balance computation."""

from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Iterator

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "leave_manager.db"

LEAVE_TYPES = {
    "annual": {"key": "annual", "code": "AL", "label": "年假", "en": "Annual Leave", "has_quota": True},
    "sick": {"key": "sick", "code": "SL", "label": "病假", "en": "Sick Leave", "has_quota": True},
    "special": {"key": "special", "code": "SPL", "label": "特別假", "en": "Special Leave", "has_quota": False},
}

LEAVE_CODE_TO_TYPE = {meta["code"]: key for key, meta in LEAVE_TYPES.items()}
QUOTA_LEAVE_TYPES = {key for key, meta in LEAVE_TYPES.items() if meta["has_quota"]}

VALID_SESSIONS = {"full", "am", "pm"}

LEGACY_DEFAULT_SUBJECT_TEMPLATE = (
    "{trigger_tag} {leave_type_label}申請 - {employee_name} ({start_date} 至 {end_date}, {days}天)"
)
LEGACY_DEFAULT_BODY_TEMPLATE = (
    "Dear HR / Holiday Team,\n\n"
    "本人欲申請以下假期，請查收及批核：\n\n"
    "申請人：{employee_name} {employee_id_part}\n"
    "部門：{department}\n"
    "假別：{leave_type_label} ({leave_type_en})\n"
    "日期：{date_range_text}\n"
    "總天數：{days} 天\n"
    "原因 / 備註：{reason}\n"
    "參考剩餘餘額（含本次申請）：{remaining_after} 天\n\n"
    "謝謝！\n"
    "{employee_name}"
)

DEFAULT_EMAIL_SUBJECT_TEMPLATE = "{employee_name} {leave_type_code}"
DEFAULT_EMAIL_BODY_TEMPLATE = "{leave_dates_lines}"

DEFAULT_SETTINGS: dict[str, str] = {
    "employee_name": "",
    "employee_id": "",
    "department": "",
    "company_email": "",
    "hr_holiday_email": "holiday@company.com",
    "manager_email": "",
    "trigger_tag": "[LEAVE-AUTO]",
    "email_subject_template": DEFAULT_EMAIL_SUBJECT_TEMPLATE,
    "email_body_template": DEFAULT_EMAIL_BODY_TEMPLATE,
    "default_annual_entitlement": "20",
    "smtp_host": "smtp.gmail.com",
    "smtp_port": "587",
    "smtp_security": "starttls",  # starttls | ssl | none
    "smtp_username": "",
    "smtp_password": "",
    "smtp_from_email": "",
    "smtp_from_name": "Leave Manager",
}

PRESET_HOLIDAYS: dict[str, list[tuple[str, str]]] = {
    "HK_2026": [
        ("2026-01-01", "元旦 (香港)"),
        ("2026-02-17", "農曆年初一 (香港)"),
        ("2026-02-18", "農曆年初二 (香港)"),
        ("2026-02-19", "農曆年初三 (香港)"),
        ("2026-04-03", "耶穌受難節 (香港)"),
        ("2026-04-04", "耶穌受難節翌日 (香港)"),
        ("2026-04-06", "清明節翌日 (香港)"),
        ("2026-04-07", "復活節星期一翌日 (香港)"),
        ("2026-05-01", "勞動節 (香港)"),
        ("2026-05-25", "佛誕翌日 (香港)"),
        ("2026-06-19", "端午節 (香港)"),
        ("2026-07-01", "香港特別行政區成立紀念日"),
        ("2026-09-26", "中秋節翌日 (香港)"),
        ("2026-10-01", "國慶日 (香港)"),
        ("2026-10-19", "重陽節翌日 (香港)"),
        ("2026-12-25", "聖誕節 (香港)"),
        ("2026-12-26", "聖誕節後第一個周日 (香港)"),
    ],
    "HK_2027": [
        ("2027-01-01", "元旦 (香港)"),
        ("2027-02-06", "農曆年初一 (香港)"),
        ("2027-02-08", "農曆年初三 (香港)"),
        ("2027-02-09", "農曆年初四 (香港)"),
        ("2027-03-26", "耶穌受難節 (香港)"),
        ("2027-03-27", "耶穌受難節翌日 (香港)"),
        ("2027-03-29", "復活節星期一 (香港)"),
        ("2027-04-05", "清明節 (香港)"),
        ("2027-05-01", "勞動節 (香港)"),
        ("2027-05-13", "佛誕 (香港)"),
        ("2027-06-09", "端午節 (香港)"),
        ("2027-07-01", "香港特別行政區成立紀念日"),
        ("2027-09-16", "中秋節翌日 (香港)"),
        ("2027-10-01", "國慶日 (香港)"),
        ("2027-10-08", "重陽節 (香港)"),
        ("2027-12-25", "聖誕節 (香港)"),
        ("2027-12-27", "聖誕節後第一個周日 (香港)"),
    ],
    "TW_2026": [
        ("2026-01-01", "中華民國開國紀念日 (台灣)"),
        ("2026-02-16", "農曆除夕 (台灣)"),
        ("2026-02-17", "春節初一 (台灣)"),
        ("2026-02-18", "春節初二 (台灣)"),
        ("2026-02-19", "春節初三 (台灣)"),
        ("2026-02-20", "春節補假 (台灣)"),
        ("2026-02-27", "和平紀念日補假 (台灣)"),
        ("2026-04-03", "兒童節補假 (台灣)"),
        ("2026-04-06", "清明節補假 (台灣)"),
        ("2026-05-01", "勞動節 (台灣)"),
        ("2026-06-19", "端午節 (台灣)"),
        ("2026-09-25", "中秋節 (台灣)"),
        ("2026-10-09", "國慶日補假 (台灣)"),
    ],
    "TW_2027": [
        ("2027-01-01", "中華民國開國紀念日 (台灣)"),
        ("2027-02-05", "農曆除夕 (台灣)"),
        ("2027-02-06", "春節初一 (台灣)"),
        ("2027-02-07", "春節初二 (台灣)"),
        ("2027-02-08", "春節初三 (台灣)"),
        ("2027-02-09", "春節補假 (台灣)"),
        ("2027-02-10", "春節補假 (台灣)"),
        ("2027-03-01", "和平紀念日補假 (台灣)"),
        ("2027-04-05", "清明節 / 兒童節補假 (台灣)"),
        ("2027-05-01", "勞動節 (台灣)"),
        ("2027-06-09", "端午節 (台灣)"),
        ("2027-09-15", "中秋節 (台灣)"),
        ("2027-10-11", "國慶日補假 (台灣)"),
    ],
}

DEFAULT_QUOTAS = {
    "annual": (20.0, 0.0),
    "sick": (12.0, 0.0),
}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


class Database:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS quotas (
                    year INTEGER NOT NULL,
                    leave_type TEXT NOT NULL,
                    entitlement REAL NOT NULL DEFAULT 0,
                    carry_over REAL NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (year, leave_type)
                );

                CREATE TABLE IF NOT EXISTS holidays (
                    date TEXT PRIMARY KEY,
                    name TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS leave_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    leave_type TEXT NOT NULL,
                    special_subtype TEXT NOT NULL DEFAULT '',
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    start_session TEXT NOT NULL DEFAULT 'full',
                    end_session TEXT NOT NULL DEFAULT 'full',
                    days REAL NOT NULL,
                    year INTEGER NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'approved',
                    email_sent INTEGER NOT NULL DEFAULT 0,
                    email_sent_at TEXT,
                    email_subject TEXT NOT NULL DEFAULT '',
                    email_body TEXT NOT NULL DEFAULT '',
                    email_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_leave_year ON leave_requests(year);
                CREATE INDEX IF NOT EXISTS idx_leave_type ON leave_requests(leave_type);
                CREATE INDEX IF NOT EXISTS idx_leave_start ON leave_requests(start_date);
                """
            )

            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )

            # Migrate unmodified legacy default templates to the concise AL/SL/SPL format
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'email_subject_template' AND value = ?",
                (DEFAULT_EMAIL_SUBJECT_TEMPLATE, LEGACY_DEFAULT_SUBJECT_TEMPLATE),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'email_body_template' AND value = ?",
                (DEFAULT_EMAIL_BODY_TEMPLATE, LEGACY_DEFAULT_BODY_TEMPLATE),
            )

            # One-time migration: upgrade unmodified legacy 14-day annual default to 20 days
            migrated_row = conn.execute(
                "SELECT value FROM settings WHERE key = '_migrated_annual_default_20'"
            ).fetchone()
            if not migrated_row:
                conn.execute(
                    """
                    UPDATE quotas
                    SET entitlement = 20.0
                    WHERE leave_type = 'annual' AND entitlement = 14.0 AND carry_over = 0.0 AND note = ''
                    """
                )
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES ('_migrated_annual_default_20', '1')"
                )

            # No status workflow: remove legacy cancelled/rejected rows and keep all remaining rows active
            conn.execute("DELETE FROM leave_requests WHERE status IN ('cancelled', 'rejected')")
            conn.execute("UPDATE leave_requests SET status = 'approved' WHERE status != 'approved'")

            current_year = dt.date.today().year
            self._ensure_year_quotas_conn(conn, current_year)

    def _get_default_annual_entitlement_conn(self, conn: sqlite3.Connection) -> float:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'default_annual_entitlement'"
        ).fetchone()
        if row:
            try:
                val = float(row["value"])
                if val >= 0:
                    return val
            except (TypeError, ValueError):
                pass
        return DEFAULT_QUOTAS["annual"][0]

    def _ensure_year_quotas_conn(self, conn: sqlite3.Connection, year: int) -> None:
        annual_default = self._get_default_annual_entitlement_conn(conn)
        for leave_type, (entitlement, carry_over) in DEFAULT_QUOTAS.items():
            ent = annual_default if leave_type == "annual" else entitlement
            conn.execute(
                """
                INSERT OR IGNORE INTO quotas (year, leave_type, entitlement, carry_over, note)
                VALUES (?, ?, ?, ?, '')
                """,
                (year, leave_type, ent, carry_over),
            )

    # ---------------- Settings ----------------

    def get_settings(self, mask_password: bool = False) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        data = dict(DEFAULT_SETTINGS)
        for row in rows:
            if row["key"] in DEFAULT_SETTINGS:
                data[row["key"]] = row["value"]
        has_password = bool(data.get("smtp_password"))
        if mask_password:
            data["smtp_password"] = ""
            data["smtp_password_set"] = has_password
        return data

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as conn:
            for key in DEFAULT_SETTINGS:
                if key not in payload:
                    continue
                if key == "smtp_password":
                    # Only overwrite password if explicitly provided or cleared
                    if payload.get("clear_smtp_password"):
                        conn.execute(
                            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                            (key, ""),
                        )
                    elif payload[key]:
                        conn.execute(
                            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                            (key, str(payload[key])),
                        )
                    continue
                if key == "default_annual_entitlement":
                    val = float(payload[key])
                    if val < 0:
                        raise ValueError("預設年假額度不能為負數")
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        (key, f"{val:g}"),
                    )
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (key, str(payload[key]) if payload[key] is not None else ""),
                )
        return self.get_settings(mask_password=True)

    # ---------------- Holidays ----------------

    def list_holidays(self, year: int | None = None) -> list[dict[str, str]]:
        with self.connect() as conn:
            if year is not None:
                rows = conn.execute(
                    "SELECT date, name FROM holidays WHERE date LIKE ? ORDER BY date ASC",
                    (f"{year:04d}-%",),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT date, name FROM holidays ORDER BY date ASC"
                ).fetchall()
        return [{"date": r["date"], "name": r["name"]} for r in rows]

    def upsert_holiday(self, date_str: str, name: str) -> dict[str, str]:
        parsed = dt.date.fromisoformat(date_str)
        norm_date = parsed.isoformat()
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("假期名稱不能為空")
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO holidays (date, name) VALUES (?, ?)",
                (norm_date, clean_name),
            )
        return {"date": norm_date, "name": clean_name}

    def delete_holiday(self, date_str: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM holidays WHERE date = ?", (date_str,))
            return cur.rowcount > 0

    def import_preset_holidays(self, preset_key: str) -> int:
        if preset_key not in PRESET_HOLIDAYS:
            raise ValueError(f"未知的公眾假期預設：{preset_key}")
        entries = PRESET_HOLIDAYS[preset_key]
        with self.connect() as conn:
            for date_str, name in entries:
                conn.execute(
                    "INSERT OR REPLACE INTO holidays (date, name) VALUES (?, ?)",
                    (date_str, name),
                )
        return len(entries)

    # ---------------- Working Day Calculation ----------------

    def calculate_leave_days(
        self,
        start_date_str: str,
        end_date_str: str,
        start_session: str = "full",
        end_session: str = "full",
    ) -> dict[str, Any]:
        start_date = dt.date.fromisoformat(start_date_str)
        end_date = dt.date.fromisoformat(end_date_str)
        if end_date < start_date:
            raise ValueError("結束日期不能早於開始日期")
        if start_session not in VALID_SESSIONS or end_session not in VALID_SESSIONS:
            raise ValueError("時段選項必須為 full、am 或 pm")

        holidays_map = {h["date"]: h["name"] for h in self.list_holidays()}

        working_dates: list[str] = []
        weekend_dates: list[str] = []
        holiday_dates: list[dict[str, str]] = []

        cur = start_date
        while cur <= end_date:
            iso = cur.isoformat()
            if cur.weekday() >= 5:
                weekend_dates.append(iso)
            elif iso in holidays_map:
                holiday_dates.append({"date": iso, "name": holidays_map[iso]})
            else:
                working_dates.append(iso)
            cur += dt.timedelta(days=1)

        total_days = 0.0
        if start_date == end_date:
            if working_dates:
                total_days = 1.0 if start_session == "full" else 0.5
        else:
            start_iso = start_date.isoformat()
            end_iso = end_date.isoformat()
            for day_iso in working_dates:
                if day_iso == start_iso and start_session == "pm":
                    total_days += 0.5
                elif day_iso == end_iso and end_session == "am":
                    total_days += 0.5
                else:
                    total_days += 1.0

        return {
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "start_session": start_session,
            "end_session": end_session if start_date != end_date else start_session,
            "days": round(total_days, 2),
            "working_days_count": len(working_dates),
            "working_dates": working_dates,
            "weekend_dates": weekend_dates,
            "holiday_dates": holiday_dates,
        }

    # ---------------- Quotas & Balances ----------------

    def get_quotas(self, year: int) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            self._ensure_year_quotas_conn(conn, year)
            rows = conn.execute(
                "SELECT year, leave_type, entitlement, carry_over, note FROM quotas WHERE year = ?",
                (year,),
            ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["leave_type"] not in QUOTA_LEAVE_TYPES:
                continue
            result[row["leave_type"]] = {
                "year": row["year"],
                "leave_type": row["leave_type"],
                "entitlement": float(row["entitlement"]),
                "carry_over": float(row["carry_over"]),
                "note": row["note"],
            }
        return result

    def update_quotas(self, year: int, quotas_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            self._ensure_year_quotas_conn(conn, year)
            for leave_type, values in quotas_payload.items():
                if leave_type not in QUOTA_LEAVE_TYPES:
                    continue
                entitlement = float(values.get("entitlement", 0))
                carry_over = float(values.get("carry_over", 0))
                note = str(values.get("note", ""))
                if entitlement < 0:
                    raise ValueError("年度額度不能為負數")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO quotas (year, leave_type, entitlement, carry_over, note)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (year, leave_type, entitlement, carry_over, note),
                )
        return self.get_quotas(year)

    def get_default_annual_entitlement(self) -> float:
        with self.connect() as conn:
            return self._get_default_annual_entitlement_conn(conn)

    def get_balances(self, year: int) -> dict[str, Any]:
        quotas = self.get_quotas(year)
        default_annual = self.get_default_annual_entitlement()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT leave_type, COALESCE(SUM(days), 0) AS total_days, COUNT(*) AS cnt
                FROM leave_requests
                WHERE year = ?
                GROUP BY leave_type
                """,
                (year,),
            ).fetchall()

        usage: dict[str, float] = {lt: 0.0 for lt in LEAVE_TYPES}
        counts: dict[str, int] = {lt: 0 for lt in LEAVE_TYPES}
        for row in rows:
            lt = row["leave_type"]
            if lt in usage:
                usage[lt] = round(float(row["total_days"]), 2)
                counts[lt] = int(row["cnt"])

        summary: dict[str, Any] = {}
        for lt, meta in LEAVE_TYPES.items():
            used_total = usage[lt]
            if meta["has_quota"]:
                q = quotas[lt]
                total_quota = round(q["entitlement"] + q["carry_over"], 2)
                remaining = round(total_quota - used_total, 2)
                summary[lt] = {
                    "leave_type": lt,
                    "code": meta["code"],
                    "label": meta["label"],
                    "en": meta["en"],
                    "has_quota": True,
                    "entitlement": q["entitlement"],
                    "carry_over": q["carry_over"],
                    "note": q["note"],
                    "total_quota": total_quota,
                    "approved": used_total,
                    "used_total": used_total,
                    "remaining": remaining,
                    "active_requests": counts[lt],
                }
            else:
                summary[lt] = {
                    "leave_type": lt,
                    "code": meta["code"],
                    "label": meta["label"],
                    "en": meta["en"],
                    "has_quota": False,
                    "entitlement": None,
                    "carry_over": None,
                    "note": "",
                    "total_quota": None,
                    "approved": used_total,
                    "used_total": used_total,
                    "remaining": None,
                    "active_requests": counts[lt],
                }

        today_iso = dt.date.today().isoformat()
        with self.connect() as conn:
            upcoming_rows = conn.execute(
                """
                SELECT * FROM leave_requests
                WHERE end_date >= ?
                ORDER BY start_date ASC
                LIMIT 8
                """,
                (today_iso,),
            ).fetchall()

        return {
            "year": year,
            "cycle_start": f"{year:04d}-01-01",
            "cycle_end": f"{year:04d}-12-31",
            "next_reset_date": f"{year + 1:04d}-01-01",
            "default_annual_entitlement": default_annual,
            "balances": summary,
            "upcoming": [dict(r) for r in upcoming_rows],
        }

    # ---------------- Leave Requests CRUD ----------------

    def list_leaves(
        self,
        year: int | None = None,
        leave_type: str | None = None,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if year is not None:
            clauses.append("year = ?")
            params.append(year)
        if leave_type and leave_type in LEAVE_TYPES:
            clauses.append("leave_type = ?")
            params.append(leave_type)
        if search:
            clauses.append("(reason LIKE ? OR special_subtype LIKE ? OR start_date LIKE ? OR end_date LIKE ?)")
            term = f"%{search.strip()}%"
            params.extend([term, term, term, term])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM leave_requests {where} ORDER BY start_date DESC, id DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_leave(self, leave_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM leave_requests WHERE id = ?", (leave_id,)
            ).fetchone()
        return dict(row) if row else None

    def create_leave(self, data: dict[str, Any]) -> dict[str, Any]:
        leave_type = str(data.get("leave_type", ""))
        if leave_type not in LEAVE_TYPES:
            raise ValueError("無效的假別，必須為 annual、sick 或 special")

        start_date = str(data.get("start_date", ""))
        end_date = str(data.get("end_date", ""))
        start_session = str(data.get("start_session", "full"))
        end_session = str(data.get("end_session", "full"))

        calc = self.calculate_leave_days(start_date, end_date, start_session, end_session)
        days = float(data["days"]) if data.get("days") is not None else calc["days"]
        if days <= 0:
            raise ValueError("請假天數必須大於 0（所選日期可能全為週末或公眾假期）")

        status = "approved"

        year = int(dt.date.fromisoformat(calc["start_date"]).year)
        now = utc_now_iso()

        with self.connect() as conn:
            self._ensure_year_quotas_conn(conn, year)
            cur = conn.execute(
                """
                INSERT INTO leave_requests (
                    leave_type, special_subtype, start_date, end_date,
                    start_session, end_session, days, year, reason, status,
                    email_sent, email_sent_at, email_subject, email_body, email_error,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    leave_type,
                    str(data.get("special_subtype", "")).strip(),
                    calc["start_date"],
                    calc["end_date"],
                    calc["start_session"],
                    calc["end_session"],
                    round(days, 2),
                    year,
                    str(data.get("reason", "")).strip(),
                    status,
                    1 if data.get("email_sent") else 0,
                    data.get("email_sent_at"),
                    str(data.get("email_subject", "")),
                    str(data.get("email_body", "")),
                    str(data.get("email_error", "")),
                    now,
                    now,
                ),
            )
            leave_id = cur.lastrowid
        return self.get_leave(int(leave_id))  # type: ignore[return-value]

    def update_leave(self, leave_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_leave(leave_id)
        if not existing:
            return None

        leave_type = str(data.get("leave_type", existing["leave_type"]))
        if leave_type not in LEAVE_TYPES:
            raise ValueError("無效的假別")

        status = "approved"

        start_date = str(data.get("start_date", existing["start_date"]))
        end_date = str(data.get("end_date", existing["end_date"]))
        start_session = str(data.get("start_session", existing["start_session"]))
        end_session = str(data.get("end_session", existing["end_session"]))

        recalc_fields = {"start_date", "end_date", "start_session", "end_session"}
        if any(k in data for k in recalc_fields):
            calc = self.calculate_leave_days(start_date, end_date, start_session, end_session)
            days = float(data["days"]) if data.get("days") is not None else calc["days"]
            if days <= 0:
                raise ValueError("請假天數必須大於 0")
            start_date = calc["start_date"]
            end_date = calc["end_date"]
            start_session = calc["start_session"]
            end_session = calc["end_session"]
        else:
            days = float(data["days"]) if data.get("days") is not None else float(existing["days"])

        year = int(dt.date.fromisoformat(start_date).year)
        now = utc_now_iso()

        with self.connect() as conn:
            self._ensure_year_quotas_conn(conn, year)
            conn.execute(
                """
                UPDATE leave_requests
                SET leave_type = ?, special_subtype = ?, start_date = ?, end_date = ?,
                    start_session = ?, end_session = ?, days = ?, year = ?, reason = ?,
                    status = ?, email_sent = ?, email_sent_at = ?, email_subject = ?,
                    email_body = ?, email_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    leave_type,
                    str(data.get("special_subtype", existing["special_subtype"])).strip(),
                    start_date,
                    end_date,
                    start_session,
                    end_session,
                    round(days, 2),
                    year,
                    str(data.get("reason", existing["reason"])).strip(),
                    status,
                    1 if data.get("email_sent", existing["email_sent"]) else 0,
                    data.get("email_sent_at", existing["email_sent_at"]),
                    str(data.get("email_subject", existing["email_subject"])),
                    str(data.get("email_body", existing["email_body"])),
                    str(data.get("email_error", existing["email_error"])),
                    now,
                    leave_id,
                ),
            )
        return self.get_leave(leave_id)

    def delete_leave(self, leave_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM leave_requests WHERE id = ?", (leave_id,))
            return cur.rowcount > 0

    def delete_leaves(self, leave_ids: list[int]) -> int:
        clean_ids = sorted({int(x) for x in leave_ids})
        if not clean_ids:
            return 0
        placeholders = ",".join("?" for _ in clean_ids)
        with self.connect() as conn:
            cur = conn.execute(
                f"DELETE FROM leave_requests WHERE id IN ({placeholders})",
                clean_ids,
            )
            return int(cur.rowcount)

    # ---------------- Export / Backup ----------------

    def export_backup_json(self) -> dict[str, Any]:
        settings = self.get_settings(mask_password=True)
        with self.connect() as conn:
            quotas = [dict(r) for r in conn.execute("SELECT * FROM quotas ORDER BY year, leave_type").fetchall()]
            holidays = [dict(r) for r in conn.execute("SELECT * FROM holidays ORDER BY date").fetchall()]
            leaves = [dict(r) for r in conn.execute("SELECT * FROM leave_requests ORDER BY id").fetchall()]
        return {
            "exported_at": utc_now_iso(),
            "version": 1,
            "settings": settings,
            "quotas": quotas,
            "holidays": holidays,
            "leave_requests": leaves,
        }

    def import_backup_json(self, backup: dict[str, Any]) -> dict[str, int]:
        counts = {"quotas": 0, "holidays": 0, "leave_requests": 0}
        with self.connect() as conn:
            for q in backup.get("quotas", []):
                if q.get("leave_type") in QUOTA_LEAVE_TYPES:
                    conn.execute(
                        "INSERT OR REPLACE INTO quotas (year, leave_type, entitlement, carry_over, note) VALUES (?, ?, ?, ?, ?)",
                        (
                            int(q["year"]),
                            q["leave_type"],
                            float(q.get("entitlement", 0)),
                            float(q.get("carry_over", 0)),
                            str(q.get("note", "")),
                        ),
                    )
                    counts["quotas"] += 1

            for h in backup.get("holidays", []):
                if h.get("date") and h.get("name"):
                    conn.execute(
                        "INSERT OR REPLACE INTO holidays (date, name) VALUES (?, ?)",
                        (str(h["date"]), str(h["name"])),
                    )
                    counts["holidays"] += 1

            for lv in backup.get("leave_requests", []):
                if lv.get("leave_type") not in LEAVE_TYPES:
                    continue
                if str(lv.get("status", "approved")) in ("cancelled", "rejected"):
                    continue
                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO leave_requests (
                        leave_type, special_subtype, start_date, end_date,
                        start_session, end_session, days, year, reason, status,
                        email_sent, email_sent_at, email_subject, email_body, email_error,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lv["leave_type"],
                        str(lv.get("special_subtype", "")),
                        str(lv["start_date"]),
                        str(lv["end_date"]),
                        str(lv.get("start_session", "full")),
                        str(lv.get("end_session", "full")),
                        float(lv["days"]),
                        int(lv.get("year", dt.date.fromisoformat(lv["start_date"]).year)),
                        str(lv.get("reason", "")),
                        "approved",
                        1 if lv.get("email_sent") else 0,
                        lv.get("email_sent_at"),
                        str(lv.get("email_subject", "")),
                        str(lv.get("email_body", "")),
                        str(lv.get("email_error", "")),
                        str(lv.get("created_at", now)),
                        str(lv.get("updated_at", now)),
                    ),
                )
                counts["leave_requests"] += 1
        return counts

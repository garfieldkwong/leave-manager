"""Automated unit and HTTP API integration tests for Leave Manager Web App."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib import error as urlerror
from urllib import request as urlrequest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_server
from db import (
    DEFAULT_EMAIL_BODY_TEMPLATE,
    DEFAULT_EMAIL_SUBJECT_TEMPLATE,
    Database,
    LEGACY_DEFAULT_BODY_TEMPLATE,
    LEGACY_DEFAULT_SUBJECT_TEMPLATE,
)
from mailer import build_eml_bytes, render_leave_email
from query_sync import apply_query_sync, parse_company_query_report, plan_query_sync


class LeaveCalculationAndBalanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_single_day_full_and_half_sessions(self) -> None:
        # 2026-12-03 is Thursday
        c_full = self.db.calculate_leave_days("2026-12-03", "2026-12-03", "full", "full")
        c_am = self.db.calculate_leave_days("2026-12-03", "2026-12-03", "am", "am")
        c_pm = self.db.calculate_leave_days("2026-12-03", "2026-12-03", "pm", "pm")
        self.assertEqual(c_full["days"], 1.0)
        self.assertEqual(c_am["days"], 0.5)
        self.assertEqual(c_pm["days"], 0.5)

    def test_multi_day_excludes_weekends_and_public_holidays_with_half_days(self) -> None:
        # 2026-12-04 (Fri) PM -> 2026-12-08 (Tue) AM
        # Weekends: Dec 5 (Sat), Dec 6 (Sun)
        # Add public holiday on Dec 7 (Mon)
        self.db.upsert_holiday("2026-12-07", "測試公眾假期")
        calc = self.db.calculate_leave_days("2026-12-04", "2026-12-08", "pm", "am")
        # Fri PM (0.5) + Tue AM (0.5) = 1.0
        self.assertEqual(calc["days"], 1.0)
        self.assertEqual(calc["weekend_dates"], ["2026-12-05", "2026-12-06"])
        self.assertEqual(len(calc["holiday_dates"]), 1)
        self.assertEqual(calc["holiday_dates"][0]["date"], "2026-12-07")

    def test_weekend_only_cannot_be_created(self) -> None:
        # 2026-12-05 (Sat) to 2026-12-06 (Sun)
        calc = self.db.calculate_leave_days("2026-12-05", "2026-12-06")
        self.assertEqual(calc["days"], 0.0)
        with self.assertRaises(ValueError):
            self.db.create_leave(
                {
                    "leave_type": "annual",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-06",
                }
            )

    def test_balance_tracks_applied_and_restores_on_delete(self) -> None:
        self.db.update_quotas(
            2026,
            {
                "annual": {"entitlement": 15, "carry_over": 2, "note": "含結轉"},
                "sick": {"entitlement": 10, "carry_over": 0, "note": ""},
            },
        )
        # Create 2.5 days annual (Mon Dec 7 full, Tue Dec 8 full, Wed Dec 9 AM)
        lv1 = self.db.create_leave(
            {
                "leave_type": "annual",
                "start_date": "2026-12-07",
                "end_date": "2026-12-09",
                "start_session": "full",
                "end_session": "am",
            }
        )
        self.assertEqual(lv1["days"], 2.5)

        bal = self.db.get_balances(2026)["balances"]["annual"]
        self.assertTrue(bal["has_quota"])
        self.assertEqual(bal["total_quota"], 17.0)
        self.assertEqual(bal["used_total"], 2.5)
        self.assertEqual(bal["remaining"], 14.5)

        # Delete lv1 -> balance restored to 17.0
        self.assertTrue(self.db.delete_leave(lv1["id"]))
        bal = self.db.get_balances(2026)["balances"]["annual"]
        self.assertEqual(bal["used_total"], 0.0)
        self.assertEqual(bal["remaining"], 17.0)

    def test_special_leave_has_no_balance_pure_tracking(self) -> None:
        quotas = self.db.get_quotas(2026)
        self.assertNotIn("special", quotas)

        self.db.create_leave(
            {
                "leave_type": "special",
                "start_date": "2026-04-23",
                "end_date": "2026-04-23",
            }
        )
        self.db.create_leave(
            {
                "leave_type": "special",
                "start_date": "2026-08-11",
                "end_date": "2026-08-11",
            }
        )
        spl = self.db.get_balances(2026)["balances"]["special"]
        self.assertFalse(spl["has_quota"])
        self.assertIsNone(spl["total_quota"])
        self.assertIsNone(spl["remaining"])
        self.assertEqual(spl["used_total"], 2.0)
        self.assertEqual(spl["active_requests"], 2)

    def test_legacy_status_cleanup_on_init(self) -> None:
        lv1 = self.db.create_leave(
            {"leave_type": "annual", "start_date": "2026-12-03", "end_date": "2026-12-03"}
        )
        lv2 = self.db.create_leave(
            {"leave_type": "annual", "start_date": "2026-12-04", "end_date": "2026-12-04"}
        )
        with self.db.connect() as conn:
            conn.execute("UPDATE leave_requests SET status = 'pending' WHERE id = ?", (lv1["id"],))
            conn.execute("UPDATE leave_requests SET status = 'cancelled' WHERE id = ?", (lv2["id"],))
        self.db.init_db()
        self.assertIsNotNone(self.db.get_leave(lv1["id"]))
        self.assertIsNone(self.db.get_leave(lv2["id"]))

    def test_email_rendering_and_eml_generation(self) -> None:
        settings = self.db.update_settings(
            {
                "employee_name": "Alex",
                "company_email": "alex@company.com",
                "hr_holiday_email": "holiday@company.com",
            }
        )
        # Whole-day AL: no AM/PM in body
        rendered_full = render_leave_email(
            settings,
            {
                "leave_type": "annual",
                "start_date": "2026-02-09",
                "end_date": "2026-02-09",
                "start_session": "full",
                "end_session": "full",
                "days": 1.0,
            },
        )
        self.assertEqual(rendered_full["subject"], "Alex AL")
        self.assertEqual(rendered_full["body"], "2026-02-09")
        self.assertEqual(rendered_full["to"], "alex@company.com")

        # Half-day SL AM
        rendered_am = render_leave_email(
            settings,
            {
                "leave_type": "sick",
                "start_date": "2026-02-13",
                "end_date": "2026-02-13",
                "start_session": "am",
                "end_session": "am",
                "days": 0.5,
            },
        )
        self.assertEqual(rendered_am["subject"], "Alex SL")
        self.assertEqual(rendered_am["body"], "2026-02-13 AM")

        # Multi-day SPL with half-day start and excluded weekend
        rendered_spl = render_leave_email(
            settings,
            {
                "leave_type": "special",
                "special_subtype": "婚假",
                "start_date": "2026-12-10",
                "end_date": "2026-12-11",
                "start_session": "pm",
                "end_session": "full",
                "days": 1.5,
            },
            working_dates=["2026-12-10", "2026-12-11"],
        )
        self.assertEqual(rendered_spl["subject"], "Alex SPL")
        self.assertEqual(rendered_spl["body"], "2026-12-10 PM\n2026-12-11")

        eml = build_eml_bytes(
            to_email="holiday@company.com",
            subject=rendered_spl["subject"],
            body=rendered_spl["body"],
            from_email="alex@company.com",
            from_name="Alex",
        )
        self.assertIn(b"To: holiday@company.com", eml)
        self.assertIn(b"Subject: Alex SPL", eml)

    def test_legacy_default_template_migration_preserves_custom_templates(self) -> None:
        # Simulate an existing DB that still has the old unmodified defaults
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'email_subject_template'",
                (LEGACY_DEFAULT_SUBJECT_TEMPLATE,),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'email_body_template'",
                (LEGACY_DEFAULT_BODY_TEMPLATE,),
            )

        # Re-initializing DB should migrate unmodified legacy defaults
        self.db.init_db()
        migrated = self.db.get_settings()
        self.assertEqual(migrated["email_subject_template"], DEFAULT_EMAIL_SUBJECT_TEMPLATE)
        self.assertEqual(migrated["email_body_template"], DEFAULT_EMAIL_BODY_TEMPLATE)

        # Custom templates must NOT be overwritten on re-init
        self.db.update_settings({"email_subject_template": "{trigger_tag} {employee_name} {leave_type_code}"})
        self.db.init_db()
        custom = self.db.get_settings()
        self.assertEqual(custom["email_subject_template"], "{trigger_tag} {employee_name} {leave_type_code}")

    def test_annual_leave_default_20_jan1_reset_and_adjustable(self) -> None:
        dash_2026 = self.db.get_balances(2026)
        self.assertEqual(dash_2026["cycle_start"], "2026-01-01")
        self.assertEqual(dash_2026["cycle_end"], "2026-12-31")
        self.assertEqual(dash_2026["next_reset_date"], "2027-01-01")
        self.assertEqual(dash_2026["default_annual_entitlement"], 20.0)
        self.assertEqual(dash_2026["balances"]["annual"]["entitlement"], 20.0)
        self.assertEqual(dash_2026["balances"]["annual"]["remaining"], 20.0)

        # Update default annual entitlement to 22 for future new years
        self.db.update_settings({"default_annual_entitlement": "22"})
        # Existing 2026 stays at 20 unless explicitly adjusted
        self.assertEqual(self.db.get_quotas(2026)["annual"]["entitlement"], 20.0)
        # Newly initialized 2028 resets on Jan 1 with the updated default (22)
        dash_2028 = self.db.get_balances(2028)
        self.assertEqual(dash_2028["balances"]["annual"]["entitlement"], 22.0)
        self.assertEqual(dash_2028["balances"]["annual"]["remaining"], 22.0)

        # Legacy 14-day one-time migration upgrades unmodified 14 -> 20,
        # and does not overwrite a user who intentionally sets 14 later.
        with self.db.connect() as conn:
            conn.execute("DELETE FROM settings WHERE key = '_migrated_annual_default_20'")
            conn.execute(
                "UPDATE quotas SET entitlement = 14.0, carry_over = 0.0, note = '' WHERE year = 2026 AND leave_type = 'annual'"
            )
        self.db.init_db()
        self.assertEqual(self.db.get_quotas(2026)["annual"]["entitlement"], 20.0)

        # User intentionally adjusts 2026 to 14 -> must stay 14 across restarts
        self.db.update_quotas(2026, {"annual": {"entitlement": 14.0, "carry_over": 0.0, "note": ""}})
        self.db.init_db()
        self.assertEqual(self.db.get_quotas(2026)["annual"]["entitlement"], 14.0)


class CompanyQuerySyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "sync.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_parse_company_query_report_format(self) -> None:
        raw = """
User: Alex

Month: 2026-01 to 2026-12

AL Quantity: 2.5 Day(s)
SL Quantity: 1 Day(s)
SPL Quantity: 0.5 Day(s)

Leave Details:
2026-01-02 Alex AL
2026-02-09 Alex AL
2026-02-13 Alex AL AM
2026-03-10 Alex SL
2026-04-01 Alex SPL PM
"""
        parsed = parse_company_query_report(raw)
        self.assertEqual(parsed["user"], "Alex")
        self.assertEqual(parsed["month_from"], "2026-01")
        self.assertEqual(parsed["month_to"], "2026-12")
        self.assertEqual(parsed["range_start"], "2026-01-01")
        self.assertEqual(parsed["range_end"], "2026-12-31")
        self.assertEqual(len(parsed["entries"]), 5)
        self.assertEqual(parsed["calculated_quantities"], {"annual": 2.5, "sick": 1.0, "special": 0.5})
        self.assertTrue(all(q["matches"] for q in parsed["quantity_checks"].values()))
        self.assertEqual(parsed["unparsed_lines"], [])

    def test_parse_ignores_email_headers_and_company_disclaimer_footer(self) -> None:
        raw = """
From: holiday@company.com
Sent: Thursday, December 3, 2026 7:30 PM
To: alex@company.com
Subject: Re: Query

User: Alex

Month: 2026-01 to 2027-01

AL Quantity: 2.5 Day(s)
SL Quantity: 1 Day(s)
SPL Quantity: 1 Day(s)

Leave Details:
2026-01-05 Alex AL
2026-03-12 Alex AL AM
2026-05-18 Alex SL
2026-07-08 Alex SPL
2026-11-20 Alex AL

IMPORTANT NOTICE: This e-mail message is intended to be received only by persons entitled to receive the confidential information it may contain.
"""
        parsed = parse_company_query_report(raw)
        self.assertEqual(parsed["user"], "Alex")
        self.assertEqual(parsed["month_from"], "2026-01")
        self.assertEqual(parsed["month_to"], "2027-01")
        self.assertEqual(len(parsed["entries"]), 5)
        self.assertEqual(parsed["calculated_quantities"], {"annual": 2.5, "sick": 1.0, "special": 1.0})
        self.assertTrue(all(q["matches"] for q in parsed["quantity_checks"].values()))
        self.assertEqual(parsed["unparsed_lines"], [])
        self.assertEqual(parsed["warnings"], [])

    def test_merge_matches_existing_single_and_multiday_and_is_idempotent(self) -> None:
        # Existing single-day half leave
        lv_single = self.db.create_leave(
            {
                "leave_type": "annual",
                "start_date": "2026-02-13",
                "end_date": "2026-02-13",
                "start_session": "am",
                "end_session": "am",
                "reason": "看牙醫",
            }
        )
        # Existing multi-day leave (Mon 2026-02-09 to Tue 2026-02-10)
        lv_multi = self.db.create_leave(
            {
                "leave_type": "annual",
                "start_date": "2026-02-09",
                "end_date": "2026-02-10",
                "start_session": "full",
                "end_session": "full",
                "reason": "短途旅行",
            }
        )
        # Local-only leave in range (not in company report)
        lv_local = self.db.create_leave(
            {
                "leave_type": "sick",
                "start_date": "2026-05-05",
                "end_date": "2026-05-05",
                "reason": "本機記錄",
            }
        )

        report = """
User: Alex
Month: 2026-01 to 2026-06
AL Quantity: 3.5 Day(s)
SL Quantity: 0 Day(s)
SPL Quantity: 1 Day(s)
Leave Details:
2026-01-02 Alex AL
2026-02-09 Alex AL
2026-02-10 Alex AL
2026-02-13 Alex AL AM
2026-03-20 Alex SPL
"""
        res1 = apply_query_sync(self.db, report, mode="merge")
        self.assertEqual(res1["applied"]["inserted"], 2)  # 2026-01-02 AL + 2026-03-20 SPL
        self.assertEqual(res1["applied"]["unchanged"], 2)  # lv_single + lv_multi
        self.assertEqual(res1["applied"]["removed"], 0)

        # Verify reasons preserved
        self.assertEqual(self.db.get_leave(lv_single["id"])["reason"], "看牙醫")
        self.assertEqual(self.db.get_leave(lv_multi["id"])["reason"], "短途旅行")
        self.assertIsNotNone(self.db.get_leave(lv_local["id"]))

        # Verify balance: AL used = 3.5 (1 + 2 + 0.5), SPL used = 1.0, SL used = 1.0
        bal = self.db.get_balances(2026)["balances"]
        self.assertEqual(bal["annual"]["used_total"], 3.5)
        self.assertEqual(bal["special"]["used_total"], 1.0)
        self.assertEqual(bal["sick"]["used_total"], 1.0)

        # Idempotent second merge: 0 inserts, all unchanged
        res2 = apply_query_sync(self.db, report, mode="merge")
        self.assertEqual(res2["applied"]["inserted"], 0)
        self.assertEqual(res2["applied"]["unchanged"], 4)

    def test_replace_range_removes_unlisted_in_range_and_keeps_out_of_range(self) -> None:
        # Inside 2026-01..2026-06, NOT in report -> should be removed
        lv_in_range = self.db.create_leave(
            {
                "leave_type": "annual",
                "start_date": "2026-04-15",
                "end_date": "2026-04-15",
            }
        )
        # Outside range (2026-11) -> must be kept!
        lv_out_range = self.db.create_leave(
            {
                "leave_type": "annual",
                "start_date": "2026-11-10",
                "end_date": "2026-11-10",
            }
        )

        report = """
User: Alex
Month: 2026-01 to 2026-06
AL Quantity: 1 Day(s)
Leave Details:
2026-01-02 Alex AL
"""
        res = apply_query_sync(self.db, report, mode="replace_range")
        self.assertEqual(res["applied"]["inserted"], 1)
        self.assertEqual(res["applied"]["removed"], 1)
        self.assertIsNone(self.db.get_leave(lv_in_range["id"]))
        self.assertIsNotNone(self.db.get_leave(lv_out_range["id"]))


class HttpApiIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.server = create_server("127.0.0.1", 0, db_path=Path(self.tmp.name) / "api.db")
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None) -> tuple[int, bytes, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urlrequest.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with urlrequest.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urlerror.HTTPError as err:
            return err.code, err.read(), dict(err.headers)

    def test_full_end_to_end_workflow(self) -> None:
        # 1. Serve index.html
        status, raw, _ = self._req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("個人請假管理系統", raw.decode("utf-8"))

        # 2. Import HK 2026 holidays
        status, raw, _ = self._req("POST", "/api/holidays/import-preset", {"preset": "HK_2026"})
        self.assertEqual(status, 200)
        self.assertGreaterEqual(json.loads(raw)["imported"], 15)

        # 3. Configure settings
        status, raw, _ = self._req(
            "PUT",
            "/api/settings",
            {
                "employee_name": "Alex",
                "company_email": "alex@company.com",
                "hr_holiday_email": "holiday@company.com",
                "trigger_tag": "[LEAVE-999]",
                "smtp_host": "smtp.example.com",
                "smtp_port": "587",
                "smtp_username": "me@gmail.com",
                "smtp_password": "secret-app-password",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["settings"]["smtp_password_set"])
        # Password must be masked on API response
        self.assertEqual(json.loads(raw)["settings"]["smtp_password"], "")

        # 4. Calculate days spanning HK Christmas (2026-12-25 is holiday, 26 Sat, 27 Sun)
        status, raw, _ = self._req(
            "POST",
            "/api/calculate",
            {
                "leave_type": "annual",
                "start_date": "2026-12-24",
                "end_date": "2026-12-28",
                "start_session": "pm",
                "end_session": "full",
            },
        )
        self.assertEqual(status, 200)
        calc = json.loads(raw)
        # Dec 24 PM (0.5) + Dec 28 Full (1.0) = 1.5
        self.assertEqual(calc["days"], 1.5)
        self.assertEqual(calc["email_preview"]["subject"], "Alex AL")
        self.assertEqual(calc["email_preview"]["body"], "2026-12-24 PM\n2026-12-28")

        # 5a. If SMTP send fails, leave is NOT recorded
        with patch("app.send_smtp_email", side_effect=ValueError("SMTP 連線失敗")):
            status, raw, _ = self._req(
                "POST",
                "/api/leaves",
                {
                    "leave_type": "annual",
                    "start_date": "2026-12-24",
                    "end_date": "2026-12-28",
                    "start_session": "pm",
                    "end_session": "full",
                    "send_email": True,
                },
            )
            self.assertEqual(status, 400)
            self.assertIn("未建立請假記錄", json.loads(raw)["error"])
        status, raw, _ = self._req("GET", "/api/leaves?year=2026")
        self.assertEqual(len(json.loads(raw)["leaves"]), 0)

        # 5b. Create leave with mocked SMTP send -> recorded immediately as approved
        with patch("app.send_smtp_email") as mock_send:
            status, raw, _ = self._req(
                "POST",
                "/api/leaves",
                {
                    "leave_type": "annual",
                    "start_date": "2026-12-24",
                    "end_date": "2026-12-28",
                    "start_session": "pm",
                    "end_session": "full",
                    "reason": "聖誕連假",
                    "send_email": True,
                },
            )
            self.assertEqual(status, 201)
            created = json.loads(raw)
            self.assertTrue(created["email_sent"])
            self.assertEqual(created["leave"]["status"], "approved")
            self.assertEqual(created["leave"]["days"], 1.5)
            mock_send.assert_called_once()
            self.assertEqual(mock_send.call_args.kwargs["to_email"], "alex@company.com")
            self.assertEqual(mock_send.call_args.kwargs["subject"], "Alex AL")
            self.assertEqual(mock_send.call_args.kwargs["body"], "2026-12-24 PM\n2026-12-28")

        leave_id = created["leave"]["id"]

        # 6. Check dashboard balance reflects 1.5 used out of default 20.0
        status, raw, _ = self._req("GET", "/api/dashboard?year=2026")
        self.assertEqual(status, 200)
        dash = json.loads(raw)
        self.assertEqual(dash["cycle_start"], "2026-01-01")
        self.assertEqual(dash["next_reset_date"], "2027-01-01")
        bal = dash["balances"]["annual"]
        self.assertEqual(bal["used_total"], 1.5)
        self.assertEqual(bal["remaining"], 18.5)

        # 7. Download .eml and CSV export
        status, raw, _ = self._req("GET", f"/api/leaves/{leave_id}/eml")
        self.assertEqual(status, 200)
        self.assertIn(b"To: holiday@company.com", raw)

        status, raw, _ = self._req("GET", "/api/export/csv?year=2026")
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn("聖誕連假", raw.decode("utf-8-sig"))

        # 8. Export backup JSON
        status, raw, _ = self._req("GET", "/api/export/backup")
        self.assertEqual(status, 200)
        backup = json.loads(raw)
        self.assertEqual(len(backup["leave_requests"]), 1)

        # 9. Delete leave -> balance returns to 20.0
        status, _, _ = self._req("DELETE", f"/api/leaves/{leave_id}")
        self.assertEqual(status, 200)
        status, raw, _ = self._req("GET", "/api/dashboard?year=2026")
        self.assertEqual(json.loads(raw)["balances"]["annual"]["remaining"], 20.0)

        # 10. Company query report preview & apply via HTTP API
        query_report = (
            "User: Alex\n\n"
            "Month: 2026-01 to 2026-12\n\n"
            "AL Quantity: 2.5 Day(s)\n"
            "SL Quantity: 1 Day(s)\n"
            "SPL Quantity: 2 Day(s)\n\n"
            "Leave Details:\n"
            "2026-01-02 Alex AL\n"
            "2026-02-09 Alex AL\n"
            "2026-02-13 Alex AL AM\n"
            "2026-03-04 Alex SL\n"
            "2026-04-08 Alex SPL\n"
            "2026-04-09 Alex SPL\n"
        )
        status, raw, _ = self._req(
            "POST",
            "/api/import/query/preview",
            {"text": query_report, "mode": "merge"},
        )
        self.assertEqual(status, 200)
        preview = json.loads(raw)
        self.assertEqual(preview["summary"]["to_insert"], 6)
        self.assertTrue(preview["quantity_checks"]["annual"]["matches"])

        status, raw, _ = self._req(
            "POST",
            "/api/import/query/apply",
            {"text": query_report, "mode": "merge"},
        )
        self.assertEqual(status, 200)
        applied = json.loads(raw)
        self.assertEqual(applied["applied"]["inserted"], 6)

        status, raw, _ = self._req("GET", "/api/dashboard?year=2026")
        balances = json.loads(raw)["balances"]
        self.assertEqual(balances["annual"]["used_total"], 2.5)
        self.assertEqual(balances["sick"]["used_total"], 1.0)
        self.assertEqual(balances["special"]["used_total"], 2.0)
        self.assertFalse(balances["special"]["has_quota"])
        self.assertIsNone(balances["special"]["remaining"])

        # 11. Calculate SPL returns has_quota=False and cumulative used_after
        status, raw, _ = self._req(
            "POST",
            "/api/calculate",
            {
                "leave_type": "special",
                "start_date": "2026-05-04",
                "end_date": "2026-05-04",
            },
        )
        self.assertEqual(status, 200)
        spl_calc = json.loads(raw)
        self.assertFalse(spl_calc["has_quota"])
        self.assertEqual(spl_calc["current_used"], 2.0)
        self.assertEqual(spl_calc["used_after"], 3.0)
        self.assertNotIn("remaining_after", spl_calc)

        # 12. Batch delete selected records
        status, raw, _ = self._req("GET", "/api/leaves?year=2026&leave_type=special")
        spl_ids = [lv["id"] for lv in json.loads(raw)["leaves"]]
        self.assertEqual(len(spl_ids), 2)
        status, raw, _ = self._req("POST", "/api/leaves/batch-delete", {"ids": spl_ids})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["deleted"], 2)
        status, raw, _ = self._req("GET", "/api/dashboard?year=2026")
        self.assertEqual(json.loads(raw)["balances"]["special"]["used_total"], 0.0)


if __name__ == "__main__":
    unittest.main()

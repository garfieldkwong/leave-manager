#!/usr/bin/env python3
"""Personal Outlook-integrated Leave Manager Web App (Python + SQLite, zero external deps)."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import mimetypes
import os
import signal
import sys
import threading
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from db import (
    DEFAULT_EMAIL_BODY_TEMPLATE,
    DEFAULT_EMAIL_SUBJECT_TEMPLATE,
    Database,
    LEAVE_TYPES,
    PRESET_HOLIDAYS,
    utc_now_iso,
)
from mailer import build_eml_bytes, render_leave_email, send_smtp_email
from query_sync import apply_query_sync, parse_company_query_report, plan_query_sync

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


class LeaveAppServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], db: Database):
        self.db = db
        super().__init__(server_address, LeaveRequestHandler)


class LeaveRequestHandler(BaseHTTPRequestHandler):
    server: LeaveAppServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:
        # Concise request logging
        sys.stderr.write(f"[{self.log_date_time_string()}] {format % args}\n")

    # ---------------- Response Helpers ----------------

    def send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def send_bytes(
        self,
        data: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        filename: str | None = None,
        cache_control: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length == 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise ValueError("請求內容過大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError("JSON 格式錯誤") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON 主體必須為物件")
        return data

    # ---------------- Static Files ----------------

    def serve_static(self, rel_path: str) -> None:
        if rel_path in ("", "/"):
            rel_path = "index.html"
        else:
            rel_path = rel_path.lstrip("/")

        target = (STATIC_DIR / rel_path).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return

        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"

        data = target.read_bytes()
        self.send_bytes(data, ctype, cache_control="no-cache")

    # ---------------- Routing ----------------

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if not path.startswith("/api/"):
                self.serve_static(path)
                return

            if path == "/api/health":
                self.send_json({"ok": True, "time": utc_now_iso()})
                return

            if path == "/api/dashboard":
                year = int(qs.get("year", [str(dt.date.today().year)])[0])
                data = self.server.db.get_balances(year)
                data["leave_types"] = LEAVE_TYPES
                self.send_json(data)
                return

            if path == "/api/leaves":
                year_val = int(qs["year"][0]) if "year" in qs and qs["year"][0] else None
                leave_type = qs.get("leave_type", [None])[0]
                search = qs.get("search", [None])[0]
                rows = self.server.db.list_leaves(
                    year=year_val,
                    leave_type=leave_type,
                    search=search,
                )
                self.send_json({"leaves": rows})
                return

            if path.startswith("/api/leaves/") and path.endswith("/eml"):
                leave_id = int(path.split("/")[3])
                leave = self.server.db.get_leave(leave_id)
                if not leave:
                    self.send_json({"error": "找不到該筆請假記錄"}, HTTPStatus.NOT_FOUND)
                    return
                settings = self.server.db.get_settings(mask_password=False)
                calc = self.server.db.calculate_leave_days(
                    leave["start_date"],
                    leave["end_date"],
                    leave.get("start_session", "full"),
                    leave.get("end_session", "full"),
                )
                rendered = render_leave_email(
                    settings, leave, working_dates=calc["working_dates"]
                )
                subject = leave["email_subject"] or rendered["subject"]
                body = leave["email_body"] or rendered["body"]
                # For manual .eml download, address to HR holiday email (or company email if HR empty)
                target_to = (settings.get("hr_holiday_email") or settings.get("company_email") or "").strip()
                eml_bytes = build_eml_bytes(
                    to_email=target_to,
                    subject=subject,
                    body=body,
                    from_email=settings.get("company_email", ""),
                    from_name=settings.get("employee_name") or "Leave Manager",
                    cc_email=settings.get("manager_email", ""),
                )
                self.send_bytes(
                    eml_bytes,
                    "message/rfc822",
                    filename=f"leave_{leave_id}_{leave['start_date']}.eml",
                )
                return

            if path == "/api/quotas":
                year = int(qs.get("year", [str(dt.date.today().year)])[0])
                self.send_json(
                    {
                        "year": year,
                        "default_annual_entitlement": self.server.db.get_default_annual_entitlement(),
                        "quotas": self.server.db.get_quotas(year),
                    }
                )
                return

            if path == "/api/holidays":
                year_val = int(qs["year"][0]) if "year" in qs and qs["year"][0] else None
                self.send_json(
                    {
                        "holidays": self.server.db.list_holidays(year=year_val),
                        "presets": sorted(PRESET_HOLIDAYS.keys()),
                    }
                )
                return

            if path == "/api/settings":
                self.send_json(
                    {
                        "settings": self.server.db.get_settings(mask_password=True),
                        "defaults": {
                            "email_subject_template": DEFAULT_EMAIL_SUBJECT_TEMPLATE,
                            "email_body_template": DEFAULT_EMAIL_BODY_TEMPLATE,
                        },
                    }
                )
                return

            if path == "/api/export/csv":
                year_val = int(qs["year"][0]) if "year" in qs and qs["year"][0] else None
                rows = self.server.db.list_leaves(year=year_val)
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow(
                    [
                        "ID",
                        "年份",
                        "假別",
                        "特別假類型",
                        "開始日期",
                        "開始時段",
                        "結束日期",
                        "結束時段",
                        "天數",
                        "原因/備註",
                        "已寄出郵件",
                        "寄信時間",
                        "建立時間",
                    ]
                )
                for r in rows:
                    lt_label = LEAVE_TYPES.get(r["leave_type"], {}).get("label", r["leave_type"])
                    writer.writerow(
                        [
                            r["id"],
                            r["year"],
                            lt_label,
                            r["special_subtype"],
                            r["start_date"],
                            r["start_session"],
                            r["end_date"],
                            r["end_session"],
                            r["days"],
                            r["reason"],
                            "是" if r["email_sent"] else "否",
                            r["email_sent_at"] or "",
                            r["created_at"],
                        ]
                    )
                # UTF-8 with BOM so Microsoft Excel opens Traditional Chinese cleanly
                csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
                suffix = f"_{year_val}" if year_val else "_all"
                self.send_bytes(
                    csv_bytes,
                    "text/csv; charset=utf-8",
                    filename=f"leave_records{suffix}.csv",
                )
                return

            if path == "/api/export/backup":
                backup = self.server.db.export_backup_json()
                raw = json.dumps(backup, ensure_ascii=False, indent=2).encode("utf-8")
                self.send_bytes(
                    raw,
                    "application/json; charset=utf-8",
                    filename=f"leave_backup_{dt.date.today().isoformat()}.json",
                )
                return

            self.send_json({"error": "API endpoint not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": f"伺服器內部錯誤：{exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            body = self.read_json_body()

            if path == "/api/calculate":
                result = self.server.db.calculate_leave_days(
                    str(body.get("start_date", "")),
                    str(body.get("end_date", "")),
                    str(body.get("start_session", "full")),
                    str(body.get("end_session", "full")),
                )
                # Also preview remaining balance if leave_type supplied
                leave_type = body.get("leave_type")
                if leave_type in LEAVE_TYPES and result["start_date"]:
                    year = int(dt.date.fromisoformat(result["start_date"]).year)
                    bal = self.server.db.get_balances(year)["balances"][leave_type]
                    result["has_quota"] = bool(bal.get("has_quota", True))
                    result["current_used"] = bal["used_total"]
                    result["used_after"] = round(bal["used_total"] + result["days"], 2)
                    remaining_after: float | None = None
                    if result["has_quota"] and bal["remaining"] is not None:
                        remaining_after = round(bal["remaining"] - result["days"], 2)
                        result["current_remaining"] = bal["remaining"]
                        result["remaining_after"] = remaining_after

                    settings = self.server.db.get_settings(mask_password=True)
                    preview_leave = {
                        "leave_type": leave_type,
                        "special_subtype": body.get("special_subtype", ""),
                        "start_date": result["start_date"],
                        "end_date": result["end_date"],
                        "start_session": result["start_session"],
                        "end_session": result["end_session"],
                        "days": result["days"],
                        "reason": body.get("reason", ""),
                    }
                    result["email_preview"] = render_leave_email(
                        settings,
                        preview_leave,
                        remaining_after=remaining_after,
                        working_dates=result["working_dates"],
                    )
                self.send_json(result)
                return

            if path == "/api/leaves":
                send_email = bool(body.get("send_email", False))
                calc = self.server.db.calculate_leave_days(
                    str(body.get("start_date", "")),
                    str(body.get("end_date", "")),
                    str(body.get("start_session", "full")),
                    str(body.get("end_session", "full")),
                )
                days = float(body["days"]) if body.get("days") is not None else calc["days"]
                if days <= 0:
                    raise ValueError("請假天數必須大於 0（所選日期可能全為週末或公眾假期）")

                leave_type = str(body.get("leave_type", ""))
                if leave_type not in LEAVE_TYPES:
                    raise ValueError("無效的假別")

                year = int(dt.date.fromisoformat(calc["start_date"]).year)
                bal = self.server.db.get_balances(year)["balances"][leave_type]
                remaining_after = (
                    round(bal["remaining"] - days, 2)
                    if bal.get("has_quota") and bal["remaining"] is not None
                    else None
                )

                settings = self.server.db.get_settings(mask_password=False)
                rendered = render_leave_email(
                    settings,
                    {
                        "leave_type": leave_type,
                        "special_subtype": body.get("special_subtype", ""),
                        "start_date": calc["start_date"],
                        "end_date": calc["end_date"],
                        "start_session": calc["start_session"],
                        "end_session": calc["end_session"],
                        "days": days,
                        "reason": body.get("reason", ""),
                    },
                    remaining_after=remaining_after,
                    working_dates=calc["working_dates"],
                )

                subject = str(body.get("custom_subject") or "").strip() or rendered["subject"]
                email_body = str(body.get("custom_body") or "").strip() or rendered["body"]

                email_sent = False
                email_sent_at = None

                if send_email:
                    try:
                        send_smtp_email(
                            settings=settings,
                            to_email=settings.get("company_email", ""),
                            subject=subject,
                            body=email_body,
                            extra_headers={"X-Leave-Trigger": rendered["trigger_tag"]},
                        )
                        email_sent = True
                        email_sent_at = utc_now_iso()
                    except Exception as mail_exc:
                        self.send_json(
                            {
                                "error": f"寄信失敗，未建立請假記錄：{mail_exc}",
                                "email_attempted": True,
                                "email_sent": False,
                                "email_error": str(mail_exc),
                            },
                            HTTPStatus.BAD_REQUEST,
                        )
                        return

                record = self.server.db.create_leave(
                    {
                        "leave_type": leave_type,
                        "special_subtype": body.get("special_subtype", ""),
                        "start_date": calc["start_date"],
                        "end_date": calc["end_date"],
                        "start_session": calc["start_session"],
                        "end_session": calc["end_session"],
                        "days": days,
                        "reason": body.get("reason", ""),
                        "status": body.get("status", "approved"),
                        "email_sent": email_sent,
                        "email_sent_at": email_sent_at,
                        "email_subject": subject,
                        "email_body": email_body,
                        "email_error": "",
                    }
                )
                self.send_json(
                    {
                        "leave": record,
                        "email_attempted": send_email,
                        "email_sent": email_sent,
                        "email_error": "",
                    },
                    HTTPStatus.CREATED,
                )
                return

            if path == "/api/leaves/batch-delete":
                raw_ids = body.get("ids")
                if not isinstance(raw_ids, list) or not raw_ids:
                    raise ValueError("請提供要刪除的記錄 ID 列表")
                deleted_count = self.server.db.delete_leaves([int(x) for x in raw_ids])
                self.send_json({"deleted": deleted_count})
                return

            if path.startswith("/api/leaves/") and path.endswith("/send-email"):
                leave_id = int(path.split("/")[3])
                leave = self.server.db.get_leave(leave_id)
                if not leave:
                    self.send_json({"error": "找不到該筆請假記錄"}, HTTPStatus.NOT_FOUND)
                    return

                settings = self.server.db.get_settings(mask_password=False)
                calc = self.server.db.calculate_leave_days(
                    leave["start_date"],
                    leave["end_date"],
                    leave.get("start_session", "full"),
                    leave.get("end_session", "full"),
                )
                rendered = render_leave_email(
                    settings, leave, working_dates=calc["working_dates"]
                )
                subject = str(body.get("subject") or leave["email_subject"] or rendered["subject"]).strip()
                email_body = str(body.get("body") or leave["email_body"] or rendered["body"])

                try:
                    send_smtp_email(
                        settings=settings,
                        to_email=settings.get("company_email", ""),
                        subject=subject,
                        body=email_body,
                        extra_headers={"X-Leave-Trigger": rendered["trigger_tag"]},
                    )
                    updated = self.server.db.update_leave(
                        leave_id,
                        {
                            "email_sent": True,
                            "email_sent_at": utc_now_iso(),
                            "email_subject": subject,
                            "email_body": email_body,
                            "email_error": "",
                        },
                    )
                    self.send_json({"ok": True, "leave": updated})
                except Exception as mail_exc:
                    updated = self.server.db.update_leave(
                        leave_id,
                        {
                            "email_subject": subject,
                            "email_body": email_body,
                            "email_error": str(mail_exc),
                        },
                    )
                    self.send_json(
                        {"ok": False, "error": str(mail_exc), "leave": updated},
                        HTTPStatus.BAD_REQUEST,
                    )
                return

            if path == "/api/holidays":
                item = self.server.db.upsert_holiday(
                    str(body.get("date", "")), str(body.get("name", ""))
                )
                self.send_json({"holiday": item}, HTTPStatus.CREATED)
                return

            if path == "/api/holidays/import-preset":
                preset_key = str(body.get("preset", ""))
                count = self.server.db.import_preset_holidays(preset_key)
                self.send_json({"imported": count, "preset": preset_key})
                return

            if path == "/api/settings/test-email":
                settings = self.server.db.get_settings(mask_password=False)
                # Allow unsaved form fields to be tested if provided
                merged = dict(settings)
                for k, v in body.items():
                    if k == "smtp_password" and not v:
                        continue
                    if k in merged:
                        merged[k] = str(v)

                use_trigger = bool(body.get("include_trigger_tag", False))
                tag = (merged.get("trigger_tag") or "[LEAVE-AUTO]").strip()
                prefix = f"{tag} " if use_trigger else "[Leave Manager 測試] "
                subject = f"{prefix}SMTP 連線測試 ({dt.datetime.now().strftime('%Y-%m-%d %H:%M')})"
                test_body = (
                    "這是一封來自本機 Leave Manager Web App 的測試郵件。\n\n"
                    f"收件公司信箱：{merged.get('company_email', '')}\n"
                    f"目標 HR 信箱（供 Outlook 規則轉發）：{merged.get('hr_holiday_email', '')}\n"
                    f"Outlook 觸發關鍵字：{tag}\n"
                    f"是否包含觸發關鍵字：{'是（將會觸發你的 Outlook 規則）' if use_trigger else '否（安全測試，不會誤觸發轉發到 HR）'}\n"
                )
                send_smtp_email(
                    settings=merged,
                    to_email=merged.get("company_email", ""),
                    subject=subject,
                    body=test_body,
                )
                self.send_json({"ok": True, "message": "測試郵件已成功寄送到你的公司信箱！"})
                return

            if path == "/api/import/backup":
                counts = self.server.db.import_backup_json(body)
                self.send_json({"ok": True, "imported": counts})
                return

            if path == "/api/import/query/preview":
                text = str(body.get("text") or "")
                mode = str(body.get("mode") or "merge")
                parsed = parse_company_query_report(text)
                plan = plan_query_sync(self.server.db, parsed, mode=mode)
                self.send_json(plan)
                return

            if path == "/api/import/query/apply":
                text = str(body.get("text") or "")
                mode = str(body.get("mode") or "merge")
                result = apply_query_sync(self.server.db, text, mode=mode)
                self.send_json(result)
                return

            self.send_json({"error": "API endpoint not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": f"操作失敗：{exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_PUT(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            body = self.read_json_body()

            if path.startswith("/api/leaves/"):
                leave_id = int(path.split("/")[3])
                updated = self.server.db.update_leave(leave_id, body)
                if not updated:
                    self.send_json({"error": "找不到該筆請假記錄"}, HTTPStatus.NOT_FOUND)
                    return
                self.send_json({"leave": updated})
                return

            if path == "/api/quotas":
                year = int(body.get("year", dt.date.today().year))
                if body.get("default_annual_entitlement") is not None:
                    self.server.db.update_settings(
                        {"default_annual_entitlement": body["default_annual_entitlement"]}
                    )
                quotas = self.server.db.update_quotas(year, body.get("quotas", {}))
                self.send_json(
                    {
                        "year": year,
                        "default_annual_entitlement": self.server.db.get_default_annual_entitlement(),
                        "quotas": quotas,
                    }
                )
                return

            if path == "/api/settings":
                settings = self.server.db.update_settings(body)
                self.send_json({"settings": settings})
                return

            self.send_json({"error": "API endpoint not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": f"更新失敗：{exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_DELETE(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path

            if path.startswith("/api/leaves/"):
                leave_id = int(path.split("/")[3])
                deleted = self.server.db.delete_leave(leave_id)
                if not deleted:
                    self.send_json({"error": "找不到該筆請假記錄"}, HTTPStatus.NOT_FOUND)
                    return
                self.send_json({"deleted": True, "id": leave_id})
                return

            if path.startswith("/api/holidays/"):
                date_str = unquote(path.split("/")[3])
                deleted = self.server.db.delete_holiday(date_str)
                if not deleted:
                    self.send_json({"error": "找不到該公眾假期"}, HTTPStatus.NOT_FOUND)
                    return
                self.send_json({"deleted": True, "date": date_str})
                return

            self.send_json({"error": "API endpoint not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": f"刪除失敗：{exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)


def create_server(host: str = "127.0.0.1", port: int = 8080, db_path: str | Path | None = None) -> LeaveAppServer:
    db = Database(db_path=db_path)
    return LeaveAppServer((host, port), db)


def main() -> None:
    parser = argparse.ArgumentParser(description="個人請假管理 Web App（Outlook 自動轉發整合版）")
    parser.add_argument(
        "--host",
        default=os.environ.get("HOST", "127.0.0.1"),
        help="監聽地址（預設 127.0.0.1，亦可用環境變數 HOST 設定）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8080")),
        help="監聽埠號（預設 8080，亦可用環境變數 PORT 設定）",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("DB_PATH") or None,
        help="SQLite 資料庫檔案路徑（亦可用環境變數 DB_PATH 設定）",
    )
    args = parser.parse_args()

    server = create_server(host=args.host, port=args.port, db_path=args.db)

    def _handle_sigterm(signum: int, _frame: Any) -> None:
        print(f"\n收到訊號 ({signum})，正在優雅關閉伺服器...", flush=True)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_sigterm)

    print(f"Leave Manager Web App 啟動成功：http://{args.host}:{args.port}", flush=True)
    print(f"SQLite 資料庫位置：{server.db.db_path}", flush=True)
    print("按 Ctrl+C 停止伺服器", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在關閉伺服器...", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

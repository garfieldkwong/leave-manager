"""Parser and database synchronizer for company leave query email reports."""

from __future__ import annotations

import calendar
import datetime as dt
import re
from typing import Any

from db import Database, LEAVE_CODE_TO_TYPE, LEAVE_TYPES, utc_now_iso

VALID_SYNC_MODES = {"merge", "replace_range"}

USER_RE = re.compile(r"^User\s*:\s*(.+)$", re.IGNORECASE)
MONTH_RE = re.compile(
    r"^Month\s*:\s*(\d{4})[-/](\d{1,2})(?:\s*(?:to|~|-|–|—|至)\s*(\d{4})[-/](\d{1,2}))?\s*$",
    re.IGNORECASE,
)
QUANTITY_RE = re.compile(
    r"^(AL|SL|SPL)\s+Quantity\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*(?:Day\(s\)|Days?|天)?\s*$",
    re.IGNORECASE,
)
DETAILS_HEADER_RE = re.compile(r"^Leave\s+Details\s*:?\s*$", re.IGNORECASE)
DETAIL_LINE_RE = re.compile(
    r"^(?:[-*•]\s*)?(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:\s+(.+?))?\s+(AL|SL|SPL)(?:\s+(AM|PM))?\s*$",
    re.IGNORECASE,
)
IGNORABLE_LINE_RE = re.compile(r"^(?:\.{3,}|-{3,}|={3,}|_{3,}|none|n/a|no\s+records?|無記錄|無)\s*$", re.IGNORECASE)
EMAIL_HEADER_LINE_RE = re.compile(
    r"^(?:From|Sent|Date|To|Cc|Bcc|Subject|Reply-To)\s*:",
    re.IGNORECASE,
)
FOOTER_START_RE = re.compile(
    r"^(?:(?:IMPORTANT|CONFIDENTIALITY|LEGAL|PRIVACY|EMAIL|E-MAIL)?\s*NOTICE\s*:|"
    r"DISCLAIMER\s*:|"
    r"CONFIDENTIAL(?:ITY)?\s*:|"
    r"--\s*$|"
    r"This\s+e-?mail\s+(?:message\s+)?(?:is\s+intended|and\s+any\s+attachments|may\s+contain))",
    re.IGNORECASE,
)


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    if not (1 <= month <= 12):
        raise ValueError(f"無效的月份：{year:04d}-{month:02d}")
    last_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last_day:02d}"


def _clean_line(raw: str) -> str:
    line = raw.strip()
    # Strip leading email quote markers like "> " or ">> "
    while line.startswith(">"):
        line = line[1:].strip()
    return line


def parse_company_query_report(text: str) -> dict[str, Any]:
    """Parse pasted company leave query email text into structured metadata and entries."""
    if not text or not text.strip():
        raise ValueError("請先貼上公司查詢郵件內容")

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    user = ""
    month_from = ""
    month_to = ""
    range_start = ""
    range_end = ""
    has_details_header = False
    in_details = False

    reported_quantities: dict[str, float] = {}
    entries: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    warnings: list[str] = []
    unparsed_lines: list[dict[str, Any]] = []

    for lineno, raw_line in enumerate(lines, start=1):
        line = _clean_line(raw_line)
        if not line or IGNORABLE_LINE_RE.match(line):
            continue

        # Stop parsing once a company email disclaimer / footer begins
        if FOOTER_START_RE.match(line):
            break

        if not in_details:
            if EMAIL_HEADER_LINE_RE.match(line):
                continue

            m_user = USER_RE.match(line)
            if m_user:
                user = m_user.group(1).strip()
                continue

            m_month = MONTH_RE.match(line)
            if m_month:
                y1, m1 = int(m_month.group(1)), int(m_month.group(2))
                y2 = int(m_month.group(3)) if m_month.group(3) else y1
                m2 = int(m_month.group(4)) if m_month.group(4) else m1
                start_iso, _ = _month_bounds(y1, m1)
                _, end_iso = _month_bounds(y2, m2)
                if end_iso < start_iso:
                    raise ValueError(f"查詢月份範圍無效：{y1:04d}-{m1:02d} 至 {y2:04d}-{m2:02d}")
                month_from = f"{y1:04d}-{m1:02d}"
                month_to = f"{y2:04d}-{m2:02d}"
                range_start = start_iso
                range_end = end_iso
                continue

            m_qty = QUANTITY_RE.match(line)
            if m_qty:
                code = m_qty.group(1).upper()
                leave_type = LEAVE_CODE_TO_TYPE[code]
                reported_quantities[leave_type] = round(float(m_qty.group(2)), 2)
                continue

            if DETAILS_HEADER_RE.match(line):
                has_details_header = True
                in_details = True
                continue

        # Try parsing as a leave detail line (even if user omitted the "Leave Details:" header)
        m_detail = DETAIL_LINE_RE.match(line)
        if m_detail:
            y, m, d = int(m_detail.group(1)), int(m_detail.group(2)), int(m_detail.group(3))
            try:
                date_iso = dt.date(y, m, d).isoformat()
            except ValueError:
                unparsed_lines.append({"line": lineno, "text": line, "reason": "無效日期"})
                continue

            line_user = (m_detail.group(4) or "").strip()
            code = m_detail.group(5).upper()
            session_raw = (m_detail.group(6) or "").upper()
            leave_type = LEAVE_CODE_TO_TYPE[code]
            session = session_raw.lower() if session_raw in ("AM", "PM") else "full"
            days = 1.0 if session == "full" else 0.5

            key = (date_iso, leave_type, session)
            if key in seen_keys:
                warnings.append(f"第 {lineno} 行重複記錄已略過：{line}")
                continue
            seen_keys.add(key)

            entries.append(
                {
                    "date": date_iso,
                    "user": line_user or user,
                    "leave_type": leave_type,
                    "leave_type_code": code,
                    "session": session,
                    "days": days,
                    "raw_line": line,
                }
            )
            continue

        unparsed_lines.append({"line": lineno, "text": line, "reason": "格式無法辨識"})

    if not entries and not (month_from or reported_quantities or has_details_header):
        raise ValueError(
            "無法解析查詢內容，請確認貼上的格式包含公司查詢報表或請假明細（例如：2026-01-02 Alex AL）。"
        )

    entries.sort(key=lambda e: (e["date"], e["leave_type"], e["session"]))

    # Check for same-date same-type conflicting full + half-day entries inside pasted text
    by_date_type: dict[tuple[str, str], set[str]] = {}
    for e in entries:
        by_date_type.setdefault((e["date"], e["leave_type"]), set()).add(e["session"])
    for (d_iso, lt), sessions in sorted(by_date_type.items()):
        if "full" in sessions and ("am" in sessions or "pm" in sessions):
            code = LEAVE_TYPES[lt]["code"]
            warnings.append(f"{d_iso} ({code}) 同時包含全日與半日明細，請確認原始資料是否正確。")

    range_inferred = False
    if not range_start and entries:
        range_start = entries[0]["date"]
        range_end = entries[-1]["date"]
        range_inferred = True

    calculated_quantities = {lt: 0.0 for lt in LEAVE_TYPES}
    for e in entries:
        calculated_quantities[e["leave_type"]] = round(
            calculated_quantities[e["leave_type"]] + e["days"], 2
        )

    quantity_checks: dict[str, dict[str, Any]] = {}
    for lt, meta in LEAVE_TYPES.items():
        rep = reported_quantities.get(lt)
        calc = calculated_quantities[lt]
        matches = rep is None or abs(rep - calc) < 1e-6
        quantity_checks[lt] = {
            "code": meta["code"],
            "label": meta["label"],
            "reported": rep,
            "calculated": calc,
            "matches": matches,
        }
        if not matches and rep is not None:
            warnings.append(
                f"{meta['code']}（{meta['label']}）摘要為 {rep:g} 天，但明細合計為 {calc:g} 天（請確認明細是否完整貼上）。"
            )

    if unparsed_lines:
        warnings.append(f"有 {len(unparsed_lines)} 行無法辨識格式，已略過。")

    return {
        "user": user,
        "month_from": month_from,
        "month_to": month_to,
        "range_start": range_start,
        "range_end": range_end,
        "range_inferred": range_inferred,
        "reported_quantities": reported_quantities,
        "calculated_quantities": calculated_quantities,
        "quantity_checks": quantity_checks,
        "entries": entries,
        "warnings": warnings,
        "unparsed_lines": unparsed_lines,
    }


def _expand_leave_slots(db: Database, lv: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Expand an existing DB leave record into (date, leave_type, session) working-day slots."""
    lt = lv["leave_type"]
    start_date = lv["start_date"]
    end_date = lv["end_date"]
    start_session = lv.get("start_session", "full")
    end_session = lv.get("end_session", "full")

    if start_date == end_date:
        return [(start_date, lt, start_session)]

    calc = db.calculate_leave_days(start_date, end_date, start_session, end_session)
    slots: list[tuple[str, str, str]] = []
    for d in calc["working_dates"]:
        if d == start_date and start_session == "pm":
            sess = "pm"
        elif d == end_date and end_session == "am":
            sess = "am"
        else:
            sess = "full"
        slots.append((d, lt, sess))
    return slots


def _sessions_overlap(sess_a: str, sess_b: str) -> bool:
    return sess_a == sess_b or sess_a == "full" or sess_b == "full"


def _slot_covered_keys(
    slot: tuple[str, str, str],
    imported_set: set[tuple[str, str, str]],
) -> set[tuple[str, str, str]] | None:
    d, lt, sess = slot
    if (d, lt, sess) in imported_set:
        return {(d, lt, sess)}
    if sess == "full" and (d, lt, "am") in imported_set and (d, lt, "pm") in imported_set:
        return {(d, lt, "am"), (d, lt, "pm")}
    return None


def _slot_overlapping_keys(
    slot: tuple[str, str, str],
    imported_entries: list[dict[str, Any]],
) -> set[tuple[str, str, str]]:
    d, lt, sess = slot
    hits: set[tuple[str, str, str]] = set()
    for e in imported_entries:
        if e["date"] == d and e["leave_type"] == lt and _sessions_overlap(sess, e["session"]):
            hits.add((e["date"], e["leave_type"], e["session"]))
    return hits


def plan_query_sync(
    db: Database,
    parsed: dict[str, Any],
    mode: str = "merge",
) -> dict[str, Any]:
    """Compute a non-destructive diff plan comparing parsed company report against SQLite."""
    if mode not in VALID_SYNC_MODES:
        raise ValueError("同步模式必須為 merge 或 replace_range")

    entries = parsed["entries"]
    range_start = parsed["range_start"]
    range_end = parsed["range_end"]
    warnings = list(parsed["warnings"])

    imported_set = {(e["date"], e["leave_type"], e["session"]) for e in entries}
    active_leaves = db.list_leaves()

    key_action: dict[tuple[str, str, str], dict[str, Any]] = {}
    unchanged: list[dict[str, Any]] = []
    to_remove: list[dict[str, Any]] = []
    local_only: list[dict[str, Any]] = []
    preserved_reasons: dict[tuple[str, str], str] = {}

    for lv in active_leaves:
        slots = _expand_leave_slots(db, lv)
        if not slots:
            continue

        # Check if all slots of this existing record are fully covered by imported report
        matched_keys: set[tuple[str, str, str]] = set()
        fully_covered = True
        for slot in slots:
            cov = _slot_covered_keys(slot, imported_set)
            if cov is None:
                fully_covered = False
                break
            matched_keys.update(cov)

        if fully_covered and matched_keys:
            unchanged.append(lv)
            for k in matched_keys:
                key_action[k] = {"action": "unchanged", "matched_leave_id": lv["id"]}
            continue

        # Check overlap with imported entries or queried range
        overlapping_keys: set[tuple[str, str, str]] = set()
        for slot in slots:
            overlapping_keys.update(_slot_overlapping_keys(slot, entries))

        in_range = bool(
            range_start
            and range_end
            and lv["start_date"] <= range_end
            and lv["end_date"] >= range_start
        )
        fully_in_range = bool(
            range_start
            and range_end
            and lv["start_date"] >= range_start
            and lv["end_date"] <= range_end
        )

        if mode == "replace_range" and in_range:
            if fully_in_range:
                to_remove.append(lv)
                # Preserve custom user reason if same date & leave_type gets re-inserted
                if lv.get("reason") and lv["reason"] != "公司查詢匯入":
                    for d, lt, _ in slots:
                        preserved_reasons.setdefault((d, lt), lv["reason"])
            else:
                warnings.append(
                    f"現有跨範圍記錄 #{lv['id']}（{lv['start_date']} → {lv['end_date']}）超出本次查詢範圍，已保留未移除。"
                )
                for k in overlapping_keys:
                    key_action[k] = {
                        "action": "conflict",
                        "matched_leave_id": lv["id"],
                        "note": f"與現有記錄 #{lv['id']} 部分重疊",
                    }
        else:
            if overlapping_keys:
                warnings.append(
                    f"現有記錄 #{lv['id']}（{lv['start_date']}~{lv['end_date']}，{lv['start_session']}）與匯入明細有部分重疊或時段不同，合併模式已略過避免重複計算（可改用「依月份範圍完全同步」或手動調整）。"
                )
                for k in overlapping_keys:
                    if k not in key_action:
                        key_action[k] = {
                            "action": "conflict",
                            "matched_leave_id": lv["id"],
                            "note": f"與現有記錄 #{lv['id']} 重疊/時段不符",
                        }
            elif in_range:
                local_only.append(lv)

    planned_entries: list[dict[str, Any]] = []
    to_insert: list[dict[str, Any]] = []

    for e in entries:
        key = (e["date"], e["leave_type"], e["session"])
        info = key_action.get(key)
        if info:
            planned_entries.append({**e, **info})
        else:
            preserved = preserved_reasons.get((e["date"], e["leave_type"]), "")
            item = {
                **e,
                "action": "insert",
                "matched_leave_id": None,
                "preserved_reason": preserved,
            }
            planned_entries.append(item)
            to_insert.append(item)

    return {
        "mode": mode,
        "user": parsed["user"],
        "month_from": parsed["month_from"],
        "month_to": parsed["month_to"],
        "range_start": range_start,
        "range_end": range_end,
        "range_inferred": parsed["range_inferred"],
        "reported_quantities": parsed["reported_quantities"],
        "calculated_quantities": parsed["calculated_quantities"],
        "quantity_checks": parsed["quantity_checks"],
        "entries": planned_entries,
        "to_insert": to_insert,
        "unchanged": unchanged,
        "to_remove": to_remove,
        "local_only": local_only,
        "warnings": warnings,
        "unparsed_lines": parsed["unparsed_lines"],
        "summary": {
            "total_parsed": len(entries),
            "to_insert": len(to_insert),
            "unchanged": len(unchanged),
            "to_remove": len(to_remove),
            "local_only": len(local_only),
            "conflicts": sum(1 for e in planned_entries if e["action"] == "conflict"),
        },
    }


def apply_query_sync(
    db: Database,
    text: str,
    mode: str = "merge",
) -> dict[str, Any]:
    """Parse, plan, and atomically apply company leave query report to SQLite."""
    parsed = parse_company_query_report(text)
    plan = plan_query_sync(db, parsed, mode=mode)

    now = utc_now_iso()
    years_affected: set[int] = set()
    inserted_ids: list[int] = []
    removed_ids: list[int] = []

    with db.connect() as conn:
        if mode == "replace_range":
            for lv in plan["to_remove"]:
                conn.execute("DELETE FROM leave_requests WHERE id = ?", (lv["id"],))
                removed_ids.append(int(lv["id"]))
                years_affected.add(int(lv["year"]))

        for entry in plan["to_insert"]:
            year = int(entry["date"][:4])
            db._ensure_year_quotas_conn(conn, year)
            reason = entry.get("preserved_reason") or "公司查詢匯入"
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
                    entry["leave_type"],
                    "",
                    entry["date"],
                    entry["date"],
                    entry["session"],
                    entry["session"],
                    float(entry["days"]),
                    year,
                    reason,
                    "approved",
                    0,
                    None,
                    "",
                    "",
                    "",
                    now,
                    now,
                ),
            )
            inserted_ids.append(int(cur.lastrowid))  # type: ignore[arg-type]
            years_affected.add(year)

    return {
        "ok": True,
        "mode": mode,
        "applied": {
            "inserted": len(inserted_ids),
            "unchanged": len(plan["unchanged"]),
            "removed": len(removed_ids),
            "conflicts": plan["summary"]["conflicts"],
            "inserted_ids": inserted_ids,
            "removed_ids": removed_ids,
        },
        "years_affected": sorted(years_affected),
        "warnings": plan["warnings"],
    }

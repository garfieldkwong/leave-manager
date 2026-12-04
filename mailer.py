"""Email template rendering, .eml generation, and SMTP sending for Outlook trigger flow."""

from __future__ import annotations

import datetime as dt
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from typing import Any

from db import DEFAULT_EMAIL_BODY_TEMPLATE, DEFAULT_EMAIL_SUBJECT_TEMPLATE, LEAVE_TYPES

SESSION_LABELS = {
    "full": "全日",
    "am": "上午 (AM)",
    "pm": "下午 (PM)",
}

SESSION_CODES = {
    "full": "",
    "am": "AM",
    "pm": "PM",
}


class SafeFormatDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def format_date_range_text(
    start_date: str,
    end_date: str,
    start_session: str,
    end_session: str,
) -> str:
    if start_date == end_date:
        return f"{start_date} ({SESSION_LABELS.get(start_session, start_session)})"
    s_label = SESSION_LABELS.get(start_session, start_session)
    e_label = SESSION_LABELS.get(end_session, end_session)
    return f"{start_date} ({s_label}) 至 {end_date} ({e_label})"


def format_leave_date_lines(
    start_date: str,
    end_date: str,
    start_session: str = "full",
    end_session: str = "full",
    working_dates: list[str] | None = None,
) -> str:
    """Format leave dates as `{date}` or `{date} AM` / `{date} PM` (one per working day)."""
    if start_date == end_date:
        code = SESSION_CODES.get(start_session, "")
        return f"{start_date} {code}".strip()

    if working_dates is not None:
        dates = list(working_dates)
    else:
        dates = []
        cur = dt.date.fromisoformat(start_date)
        end = dt.date.fromisoformat(end_date)
        while cur <= end:
            if cur.weekday() < 5:
                dates.append(cur.isoformat())
            cur += dt.timedelta(days=1)

    lines: list[str] = []
    for d in dates:
        if d == start_date and start_session == "pm":
            lines.append(f"{d} PM")
        elif d == end_date and end_session == "am":
            lines.append(f"{d} AM")
        else:
            lines.append(d)
    return "\n".join(lines)


def render_leave_email(
    settings: dict[str, Any],
    leave: dict[str, Any],
    remaining_after: float | None = None,
    working_dates: list[str] | None = None,
) -> dict[str, str]:
    lt_meta = LEAVE_TYPES.get(
        leave["leave_type"],
        {"label": leave["leave_type"], "en": leave["leave_type"], "code": str(leave["leave_type"]).upper()},
    )
    subtype = str(leave.get("special_subtype") or "").strip()
    leave_type_label = f"{lt_meta['label']}（{subtype}）" if subtype and leave["leave_type"] == "special" else lt_meta["label"]
    leave_type_en = f"{lt_meta['en']} ({subtype})" if subtype and leave["leave_type"] == "special" else lt_meta["en"]
    leave_type_code = lt_meta.get("code", str(leave["leave_type"]).upper())

    emp_name = (settings.get("employee_name") or "").strip() or "Employee"
    emp_id = (settings.get("employee_id") or "").strip()
    department = (settings.get("department") or "").strip() or "-"
    trigger_tag = (settings.get("trigger_tag") or "").strip()

    start_session = leave.get("start_session", "full")
    end_session = leave.get("end_session", "full")

    date_range_text = format_date_range_text(
        leave["start_date"],
        leave["end_date"],
        start_session,
        end_session,
    )
    leave_dates_lines = format_leave_date_lines(
        leave["start_date"],
        leave["end_date"],
        start_session,
        end_session,
        working_dates=working_dates,
    )
    session_code = SESSION_CODES.get(start_session, "") if leave["start_date"] == leave["end_date"] else ""

    days_val = float(leave.get("days", 0))
    days_str = f"{days_val:g}"
    rem_str = f"{remaining_after:g}" if remaining_after is not None else "-"

    context = SafeFormatDict(
        trigger_tag=trigger_tag,
        employee_name=emp_name,
        employee_id=emp_id or "-",
        employee_id_part=f"({emp_id})" if emp_id else "",
        department=department,
        leave_type=leave["leave_type"],
        leave_type_code=leave_type_code,
        leave_type_label=leave_type_label,
        leave_type_en=leave_type_en,
        special_subtype=subtype,
        date=leave["start_date"],
        start_date=leave["start_date"],
        end_date=leave["end_date"],
        start_session=SESSION_LABELS.get(start_session, "全日"),
        end_session=SESSION_LABELS.get(end_session, "全日"),
        session_code=session_code,
        session_suffix=f" {session_code}" if session_code else "",
        date_range_text=date_range_text,
        leave_dates_lines=leave_dates_lines,
        days=days_str,
        reason=(leave.get("reason") or "").strip() or "（無填寫）",
        remaining_after=rem_str,
        hr_holiday_email=(settings.get("hr_holiday_email") or "holiday@company.com").strip(),
        company_email=(settings.get("company_email") or "").strip(),
    )

    subject_tpl = settings.get("email_subject_template") or DEFAULT_EMAIL_SUBJECT_TEMPLATE
    body_tpl = settings.get("email_body_template")
    if body_tpl is None or body_tpl == "":
        body_tpl = DEFAULT_EMAIL_BODY_TEMPLATE

    subject = re.sub(r"\s{2,}", " ", subject_tpl.format_map(context)).strip()
    body = body_tpl.format_map(context).strip()

    return {
        "to": (settings.get("company_email") or "").strip(),
        "hr_target": (settings.get("hr_holiday_email") or "holiday@company.com").strip(),
        "subject": subject,
        "body": body,
        "trigger_tag": trigger_tag,
    }


def build_email_message(
    to_email: str,
    subject: str,
    body: str,
    from_email: str = "",
    from_name: str = "Leave Manager",
    cc_email: str = "",
    extra_headers: dict[str, str] | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    sender = from_email.strip() or "leave-manager@localhost"
    msg["From"] = formataddr((from_name.strip() or "Leave Manager", sender))
    msg["To"] = to_email.strip()
    if cc_email.strip():
        msg["Cc"] = cc_email.strip()
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    if extra_headers:
        for k, v in extra_headers.items():
            if v:
                msg[k] = v
    msg.set_content(body, subtype="plain", charset="utf-8")
    return msg


def build_eml_bytes(
    to_email: str,
    subject: str,
    body: str,
    from_email: str = "",
    from_name: str = "Leave Manager",
    cc_email: str = "",
) -> bytes:
    msg = build_email_message(
        to_email=to_email,
        subject=subject,
        body=body,
        from_email=from_email,
        from_name=from_name,
        cc_email=cc_email,
    )
    return msg.as_bytes()


def _authenticate_smtp(server: smtplib.SMTP, host: str, username: str, password: str) -> None:
    if not (username and password):
        return
    clean_pw = password.replace(" ", "") if "gmail.com" in host.lower() else password
    try:
        # Try AUTH PLAIN once if advertised; Python's default server.login() retries AUTH LOGIN
        # after a 535 failure, causing Gmail to drop the socket and mask 535 with
        # SMTPServerDisconnected("Connection unexpectedly closed").
        auth_ext = server.esmtp_features.get("auth", "").upper().split()
        if "PLAIN" in auth_ext:
            server.auth("PLAIN", lambda _challenge=None: f"\0{username}\0{clean_pw}")
        else:
            server.login(username, clean_pw)
    except smtplib.SMTPAuthenticationError as exc:
        err_msg = exc.smtp_error.decode("utf-8", "ignore") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        if "gmail.com" in host.lower():
            raise ValueError(
                "Gmail SMTP 驗證失敗 (535 BadCredentials)：Gmail 不允許使用一般登入密碼，"
                "請至 Google 帳戶「兩步驟驗證 → 應用程式密碼 (myaccount.google.com/apppasswords)」"
                "產生 16 位應用程式密碼填入。"
            ) from exc
        raise ValueError(f"SMTP 帳號密碼驗證失敗 ({exc.smtp_code})：{err_msg}") from exc


def send_smtp_email(
    settings: dict[str, Any],
    to_email: str,
    subject: str,
    body: str,
    extra_headers: dict[str, str] | None = None,
    timeout: int = 20,
) -> None:
    host = (settings.get("smtp_host") or "").strip()
    port_raw = str(settings.get("smtp_port") or "587").strip()
    security = (settings.get("smtp_security") or "starttls").strip().lower()
    username = (settings.get("smtp_username") or "").strip()
    password = settings.get("smtp_password") or ""
    from_email = (settings.get("smtp_from_email") or username).strip()
    from_name = (settings.get("smtp_from_name") or "Leave Manager").strip()

    if not host:
        raise ValueError("尚未設定 SMTP 伺服器 (SMTP Host)")
    if not to_email.strip():
        raise ValueError("尚未設定收件公司信箱 (Company Email)")
    if not from_email:
        raise ValueError("尚未設定寄件人信箱 (SMTP From Email / Username)")

    try:
        port = int(port_raw)
    except ValueError as exc:
        raise ValueError("SMTP Port 必須為數字") from exc

    if security == "ssl" and port == 587:
        raise ValueError("Port 587 應選擇「STARTTLS」加密；若要使用「SSL/TLS」請將 Port 改為 465")
    if security == "starttls" and port == 465:
        raise ValueError("Port 465 應選擇「SSL/TLS」加密；若要使用「STARTTLS」請將 Port 改為 587")

    msg = build_email_message(
        to_email=to_email,
        subject=subject,
        body=body,
        from_email=from_email,
        from_name=from_name,
        extra_headers=extra_headers,
    )

    context = ssl.create_default_context()
    try:
        if security == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=timeout, context=context) as server:
                server.ehlo()
                _authenticate_smtp(server, host, username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=timeout) as server:
                server.ehlo()
                if security == "starttls":
                    server.starttls(context=context)
                    server.ehlo()
                _authenticate_smtp(server, host, username, password)
                server.send_message(msg)
    except ssl.SSLError as exc:
        raise ValueError(f"TLS/SSL 握手失敗（請確認 Port {port} 與加密方式 {security.upper()} 是否對應）：{exc}") from exc
    except smtplib.SMTPException as exc:
        raise ValueError(f"SMTP 傳送錯誤：{exc}") from exc

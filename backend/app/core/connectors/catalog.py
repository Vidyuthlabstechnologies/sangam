"""Which apps a business can connect, and the actions an agent can take with them.

First wave, chosen for Indian small businesses (Dec 2026):

  Google Calendar   book appointments, visits and callback slots during the call
  Google Sheets     the CRM most small businesses actually use; price/stock lookup
  WhatsApp Business follow-ups to the caller and lead alerts to the owner
  Zoho CRM          the most used Indian CRM among SMBs
  HubSpot           free CRM tier, common with agencies and D2C brands
  Shopify           order status for D2C brands (COD confirmations, "where is my order")

Every action is a small, fixed shape the LLM can fill reliably. The Composio
tool's own arguments are built here on the server, and anything that decides
*who* gets contacted or *which* sheet/calendar is written to comes from the
business's settings or the call itself, never from the LLM. A caller who talks
the agent into "send this to 98xxxxxxxx" cannot redirect a message.

Phases:
  live        the agent may call it mid-call; it must answer within the live
              timeout or it returns "pending" and finishes in the background
  after_call  run once when the call ends, from the call outcome
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

IST = timezone(timedelta(hours=5, minutes=30))


class ActionInputError(ValueError):
    """The LLM's arguments or the business's settings can't make a valid call."""


@dataclass(frozen=True)
class App:
    slug: str  # Composio toolkit slug
    name: str
    category: str
    description: str
    managed_auth: bool  # Composio offers its own OAuth app for it
    setup_note: str = ""


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    required: bool = False
    default: Any = None
    max_len: int = 200


@dataclass(frozen=True)
class Action:
    key: str
    slug: str
    title: str
    phase: str  # "live" | "after_call"
    tool: str  # Composio tool slug
    description: str  # what the LLM reads
    params: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    required: Tuple[str, ...] = ()
    settings: Tuple[Setting, ...] = ()
    build: Callable[[Dict[str, Any], Dict[str, Any], Dict[str, Any]], Dict[str, Any]] = lambda a, s, c: {}
    speak: Callable[[Any, Dict[str, Any], Dict[str, Any]], str] = lambda d, a, s: "Done."
    summarize: Callable[[Dict[str, Any], Dict[str, Any]], str] = lambda a, c: ""
    # After-call actions return a reason string to skip, or "" to run.
    skip_if: Callable[[Dict[str, Any], Dict[str, Any]], str] = lambda s, c: ""


APPS: Dict[str, App] = {
    a.slug: a
    for a in (
        App("googlecalendar", "Google Calendar", "scheduling",
            "Lets the agent check free slots and book appointments, visits or callbacks.", True),
        App("googlesheets", "Google Sheets", "crm",
            "Adds every caller as a row in your sheet, and looks up prices or stock while on the call.", True),
        App("whatsapp", "WhatsApp Business", "messaging",
            "Sends the caller a follow-up and alerts you about new leads, using your approved templates.", True,
            "Needs a WhatsApp Business (Cloud API) number and approved message templates."),
        App("zoho", "Zoho CRM", "crm", "Creates a lead in Zoho CRM after each call, with the call summary.", True),
        App("hubspot", "HubSpot", "crm", "Creates a HubSpot contact after each call, with the call summary.", True),
        App("shopify", "Shopify", "commerce",
            "Tells callers the status of their order, checked against their phone number.", False,
            "Shopify needs your own Shopify app credentials added in Composio before connecting."),
    )
}


# --------------------------------------------------------------------- helpers
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_PARTS = {"morning": (9, 12), "afternoon": (12, 16), "evening": (16, 21), "any": (0, 24)}


def digits_only(phone: Optional[str]) -> str:
    return re.sub(r"\D", "", phone or "")


def whatsapp_number(phone: Optional[str]) -> str:
    """Country code + number, no '+', as WhatsApp Cloud API wants. 10-digit = India."""
    d = digits_only(phone)
    if len(d) == 10:
        d = "91" + d
    if len(d) == 11 and d.startswith("0"):
        d = "91" + d[1:]
    return d if 11 <= len(d) <= 15 else ""


def same_phone(a: Optional[str], b: Optional[str]) -> bool:
    da, db = digits_only(a), digits_only(b)
    return len(da) >= 10 and len(db) >= 10 and da[-10:] == db[-10:]


def _clip(value: Any, n: int) -> str:
    s = re.sub(r"\s+", " ", str(value or "")).strip()
    return s[:n]


def _caller_name(ctx: Dict[str, Any]) -> str:
    raw = ctx.get("fields")
    fields: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    return _clip(ctx.get("caller_name") or fields.get("name") or fields.get("caller_name") or "", 80)


def _split_name(name: str) -> Tuple[str, str]:
    parts = name.split()
    if not parts:
        return "", "Caller"
    if len(parts) == 1:
        return "", parts[0]
    return " ".join(parts[:-1]), parts[-1]


def _parse_day(value: str) -> date:
    if not _DATE_RE.match(value or ""):
        raise ActionInputError("date must be YYYY-MM-DD")
    try:
        d = date.fromisoformat(value)
    except ValueError as exc:
        raise ActionInputError("date is not a real date") from exc
    today = datetime.now(IST).date()
    if d < today or d > today + timedelta(days=60):
        raise ActionInputError("date must be today or within the next 60 days")
    return d


def _setting(settings: Dict[str, Any], key: str, default: Any = None) -> Any:
    v = settings.get(key)
    return default if v in (None, "") else v


def _int_setting(settings: Dict[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(_setting(settings, key, default))))
    except (TypeError, ValueError):
        return default


def _fmt_time(h: int, m: int) -> str:
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {suffix}" if m else f"{h12} {suffix}"


def _walk(obj: Any) -> Iterable[Any]:
    yield obj
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _maybe_json(data: Any) -> Any:
    if isinstance(data, str):
        try:
            return json.loads(data)
        except ValueError:
            return data
    return data


def _parse_dt(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def _template_components(settings: Dict[str, Any], ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Body variables for a WhatsApp template, in the order the business listed them."""
    wanted = [v.strip() for v in str(_setting(settings, "template_variables", "caller_name")).split(",") if v.strip()]
    values = {
        "caller_name": _caller_name(ctx) or "there",
        "caller_number": "+" + whatsapp_number(ctx.get("caller_number")) if whatsapp_number(ctx.get("caller_number")) else "",
        "summary": _clip(ctx.get("summary"), 400),
        "callback_time": _clip(ctx.get("callback_time"), 60),
        "business_name": _clip(ctx.get("business_name"), 80),
    }
    params = [{"type": "text", "text": values.get(name, "") or "-"} for name in wanted[:6]]
    return [{"type": "body", "parameters": params}] if params else []


# ------------------------------------------------------------ calendar actions
_CAL_SETTINGS = (
    Setting("calendar_id", "Calendar ID", default="primary"),
    Setting("timezone", "Time zone", default="Asia/Kolkata", max_len=40),
    Setting("open_hour", "Opening hour (0-23)", default=9, max_len=2),
    Setting("close_hour", "Closing hour (1-24)", default=19, max_len=2),
    Setting("slot_minutes", "Appointment length in minutes", default=30, max_len=3),
)


def _cal_window(day: date, part: str, settings: Dict[str, Any]) -> Tuple[datetime, datetime]:
    open_h = _int_setting(settings, "open_hour", 9, 0, 23)
    close_h = _int_setting(settings, "close_hour", 19, open_h + 1, 24)
    lo, hi = _PARTS.get(part or "any", _PARTS["any"])
    start_h, end_h = max(open_h, lo), min(close_h, hi)
    if start_h >= end_h:
        raise ActionInputError(f"the business is closed in the {part}")
    start = datetime(day.year, day.month, day.day, tzinfo=IST) + timedelta(hours=start_h)
    end = datetime(day.year, day.month, day.day, tzinfo=IST) + timedelta(hours=end_h)
    now = datetime.now(IST)
    if start < now:
        # Next half hour from now, so we never offer a time already gone.
        start = (now + timedelta(minutes=30 - now.minute % 30)).replace(second=0, microsecond=0)
    if start >= end:
        raise ActionInputError("no time left on that day")
    return start, end


def _build_free_slots(args, settings, ctx):
    day = _parse_day(args.get("date", ""))
    start, end = _cal_window(day, args.get("part_of_day") or "any", settings)
    return {
        "items": [_setting(settings, "calendar_id", "primary")],
        "time_min": start.isoformat(),
        "time_max": end.isoformat(),
        "timezone": _setting(settings, "timezone", "Asia/Kolkata"),
    }


def free_slots_from(data: Any, args: Dict[str, Any], settings: Dict[str, Any]) -> List[datetime]:
    """Start times of free gaps long enough for one appointment, at most 3.

    Only intervals under a key that says "free" count, so busy blocks in the
    same response can never be offered as free.
    """
    minutes = _int_setting(settings, "slot_minutes", 30, 10, 240)
    intervals: List[Tuple[datetime, datetime]] = []
    for node in _walk(_maybe_json(data)):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if "free" not in str(key).lower() or not isinstance(value, list):
                continue
            for item in value:
                if not isinstance(item, dict):
                    continue
                s = _parse_dt(item.get("start") or item.get("start_time") or item.get("startTime"))
                e = _parse_dt(item.get("end") or item.get("end_time") or item.get("endTime"))
                if s and e and e > s:
                    intervals.append((s, e))
    out: List[datetime] = []
    for s, e in sorted(set(intervals)):
        # Round up to the next quarter hour: "10:07" is not a time people book.
        extra = (-s.minute) % 15
        cursor = s.replace(second=0, microsecond=0) + timedelta(minutes=extra)
        while cursor + timedelta(minutes=minutes) <= e and len(out) < 12:
            out.append(cursor)
            cursor += timedelta(minutes=max(minutes, 60))
    return sorted(set(out))[:3]


def _speak_free_slots(data, args, settings):
    slots = free_slots_from(data, args, settings)
    if not slots:
        return "No free slot on that day. Offer another day."
    times = ", ".join(_fmt_time(s.hour, s.minute) for s in slots)
    return f"Free on {args.get('date')}: {times}. Ask which one suits the caller."


def _build_book(args, settings, ctx):
    day = _parse_day(args.get("date", ""))
    m = _TIME_RE.match(args.get("time") or "")
    if not m:
        raise ActionInputError("time must be HH:MM, 24-hour")
    h, mi = int(m.group(1)), int(m.group(2))
    start = datetime(day.year, day.month, day.day, h, mi, tzinfo=IST)
    if start < datetime.now(IST):
        raise ActionInputError("that time has already passed")
    open_h = _int_setting(settings, "open_hour", 9, 0, 23)
    close_h = _int_setting(settings, "close_hour", 19, open_h + 1, 24)
    if not (open_h <= h < close_h):
        raise ActionInputError("that time is outside business hours")
    minutes = _int_setting(settings, "slot_minutes", 30, 10, 240)
    name = _clip(args.get("caller_name") or _caller_name(ctx) or "Caller", 80)
    purpose = _clip(args.get("purpose") or "Appointment", 80)
    phone = ctx.get("caller_number") or ""
    return {
        "calendar_id": _setting(settings, "calendar_id", "primary"),
        "summary": f"{purpose} - {name}",
        "description": f"Booked on a phone call by the Sangam agent.\nCaller: {name}\nPhone: {phone}",
        "start_datetime": start.strftime("%Y-%m-%dT%H:%M:%S"),
        "timezone": _setting(settings, "timezone", "Asia/Kolkata"),
        "event_duration_hour": minutes // 60,
        "event_duration_minutes": minutes % 60,
        "send_updates": "none",
        "create_meeting_room": False,
    }


def _speak_book(data, args, settings):
    m = _TIME_RE.match(args.get("time") or "")
    when = _fmt_time(int(m.group(1)), int(m.group(2))) if m else args.get("time")
    return f"Booked for {args.get('date')} at {when}. Confirm the date and time to the caller."


# --------------------------------------------------------------- sheet actions
_SHEET_SETTINGS = (
    Setting("spreadsheet_id", "Spreadsheet ID (from the sheet's link)", required=True, max_len=100),
    Setting("sheet_name", "Tab name", default="Sheet1", max_len=60),
)


def _sheet_range(settings: Dict[str, Any]) -> str:
    tab = str(_setting(settings, "sheet_name", "Sheet1")).replace("'", "")
    return f"'{tab}'!A:Z"


def _build_sheet_row(args, settings, ctx):
    fields = ctx.get("fields") if isinstance(ctx.get("fields"), dict) else {}
    row = [
        datetime.now(IST).strftime("%Y-%m-%d %H:%M"),
        _caller_name(ctx),
        ctx.get("caller_number") or "",
        ctx.get("language") or "",
        _clip(ctx.get("outcome"), 60),
        _clip(ctx.get("summary"), 1000),
        _clip(ctx.get("callback_time"), 60) if ctx.get("callback_requested") else "",
        _clip(json.dumps(fields, ensure_ascii=False), 1000) if fields else "",
    ]
    return {
        "spreadsheetId": settings["spreadsheet_id"],
        "range": _sheet_range(settings),
        "values": [row],
        "valueInputOption": "RAW",
        "insertDataOption": "INSERT_ROWS",
    }


def _build_sheet_lookup(args, settings, ctx):
    return {
        "spreadsheet_id": settings["spreadsheet_id"],
        "range": _sheet_range(settings),
        "query": _clip(args.get("query"), 100),
        "value_render_option": "FORMATTED_VALUE",
    }


def _speak_sheet_lookup(data, args, settings):
    data = _maybe_json(data)
    row: Any = None
    for node in _walk(data):
        if isinstance(node, dict) and isinstance(node.get("row_data") or node.get("row"), (list, dict)):
            row = node.get("row_data") or node.get("row")
            break
    if row is None:
        for node in _walk(data):
            if isinstance(node, list) and node and all(not isinstance(x, (list, dict)) for x in node):
                row = node
                break
    if not row:
        return f"Nothing found for '{args.get('query')}'. Don't guess; offer to have the team call back."
    if isinstance(row, dict):
        text = "; ".join(f"{k}: {v}" for k, v in list(row.items())[:12])
    else:
        text = " | ".join(str(x) for x in row[:12])
    return "Sheet row: " + _clip(text, 400) + ". Read only what the caller asked, exactly as written."


# ------------------------------------------------------------ WhatsApp actions
_WA_SETTINGS = (
    Setting("phone_number_id", "WhatsApp phone number ID", required=True, max_len=40),
    Setting("template_name", "Approved template name", required=True, max_len=80),
    Setting("template_language", "Template language code", default="en", max_len=10),
    Setting("template_variables", "Template variables in order", default="caller_name", max_len=120),
)


def _build_wa_caller(args, settings, ctx):
    to = whatsapp_number(ctx.get("caller_number"))
    if not to:
        raise ActionInputError("no caller number to message")
    return {
        "to_number": to,
        "phone_number_id": str(settings["phone_number_id"]),
        "template_name": settings["template_name"],
        "language_code": _setting(settings, "template_language", "en"),
        "components": _template_components(settings, ctx),
    }


def _build_wa_owner(args, settings, ctx):
    to = whatsapp_number(settings.get("owner_whatsapp"))
    if not to:
        raise ActionInputError("owner WhatsApp number is not set")
    return {**_build_wa_caller(args, settings, {**ctx, "caller_number": "+" + to}), "to_number": to}


def _skip_wa_caller(settings, ctx):
    if ctx.get("opt_out"):
        return "caller opted out"
    if not whatsapp_number(ctx.get("caller_number")):
        return "no caller number"
    return ""


# ---------------------------------------------------------------- CRM actions
def _build_zoho(args, settings, ctx):
    first, last = _split_name(_caller_name(ctx))
    body = {
        "Last_Name": last,
        "First_Name": first or None,
        "Mobile": ctx.get("caller_number") or None,
        "Description": _clip(ctx.get("summary"), 2000) or None,
    }
    if settings.get("lead_source"):
        body["Lead_Source"] = settings["lead_source"]
    return {k: v for k, v in body.items() if v}


def _build_hubspot(args, settings, ctx):
    first, last = _split_name(_caller_name(ctx))
    body = {
        "firstname": first or None,
        "lastname": last,
        "phone": ctx.get("caller_number") or None,
        "message": _clip(ctx.get("summary"), 2000) or None,
        "lifecyclestage": _setting(settings, "lifecycle_stage", "lead"),
    }
    return {k: v for k, v in body.items() if v}


def flag(settings: Dict[str, Any], key: str, default: bool) -> bool:
    v = settings.get(key, default)
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(v)


def _skip_no_contact(settings, ctx):
    if ctx.get("opt_out") and flag(settings, "skip_opt_outs", True):
        return "caller opted out"
    if not ctx.get("caller_number") and not _caller_name(ctx):
        return "no caller details"
    return ""


# ------------------------------------------------------------ Shopify actions
def _build_order(args, settings, ctx):
    num = digits_only(args.get("order_number"))
    if not num or len(num) > 12:
        raise ActionInputError("order_number must be the digits of the order number")
    return {
        "name": f"#{num}",
        "status": "any",
        "limit": 3,
        "fields": "name,phone,customer,shipping_address,financial_status,fulfillment_status,cancelled_at,created_at,total_price,currency",
    }


def order_status_text(data: Any, args: Dict[str, Any], settings: Dict[str, Any], caller: Optional[str]) -> str:
    orders: List[Dict[str, Any]] = []
    for node in _walk(_maybe_json(data)):
        if isinstance(node, dict) and "fulfillment_status" in node and "name" in node:
            orders.append(node)
    if not orders:
        return "No order with that number. Ask the caller to check the number."
    order = orders[0]
    if flag(settings, "verify_phone", True):
        phones = [
            order.get("phone"),
            (order.get("customer") or {}).get("phone") if isinstance(order.get("customer"), dict) else None,
            (order.get("shipping_address") or {}).get("phone") if isinstance(order.get("shipping_address"), dict) else None,
        ]
        if not any(same_phone(p, caller) for p in phones):
            return "That order is not under the number the caller is calling from. Don't share its details."
    if order.get("cancelled_at"):
        state = "cancelled"
    else:
        state = {
            None: "confirmed, not shipped yet",
            "partial": "partly shipped",
            "fulfilled": "shipped",
            "restocked": "returned",
        }.get(order.get("fulfillment_status"), str(order.get("fulfillment_status")))
    pay = order.get("financial_status") or "unknown"
    pay_text = {"pending": "payment pending (cash on delivery)", "paid": "paid"}.get(pay, pay)
    return f"Order {order.get('name')}: {state}, {pay_text}."


# -------------------------------------------------------------------- catalog
ACTIONS: Dict[str, Action] = {
    a.key: a
    for a in (
        Action(
            "calendar_find_free_slots", "googlecalendar", "Check free appointment slots", "live",
            "GOOGLECALENDAR_FIND_FREE_SLOTS",
            "Find up to 3 free appointment times on a day in the business's calendar. Use before booking.",
            params={
                "date": {"type": "string", "description": "Day to check, YYYY-MM-DD (India time)."},
                "part_of_day": {"type": "string", "enum": ["morning", "afternoon", "evening", "any"],
                                "description": "Part of the day the caller prefers."},
            },
            required=("date",), settings=_CAL_SETTINGS,
            build=_build_free_slots, speak=_speak_free_slots,
            summarize=lambda a, c: f"Checked free slots on {a.get('date')}",
        ),
        Action(
            "calendar_book_slot", "googlecalendar", "Book an appointment", "live",
            "GOOGLECALENDAR_CREATE_EVENT",
            "Book an appointment in the business's calendar. Only book a time that calendar_find_free_slots "
            "showed as free and that the caller agreed to.",
            params={
                "date": {"type": "string", "description": "YYYY-MM-DD (India time)."},
                "time": {"type": "string", "description": "Start time, 24-hour HH:MM (India time)."},
                "caller_name": {"type": "string", "maxLength": 80, "description": "Caller's name."},
                "purpose": {"type": "string", "maxLength": 80, "description": "What the appointment is for."},
            },
            required=("date", "time"), settings=_CAL_SETTINGS,
            build=_build_book, speak=_speak_book,
            summarize=lambda a, c: f"Booked {a.get('date')} {a.get('time')} for {a.get('caller_name') or 'caller'}",
        ),
        Action(
            "sheet_lookup", "googlesheets", "Look up a row (price, stock, status)", "live",
            "GOOGLESHEETS_LOOKUP_SPREADSHEET_ROW",
            "Look up one row in the business's sheet by an exact cell value, such as a product name, "
            "item code or booking id. Read back only what the sheet says.",
            params={"query": {"type": "string", "maxLength": 100, "description": "Exact value to find."}},
            required=("query",), settings=_SHEET_SETTINGS,
            build=_build_sheet_lookup, speak=_speak_sheet_lookup,
            summarize=lambda a, c: f"Looked up '{a.get('query')}'",
        ),
        Action(
            "sheet_add_lead", "googlesheets", "Add every caller to a sheet", "after_call",
            "GOOGLESHEETS_SPREADSHEETS_VALUES_APPEND",
            "After the call, add a row: time, name, number, language, outcome, summary, callback time, details.",
            settings=_SHEET_SETTINGS + (Setting("skip_opt_outs", "Skip callers who opted out", default=False),),
            build=_build_sheet_row,
            summarize=lambda a, c: f"Added {_caller_name(c) or c.get('caller_number') or 'caller'} to the sheet",
            skip_if=lambda s, c: "caller opted out" if c.get("opt_out") and flag(s, "skip_opt_outs", False) else "",
        ),
        Action(
            "whatsapp_send_details", "whatsapp", "Send the caller details on WhatsApp now", "live",
            "WHATSAPP_SEND_TEMPLATE_MESSAGE",
            "Send the caller the business's WhatsApp details message (address, brochure or link) right now, "
            "to the number they are calling from. Only if the caller agreed.",
            settings=_WA_SETTINGS,
            build=_build_wa_caller,
            speak=lambda d, a, s: "Sent on WhatsApp to the number they are calling from.",
            summarize=lambda a, c: "Sent WhatsApp details to the caller",
        ),
        Action(
            "whatsapp_send_followup", "whatsapp", "WhatsApp follow-up to the caller", "after_call",
            "WHATSAPP_SEND_TEMPLATE_MESSAGE",
            "After the call, send the caller your approved follow-up template. Skipped if they opted out.",
            settings=_WA_SETTINGS,
            build=_build_wa_caller, skip_if=_skip_wa_caller,
            summarize=lambda a, c: "Sent WhatsApp follow-up to the caller",
        ),
        Action(
            "whatsapp_notify_owner", "whatsapp", "WhatsApp me about each lead", "after_call",
            "WHATSAPP_SEND_TEMPLATE_MESSAGE",
            "After the call, send the owner a lead alert using an approved template.",
            settings=(Setting("owner_whatsapp", "Owner WhatsApp number", required=True, max_len=20),)
            + _WA_SETTINGS[:3]
            + (Setting("template_variables", "Template variables in order",
                       default="caller_name,caller_number,summary", max_len=120),),
            build=_build_wa_owner,
            summarize=lambda a, c: "Sent the owner a lead alert",
        ),
        Action(
            "crm_add_lead_zoho", "zoho", "Add a lead in Zoho CRM", "after_call", "ZOHO_CREATE_LEAD",
            "After the call, create a Zoho CRM lead with the caller's name, number and the call summary.",
            settings=(Setting("lead_source", "Lead source (must exist in Zoho)", max_len=60),
                      Setting("skip_opt_outs", "Skip callers who opted out", default=True)),
            build=_build_zoho, skip_if=_skip_no_contact,
            summarize=lambda a, c: f"Added {_caller_name(c) or 'caller'} to Zoho CRM",
        ),
        Action(
            "crm_add_contact_hubspot", "hubspot", "Add a contact in HubSpot", "after_call", "HUBSPOT_CREATE_CONTACT",
            "After the call, create a HubSpot contact with the caller's name, number and the call summary.",
            settings=(Setting("lifecycle_stage", "Lifecycle stage", default="lead", max_len=40),
                      Setting("skip_opt_outs", "Skip callers who opted out", default=True)),
            build=_build_hubspot, skip_if=_skip_no_contact,
            summarize=lambda a, c: f"Added {_caller_name(c) or 'caller'} to HubSpot",
        ),
        Action(
            "order_status", "shopify", "Tell callers their order status", "live", "SHOPIFY_GET_ORDERS_WITH_FILTERS",
            "Look up a Shopify order by its order number and get its status. Only orders placed with the "
            "number the caller is calling from are shared.",
            params={"order_number": {"type": "string", "maxLength": 20, "description": "Order number, digits only."}},
            required=("order_number",),
            settings=(Setting("verify_phone", "Only share orders placed with the caller's number", default=True),),
            build=_build_order,
            summarize=lambda a, c: f"Checked order {a.get('order_number')}",
        ),
    )
}

# Order status needs the caller's number to check ownership, so its speaker is
# wired in runtime.py where the call context is available.

# Words a caller hears straight away when the agent starts a live action, so a
# slow app never means dead air. Neutral gender, one line per call language.
FILLERS: Dict[str, str] = {
    "en": "One moment, I'm checking.",
    "hi": "बस एक पल, देख रहे हैं।",
    "te": "ఒక్క క్షణం, చూస్తున్నాను.",
    "ta": "ஒரு நிமிடம், பார்க்கிறேன்.",
    "kn": "ಒಂದು ಕ್ಷಣ, ನೋಡುತ್ತಿದ್ದೇನೆ.",
    "ml": "ഒരു നിമിഷം, നോക്കുകയാണ്.",
    "mr": "एक क्षण, पाहत आहोत.",
    "bn": "এক মুহূর্ত, দেখছি।",
    "gu": "એક ક્ષણ, જોઈ રહ્યા છીએ.",
    "pa": "ਇੱਕ ਪਲ, ਦੇਖ ਰਹੇ ਹਾਂ।",
    "od": "ଗୋଟିଏ ମୁହୂର୍ତ୍ତ, ଦେଖୁଛୁ।",
}


def filler_for(language: Optional[str]) -> str:
    code = (language or "en").lower().split("-")[0].replace("or", "od")
    return FILLERS.get(code, FILLERS["en"])


def validate_args(action: Action, args: Any) -> Dict[str, Any]:
    """Check the LLM's arguments against the action's small schema."""
    if not isinstance(args, dict):
        raise ActionInputError("arguments must be an object")
    clean: Dict[str, Any] = {}
    for name, spec in action.params.items():
        if name not in args or args[name] in (None, ""):
            continue
        value = args[name]
        if not isinstance(value, (str, int, float)):
            raise ActionInputError(f"{name} must be text")
        value = str(value).strip()
        if len(value) > int(spec.get("maxLength", 100)):
            raise ActionInputError(f"{name} is too long")
        if "enum" in spec and value not in spec["enum"]:
            raise ActionInputError(f"{name} must be one of {', '.join(spec['enum'])}")
        clean[name] = value
    missing = [r for r in action.required if r not in clean]
    if missing:
        raise ActionInputError("missing " + ", ".join(missing))
    return clean


def validate_settings(action: Action, raw: Any) -> Dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ActionInputError("settings must be an object")
    known = {s.key: s for s in action.settings}
    clean: Dict[str, Any] = {}
    for key, value in raw.items():
        spec = known.get(key)
        if spec is None:
            raise ActionInputError(f"unknown setting {key}")
        if value in (None, ""):
            continue
        if isinstance(value, bool):
            clean[key] = value
            continue
        if not isinstance(value, (str, int, float)):
            raise ActionInputError(f"{key} must be text")
        text = str(value).strip()
        if len(text) > spec.max_len:
            raise ActionInputError(f"{key} is too long")
        clean[key] = text
    return clean


def missing_settings(action: Action, settings: Dict[str, Any]) -> List[str]:
    return [s.key for s in action.settings if s.required and settings.get(s.key) in (None, "")]


def with_defaults(action: Action, settings: Dict[str, Any]) -> Dict[str, Any]:
    out = {s.key: s.default for s in action.settings if s.default is not None}
    out.update(settings or {})
    return out


def openai_schema(action: Action) -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": action.key,
            "description": action.description,
            "parameters": {
                "type": "object",
                "properties": {k: dict(v) for k, v in action.params.items()},
                "required": list(action.required),
                "additionalProperties": False,
            },
        },
    }

"""Canned Composio tool results for fixture mode (no key, or USE_FIXTURES=true).

Shapes follow the real tools closely enough that the speak/summary code runs
the same way it does live. Nothing here reaches a real app.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict

FIXTURE_ORDER_PHONE = "+919876543210"


def fixture_result(tool_slug: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    data: Any
    if tool_slug == "GOOGLECALENDAR_FIND_FREE_SLOTS":
        start = datetime.fromisoformat(arguments["time_min"])
        data = {
            "free_slots": [{"start": start.isoformat(), "end": (start + timedelta(hours=2)).isoformat()}],
            "busy": [{"start": (start + timedelta(hours=2)).isoformat(), "end": arguments["time_max"]}],
        }
    elif tool_slug == "GOOGLECALENDAR_CREATE_EVENT":
        data = {"response_data": {"id": "evt_fixture", "status": "confirmed"}}
    elif tool_slug == "GOOGLESHEETS_LOOKUP_SPREADSHEET_ROW":
        data = {"found": True, "row_data": {"Item": arguments.get("query"), "Price": "Rs 450", "In stock": "12"}}
    elif tool_slug == "GOOGLESHEETS_SPREADSHEETS_VALUES_APPEND":
        data = {"updates": {"updatedRows": 1}}
    elif tool_slug == "WHATSAPP_SEND_TEMPLATE_MESSAGE":
        data = {"messages": [{"id": "wamid.fixture"}]}
    elif tool_slug == "ZOHO_CREATE_LEAD":
        data = {"data": [{"code": "SUCCESS", "details": {"id": "zoho_fixture"}}]}
    elif tool_slug == "HUBSPOT_CREATE_CONTACT":
        data = {"id": "hubspot_fixture"}
    elif tool_slug == "SHOPIFY_GET_ORDERS_WITH_FILTERS":
        data = {
            "orders": [
                {
                    "name": arguments.get("name"),
                    "phone": FIXTURE_ORDER_PHONE,
                    "financial_status": "pending",
                    "fulfillment_status": "fulfilled",
                    "cancelled_at": None,
                }
            ]
        }
    else:
        data = {}
    return {"successful": True, "data": data, "error": None, "log_id": "log_fixture"}

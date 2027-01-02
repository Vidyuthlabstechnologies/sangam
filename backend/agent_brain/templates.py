"""Job templates for step 2 of the agent builder.

Each template is a starting script the business edits, the outcomes the agent
records, and the connectors that usually help. `{business}` is filled in.
"""
from __future__ import annotations

from typing import Any

TEMPLATES: dict[str, dict[str, Any]] = {
    "receptionist": {
        "title": "Receptionist",
        "description": "Answers calls, gives information, takes messages and books visits.",
        "direction": "inbound",
        "instructions": (
            "You answer phone calls for {business}. Find out what the caller needs in one short "
            "question. Answer from the facts and the business information only. If they want to "
            "visit or book, collect their name, what they need and a preferred time. If you "
            "cannot answer, offer to connect them to the team or take a message for a callback."
        ),
        "outcomes": ["answered", "booked", "message_taken", "transferred", "wrong_number"],
        "connectors": ["googlecalendar", "googlesheets", "whatsapp"],
    },
    "lead_qualifier": {
        "title": "Lead qualifier",
        "description": "Calls new enquiries, finds out what they need and how soon, and books a follow-up.",
        "direction": "outbound",
        "instructions": (
            "You call people who enquired with {business}. Confirm they enquired, then ask, one "
            "at a time: what they are looking for, their budget, and how soon they need it. If "
            "they are interested, offer a visit or a call with the team and agree a time. Thank "
            "them and end politely if they are not interested."
        ),
        "outcomes": ["interested", "booked", "not_interested", "callback", "wrong_number"],
        "connectors": ["googlesheets", "zoho_crm", "hubspot", "googlecalendar"],
    },
    "appointment": {
        "title": "Appointment booking and reminders",
        "description": "Books, confirms, moves or cancels appointments.",
        "direction": "both",
        "instructions": (
            "You book and confirm appointments for {business}. For a new booking, ask what it is "
            "for and the preferred day and time, check a free slot, then repeat the booking back "
            "in one sentence before confirming. For a reminder call, confirm the existing time, "
            "and offer to move it if it no longer works."
        ),
        "outcomes": ["booked", "confirmed", "rescheduled", "cancelled", "no_decision"],
        "connectors": ["googlecalendar", "whatsapp"],
    },
    "collections": {
        "title": "Payment reminders",
        "description": "Politely reminds customers of a due payment and records when they will pay.",
        "direction": "outbound",
        "instructions": (
            "You remind customers of {business} about a payment that is due. Confirm you are "
            "speaking to the right person before mentioning any amount. State the amount and due "
            "date exactly as given. Ask when they can pay and offer the payment link. Be polite "
            "and patient: never threaten, shame, or talk about consequences, never call anyone "
            "else about the debt, and if they dispute it, record that and offer a callback from "
            "the team. If they ask you to stop calling, agree and record it."
        ),
        "outcomes": ["paid", "promised_to_pay", "disputed", "not_reachable", "wrong_person"],
        "connectors": ["razorpay_link", "whatsapp", "googlesheets"],
    },
    "survey": {
        "title": "Feedback survey",
        "description": "Asks a few short questions after a visit or a purchase.",
        "direction": "outbound",
        "instructions": (
            "You call customers of {business} for short feedback. Ask if they have one minute. "
            "Ask the questions below one at a time, and accept short answers. Thank them at the "
            "end. If they had a problem, apologise and offer a callback from the team.\n"
            "Questions:\n1. How would you rate your experience from 1 to 5?\n2. What could we do better?"
        ),
        "outcomes": ["completed", "partial", "declined", "complaint"],
        "connectors": ["googlesheets"],
    },
    "order_status": {
        "title": "Order and delivery updates",
        "description": "Tells customers where their order is and takes delivery preferences.",
        "direction": "both",
        "instructions": (
            "You help customers of {business} with their orders. Ask for the order number or the "
            "phone number used, look up the status, and tell them in one sentence. If it is "
            "delayed, apologise and give the new date only if the lookup gives one. For returns "
            "or complaints, connect them to the team."
        ),
        "outcomes": ["status_given", "rescheduled", "complaint", "transferred"],
        "connectors": ["googlesheets", "shopify", "whatsapp"],
    },
}

CUSTOM_OUTCOMES = ["answered", "interested", "not_interested", "booked", "callback", "wrong_number"]


def get(template_id: str | None) -> dict[str, Any] | None:
    return TEMPLATES.get((template_id or "").strip().lower())


def outcomes_for(template_id: str | None) -> list[str]:
    t = get(template_id)
    base = list(t["outcomes"]) if t else list(CUSTOM_OUTCOMES)
    for extra in ("transferred", "opted_out", "other"):
        if extra not in base:
            base.append(extra)
    return base


def public_list() -> list[dict[str, Any]]:
    return [
        {
            "id": tid,
            "title": t["title"],
            "description": t["description"],
            "direction": t["direction"],
            "instructions": t["instructions"],
            "outcome_fields": t["outcomes"],
            "suggested_connectors": t["connectors"],
        }
        for tid, t in TEMPLATES.items()
    ]

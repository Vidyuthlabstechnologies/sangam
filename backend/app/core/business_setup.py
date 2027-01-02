"""Signup details: reading a document into them, checking them, and turning the
owner's handover choices into what an agent is told.
"""
from __future__ import annotations

import io
import logging
import re
import zipfile
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.document_intelligence import DocumentIntelligence
from app.core.sarvam import SarvamAI
from app.models.business_setup import BusinessSetup

logger = logging.getLogger("sangam.onboarding")

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_DOCUMENTS_KEPT = 20

_GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_UDYAM = re.compile(r"\bUDYAM-[A-Z]{2}-\d{2}-\d{7}\b")
_CIN = re.compile(r"\b[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}\b")
# Aadhaar (12 digits) and the 16-digit virtual id, however they are spaced.
_AADHAAR = re.compile(r"(?<!\d)(?:\d[\s\-\u200b\u2010-\u2015]*){11}(?:(?:\d[\s\-\u200b\u2010-\u2015]*){4})?\d(?!\d)")

_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_is_valid(value: str) -> bool:
    """Format and check digit of a GSTIN."""
    if not _GSTIN.fullmatch(value or ""):
        return False
    total = 0
    for i, ch in enumerate(value[:14]):
        product = _GST_CHARS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _GST_CHARS[(36 - total % 36) % 36] == value[14]


def mask_pan(value: str) -> str:
    return f"{value[:3]}XXXXX{value[-2:]}" if value else ""


def hide_aadhaar(text: str) -> str:
    return _AADHAAR.sub("[number removed]", text or "")


def find_identifiers(text: str) -> dict[str, str]:
    """Registration numbers printed in a document, read by pattern, not by a model."""
    upper = (text or "").upper()
    found: dict[str, str] = {}
    gstin = next((m for m in _GSTIN.findall(upper) if gstin_is_valid(m)), None)
    if gstin:
        found["gstin"] = gstin
    udyam = _UDYAM.search(upper)
    if udyam:
        found["udyam"] = udyam.group()
    cin = _CIN.search(upper)
    if cin:
        found["cin"] = cin.group()
    pan = _PAN.search(upper)
    if pan:
        found["pan_masked"] = mask_pan(pan.group())
    return found


READ_PROMPT = """You read an Indian business document (GST certificate, Udyam certificate, incorporation certificate, shop licence, visiting card, brochure or menu).
Return ONLY JSON with these keys, using null when the document does not say:
"kind" (gst|udyam|incorporation|licence|visiting_card|brochure|other), "business_name", "legal_name", "business_type" (individual|proprietor|company), "address", "what_you_sell" (one short sentence), "opening_hours", "website".
Copy values exactly. Never invent one."""

_READ_KEYS = ("business_name", "legal_name", "business_type", "address", "what_you_sell", "opening_hours", "website")


def _as_upload(data: bytes, filename: str) -> tuple[bytes, str]:
    """The file as the digitiser takes it: a PDF as is, photos zipped as pages."""
    if data[:5] == b"%PDF-":
        return data, "document.pdf"
    if data[:3] == b"\xff\xd8\xff":
        page = "page1.jpg"
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        page = "page1.png"
    else:
        raise ValueError("Upload a PDF, or a JPG or PNG photo of the document")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(page, data)
    return out.getvalue(), "pages.zip"


async def read_document(session: AsyncSession, data: bytes, filename: str) -> dict[str, Any]:
    """{kind, fields} from one document. Nothing is stored. Raises ValueError or RuntimeError."""
    if not data:
        raise ValueError("The file is empty")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError("Keep the file under 10 MB")
    upload, name = _as_upload(data, filename)
    sarvam = SarvamAI()
    job = await sarvam.vision_extract(document_data=upload, filename=name, language_code="en-IN")
    text = await DocumentIntelligence(session, sarvam=sarvam)._poll_for_output(job.job_id)
    if not text.strip():
        raise ValueError("We could not read any text. Take a clearer photo.")
    text = hide_aadhaar(text)
    fields = find_identifiers(text)
    text = _PAN.sub("[PAN removed]", text)
    kind = "other"
    try:
        result = await sarvam.llm_complete(
            messages=[{"role": "system", "content": READ_PROMPT}, {"role": "user", "content": text[:12000]}],
            temperature=0.1,
            max_tokens=4096,
        )
        parsed = DocumentIntelligence._parse_json(result.content)
        if parsed.get("kind") in ("gst", "udyam", "incorporation", "licence", "visiting_card", "brochure"):
            kind = parsed["kind"]
        for key in _READ_KEYS:
            value = parsed.get(key)
            if isinstance(value, str) and value.strip():
                fields[key] = _PAN.sub("[PAN removed]", hide_aadhaar(value.strip()))[:300]
    except Exception:
        # The registration numbers above are still worth having.
        logger.warning("The document's text could not be structured")
    if fields.get("business_type") not in (None, "individual", "proprietor", "company"):
        fields.pop("business_type")
    return {"kind": kind, "fields": fields}


# ----------------------------------------------------------------- the record
DETAIL_KEYS = ("business_name", "what_you_sell", "who_buys", "cities", "goal", "price_policy",
               "opening_hours", "website", "languages")
LEGAL_KEYS = ("business_type", "legal_name", "gstin", "udyam", "cin", "pan_masked", "address")


async def get(session: AsyncSession, tenant_id: str) -> BusinessSetup | None:
    return await session.scalar(select(BusinessSetup).where(BusinessSetup.tenant_id == tenant_id))


async def get_or_new(session: AsyncSession, tenant_id: str) -> BusinessSetup:
    row = await get(session, tenant_id)
    if row is None:
        row = BusinessSetup(tenant_id=tenant_id, details={}, legal={}, handoff={}, documents=[])
        session.add(row)
    return row


def fill_empty(row: BusinessSetup, fields: dict[str, str]) -> list[str]:
    """Put what a document said into blanks only. Returns the names filled."""
    details, legal = dict(row.details or {}), dict(row.legal or {})
    filled = []
    for key, value in fields.items():
        target = details if key in DETAIL_KEYS else legal if key in LEGAL_KEYS else None
        if target is not None and value and not target.get(key):
            target[key] = value
            filled.append(key)
    row.details, row.legal = details, legal
    return sorted(filled)


def _words(value: str) -> set[str]:
    skip = {"pvt", "private", "ltd", "limited", "llp", "the", "and", "m", "s", "co"}
    return {w for w in re.findall(r"\w+", (value or "").lower()) if w not in skip}


def warnings(row: BusinessSetup) -> list[str]:
    details, legal = row.details or {}, row.legal or {}
    out = []
    shop, registered = _words(details.get("business_name", "")), _words(legal.get("legal_name", ""))
    if shop and registered and not shop & registered:
        out.append(
            f"Your business name and the name on your document ({legal['legal_name']}) differ. "
            "The phone provider may ask for proof that they are the same business."
        )
    gstin = legal.get("gstin")
    if gstin and not gstin_is_valid(gstin):
        out.append("The GSTIN does not look right. Check it against your certificate.")
    return out


def missing(row: BusinessSetup | None) -> list[str]:
    """What is still needed before an agent and a number can be set up."""
    details = (row.details or {}) if row else {}
    legal = (row.legal or {}) if row else {}
    handoff = (row.handoff or {}) if row else {}
    out = [k for k in ("business_name", "what_you_sell") if not details.get(k)]
    if not any(legal.get(k) for k in ("gstin", "udyam", "cin", "pan_masked")):
        out.append("registration_document")
    if not handoff:
        out.append("handoff")
    return out


def out(row: BusinessSetup | None) -> dict[str, Any]:
    return {
        "details": (row.details or {}) if row else {},
        "legal": (row.legal or {}) if row else {},
        "handoff": (row.handoff or {}) if row else {},
        "documents": (row.documents or []) if row else [],
        "missing": missing(row),
        "warnings": warnings(row) if row else [],
    }


# ------------------------------------------------------- what the agent is told
_DEFAULT_EMERGENCIES = "someone is hurt or in danger, or the caller says it cannot wait"


def handover_for(handoff: dict[str, Any]) -> dict[str, Any]:
    """The agent fields that carry out the owner's handover choice.

    Emergencies go straight to a person; everything else becomes a message.
    """
    people = handoff.get("people") or []
    forward = bool(handoff.get("forward_emergencies", True)) and bool(people)
    if not forward:
        return {
            "handover_mode": "emergency_only",
            "transfer_number": None,
            "handover_rules": "Never forward a call. Take the caller's message and say the team will call back. "
                              "If a life may be at risk, tell the caller to ring 112.",
        }
    examples = "; ".join(e.strip() for e in handoff.get("emergency_examples") or [] if e.strip())
    rules = (
        f"Forward the call only for an emergency, such as: {(examples or _DEFAULT_EMERGENCIES)[:600]}. "
        "If you are unsure whether it is one, forward it. If a life may be at risk, first tell the caller "
        "to ring 112. For anything else do not forward: take the message and say the team will call back."
    )
    return {"handover_mode": "emergency_only", "transfer_number": people[0]["phone"], "handover_rules": rules[:1000]}


def context(row: BusinessSetup | None) -> str:
    """The signup details as lines an agent can be written from."""
    if row is None:
        return ""
    labels = {"what_you_sell": "What we sell", "who_buys": "Our customers", "cities": "Where",
              "goal": "What the call should get", "price_policy": "About prices",
              "opening_hours": "Opening hours", "website": "Website"}
    details = row.details or {}
    lines = [f"{label}: {details[key]}" for key, label in labels.items() if details.get(key)]
    return "\n".join(lines)

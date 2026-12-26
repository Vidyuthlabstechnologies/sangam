"""Subscription plans.

Prices the owner confirmed on 26 Dec 2026, monthly, in paise, excluding GST.
Agent counts, campaign access and minute rollover were NOT confirmed, so they
are plain fields here and can be changed without code via PLAN_OVERRIDES_JSON,
for example ``{"starter": {"max_agents": 2}, "growth": {"campaigns": true}}``.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Dict, List, Optional

from app.config import settings

logger = logging.getLogger("sangam.plans")

GST_PERCENT = 18


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    monthly_price_paise: int
    included_minutes: int
    overage_paise_per_minute: int
    setup_fee_paise: int
    max_agents: int
    campaigns: bool
    recommended: bool = False
    rank: int = 0
    features: list[str] = field(default_factory=list)

    def to_public(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("rank")
        d.update(
            monthly_price_inr=self.monthly_price_paise // 100,
            setup_fee_inr=self.setup_fee_paise // 100,
            overage_inr_per_minute=self.overage_paise_per_minute / 100,
            # Field names the Android contract uses.
            price_paise_month=self.monthly_price_paise,
            minutes_included=self.included_minutes,
            agents_included=self.max_agents,
            features=self.features or default_features(self),
        )
        return d


def default_features(p: Plan) -> list[str]:
    agents = "1 voice agent" if p.max_agents == 1 else f"{p.max_agents} voice agents"
    out = [
        f"{p.included_minutes:,} call minutes a month",
        f"Rs {p.overage_paise_per_minute / 100:g} a minute after that",
        agents,
        "11 Indian languages",
        "Call recordings and transcripts",
        "App connectors",
    ]
    out.append("Bulk calling campaigns" if p.campaigns else "Single calls (campaigns from Growth)")
    return out


_DEFAULTS: dict[str, Plan] = {
    "starter": Plan(
        id="starter", name="Starter", rank=1,
        monthly_price_paise=7_999_00, included_minutes=600, overage_paise_per_minute=15_00,
        setup_fee_paise=9_999_00, max_agents=1, campaigns=False,
    ),
    "growth": Plan(
        id="growth", name="Growth", rank=2, recommended=True,
        monthly_price_paise=19_999_00, included_minutes=1_700, overage_paise_per_minute=13_00,
        setup_fee_paise=19_999_00, max_agents=3, campaigns=True,
    ),
    "business": Plan(
        id="business", name="Business", rank=3,
        monthly_price_paise=49_999_00, included_minutes=4_500, overage_paise_per_minute=12_00,
        setup_fee_paise=39_999_00, max_agents=10, campaigns=True,
    ),
}

_ALLOWED = {
    "name", "monthly_price_paise", "included_minutes", "overage_paise_per_minute",
    "setup_fee_paise", "max_agents", "campaigns", "recommended", "features",
}


def all_plans() -> list[Plan]:
    plans = dict(_DEFAULTS)
    raw = (settings.plan_overrides_json or "").strip()
    if raw:
        try:
            overrides = json.loads(raw)
            for pid, changes in overrides.items():
                if pid in plans and isinstance(changes, dict):
                    clean = {k: v for k, v in changes.items() if k in _ALLOWED}
                    plans[pid] = replace(plans[pid], **clean)
        except (ValueError, TypeError):
            logger.error("PLAN_OVERRIDES_JSON is not valid JSON; using default plans")
    return sorted(plans.values(), key=lambda p: p.rank)


def get_plan(plan_id: str | None) -> Plan | None:
    for p in all_plans():
        if p.id == plan_id:
            return p
    return None


def catalog() -> dict[str, Any]:
    return {
        "currency": "INR",
        "gst_percent": GST_PERCENT,
        "prices_exclude_gst": True,
        "rollover_unused_minutes": settings.billing_rollover_minutes,
        "plans": [p.to_public() for p in all_plans()],
    }

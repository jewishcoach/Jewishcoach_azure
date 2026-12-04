"""
Pydantic schemas for billing and subscription management
"""
from pydantic import BaseModel, ConfigDict, Field
from typing import Optional, Literal
from datetime import datetime, timezone
from enum import Enum


class PlanType(str, Enum):
    """Subscription plan types"""
    BASIC = "basic"
    PREMIUM = "premium"
    PRO = "pro"


class SubscriptionStatus(str, Enum):
    """Subscription status"""
    ACTIVE = "active"
    CANCELED = "canceled"
    EXPIRED = "expired"
    TRIAL = "trial"


# Plan Definitions
PLAN_LIMITS = {
    "basic": {
        "name_he": "בסיסי",
        "name_en": "Basic",
        "price": 0,
        "currency": "ILS",
        # Total user-message quota (all-time); JSON key kept as messages_per_month for compatibility.
        # 100 for users who signed up from Dec 4 2026 (the user's decision); users from before keep
        # LEGACY_FREE_MESSAGES (200, decided Nov 8) — see free_messages_cap().
        "messages_per_month": 100,
        # תמלול קולי: ללא הגבלה זמנית לכל התוכניות (עד להודעה חדשה)
        "speech_minutes_per_month": -1,
        "features": {
            "coaching_phases": ["Situation", "Gap"],
            "journal_access": True,
            "advanced_tools": False,
            "priority_support": False
        }
    },
    "premium": {
        # one-time payment of 89 ₪ for 1,000 more messages ("כ-10 תהליכי אימון מלאים"), can be bought again —
        # the user's decision Nov 8 (it was unlimited before). The paid allowance lives on the user
        # (preferences["paid_messages_limit"]); the -1 below stays for coupon-granted Premium (BSD100 etc.).
        "name_he": "מאמן אישי, תמיד איתך",
        "name_en": "Your personal coach, always with you",
        "price": 89,
        "currency": "ILS",
        "messages_per_month": -1,  # coupon-granted Premium stays unlimited; a payment adds PAID_PACK_MESSAGES
        "speech_minutes_per_month": -1,
        "features": {
            "coaching_phases": "all",  # All 9 phases
            "journal_access": True,
            "advanced_tools": True,
            "priority_support": False
        }
    },
    "pro": {
        "name_he": "מקצועי",
        "name_en": "Pro",
        "price": 249,
        "currency": "ILS",
        "messages_per_month": -1,  # Unlimited
        "speech_minutes_per_month": -1,  # Unlimited
        "features": {
            "coaching_phases": "all",
            "journal_access": True,
            "advanced_tools": True,
            "priority_support": True,
            "advanced_reports": True,
            "api_access": True
        }
    }
}

# Messages one PayMe payment adds, counted from the moment of payment (what was left is kept).
PAID_PACK_MESSAGES = 1000

# Shown in billing catalog / PayMe upgrade UI only. "pro" stays in PLAN_LIMITS for legacy subscribers & coupons.
BILLING_PLANS_IN_CATALOG: tuple[str, ...] = ("basic", "premium")


# Per-account message quota overrides (same numeric semantics as plan caps). Keys use quota_email_key().
MESSAGE_LIMIT_OVERRIDES_BY_EMAIL: dict[str, int] = {
    "mormay11@gmail.com": 10_000,  # mor.may11@gmail.com — Gmail ignores dots in local part
    "ishaimeisels@gmail.com": -1,  # Admin — unlimited
}

# When Clerk has not synced a real email yet, user.email may be "{clerk_id}@clerk.temp" — overrides by clerk_id still apply.
MESSAGE_LIMIT_OVERRIDES_BY_CLERK_ID: dict[str, int] = {
    "user_3BeVDVjqPMZCyHr3H4dWPyiileW": 10_000,
}


def quota_email_key(email: Optional[str]) -> str:
    """
    Stable key for quota overrides: lowercase, strip; Gmail/Googlemail: dots removed from local part.
    """
    raw = (email or "").strip().lower()
    if "@" not in raw:
        return raw
    local, _, domain = raw.partition("@")
    if domain in ("gmail.com", "googlemail.com"):
        local = local.replace(".", "")
    return f"{local}@{domain}"


# Free-plan cap by sign-up date (user's decision Dec 4 2026): new users get PLAN_LIMITS["basic"] (100),
# users created before this moment keep the 200 they were promised.
FREE_MESSAGES_NEW_CAP_SINCE = datetime(2026, 12, 4, 12, 5, tzinfo=timezone.utc)
LEGACY_FREE_MESSAGES = 200


def free_messages_cap(created_at: Optional[datetime]) -> int:
    """Free (basic) total message cap for a user who signed up at created_at (None = an old row → legacy)."""
    if created_at is None:
        return LEGACY_FREE_MESSAGES
    if created_at.tzinfo is None:  # naive values in the DB are UTC
        created_at = created_at.replace(tzinfo=timezone.utc)
    if created_at < FREE_MESSAGES_NEW_CAP_SINCE:
        return LEGACY_FREE_MESSAGES
    return PLAN_LIMITS["basic"]["messages_per_month"]


def effective_messages_per_month(
    *,
    email: Optional[str],
    plan_key: str,
    clerk_id: Optional[str] = None,
    coupon_messages_limit: Optional[int] = None,
    is_admin: bool = False,
    paid_messages_limit: Optional[int] = None,
    created_at: Optional[datetime] = None,
) -> int:
    """Resolved total message quota (all-time user messages). Name kept for API/helpers compatibility."""
    if is_admin:  # the admin row may hold a Clerk placeholder email, so the email override missed it (Nov 8)
        return -1
    if paid_messages_limit is not None:  # bought 1,000-message packs; a bigger coupon cap still wins
        if coupon_messages_limit == -1:
            return -1
        return max(paid_messages_limit, coupon_messages_limit or 0)
    if coupon_messages_limit is not None:
        return coupon_messages_limit
    plan_limits = PLAN_LIMITS.get(plan_key, PLAN_LIMITS["basic"])
    plan_cap = plan_limits["messages_per_month"]
    if plan_cap == -1:
        return -1
    cid = (clerk_id or "").strip()
    if cid in MESSAGE_LIMIT_OVERRIDES_BY_CLERK_ID:
        return MESSAGE_LIMIT_OVERRIDES_BY_CLERK_ID[cid]
    key = quota_email_key(email)
    if key in MESSAGE_LIMIT_OVERRIDES_BY_EMAIL:
        return MESSAGE_LIMIT_OVERRIDES_BY_EMAIL[key]
    if plan_limits is PLAN_LIMITS["basic"]:
        return free_messages_cap(created_at)
    return plan_cap


# ============================================================================
# REQUEST SCHEMAS
# ============================================================================

class PayMeSubscribeRequest(BaseModel):
    """Complete subscription payment after PayMe Hosted Fields tokenize()."""
    plan: Literal["premium"]
    buyer_token: str = Field(..., min_length=6)
    payer_first_name: str = Field("", max_length=120)
    payer_last_name: str = Field("", max_length=120)
    payer_email: str = Field("", max_length=320)
    payer_phone: str = Field("", max_length=40)
    payer_social_id: str = Field("", max_length=20)


class CouponRedeemRequest(BaseModel):
    """Request to redeem a coupon"""
    code: str = Field(..., description="Promotional coupon code"),


class CreateCheckoutSessionRequest(BaseModel):
    """Request to create Stripe checkout session"""
    plan: PlanType
    success_url: str
    cancel_url: str


class CancelSubscriptionRequest(BaseModel):
    """Request to cancel subscription"""
    cancel_at_period_end: bool = True  # If False, cancel immediately


# ============================================================================
# RESPONSE SCHEMAS
# ============================================================================

class PlanInfo(BaseModel):
    """Plan information"""
    id: str
    name_he: str
    name_en: str
    price: int
    currency: str
    messages_per_month: int
    speech_minutes_per_month: int
    features: dict

    model_config = ConfigDict(from_attributes=True)


class SubscriptionResponse(BaseModel):
    """Subscription details"""
    id: int
    user_id: int
    plan: str
    status: str
    current_period_start: Optional[datetime]
    current_period_end: Optional[datetime]
    cancel_at_period_end: bool
    coupon_code: Optional[str]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UsageResponse(BaseModel):
    """Current usage statistics"""
    period_start: datetime
    period_end: datetime
    messages_used: int
    messages_limit: int
    speech_minutes_used: int
    speech_minutes_limit: int
    plan: str

    model_config = ConfigDict(from_attributes=True)


class CouponResponse(BaseModel):
    """Coupon information"""
    code: str
    plan_granted: str
    duration_days: Optional[int]
    description: Optional[str]
    is_active: bool

    model_config = ConfigDict(from_attributes=True)


class PayMeCheckoutClientConfig(BaseModel):
    """Browser Hosted Fields — same shape as GET /payme/checkout-config (also embedded in /overview)."""
    merchant_public_key: str
    test_mode: bool
    checkout_js_url: str = "https://cdn.payme.io/hf/v1/hostedfields.js"


class BillingOverviewResponse(BaseModel):
    """Complete billing overview"""
    current_plan: str
    subscription: Optional[SubscriptionResponse]
    usage: UsageResponse
    available_plans: list[PlanInfo]
    has_active_coupon: bool
    coupon_code: Optional[str]
    payme_checkout: Optional[PayMeCheckoutClientConfig] = None

    model_config = ConfigDict(from_attributes=True)




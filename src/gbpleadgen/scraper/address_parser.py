"""India-aware address parsing: PIN code regex (6-digit), best-effort
district/city extraction, raw fallback.

This is deliberately conservative - Indian addresses on Google Maps are
extremely inconsistent in format (comma-separated free text, no reliable
field boundaries), so we extract what we can with high confidence (PIN
code via strict regex) and make a best-effort pass at city/district/state
from comma-segmented tokens, always preserving the raw string so nothing
is lost if structured extraction misses.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Indian PIN codes are exactly 6 digits, first digit 1-9 (never 0).
PIN_CODE_RE = re.compile(r"\b([1-9][0-9]{5})\b")

# The 28 states + 8 union territories, used for best-effort state detection
# from the tail of a comma-segmented address.
INDIAN_STATES_AND_UTS: set[str] = {
    "andhra pradesh", "arunachal pradesh", "assam", "bihar", "chhattisgarh",
    "goa", "gujarat", "haryana", "himachal pradesh", "jharkhand",
    "karnataka", "kerala", "madhya pradesh", "maharashtra", "manipur",
    "meghalaya", "mizoram", "nagaland", "odisha", "punjab", "rajasthan",
    "sikkim", "tamil nadu", "telangana", "tripura", "uttar pradesh",
    "uttarakhand", "west bengal",
    "andaman and nicobar islands", "chandigarh",
    "dadra and nagar haveli and daman and diu", "delhi", "jammu and kashmir",
    "ladakh", "lakshadweep", "puducherry",
}


@dataclass
class ParsedAddress:
    raw: str
    pin_code: str | None = None
    district: str | None = None
    city: str | None = None
    state: str | None = None


def extract_pin_code(address_raw: str) -> str | None:
    """Extract a 6-digit Indian PIN code. Prefers a match at/near the end of
    the string (PIN codes are conventionally the last token), but falls
    back to the first match anywhere in the string."""
    if not address_raw:
        return None
    matches = PIN_CODE_RE.findall(address_raw)
    if not matches:
        return None
    return matches[-1]


def _clean_token(token: str) -> str:
    return re.sub(r"\s+", " ", token).strip(" .,-")


def parse_address(address_raw: str | None) -> ParsedAddress:
    """Best-effort India-aware address parse. Always returns raw text even
    when structured fields can't be confidently extracted (raw fallback
    per the plan's requirement)."""
    if not address_raw:
        return ParsedAddress(raw="")

    raw = address_raw.strip()
    pin_code = extract_pin_code(raw)

    # Remove the PIN code from the tail before comma-splitting, so it
    # doesn't pollute the last segment used for state detection.
    working = raw
    if pin_code:
        working = re.sub(r"\b" + re.escape(pin_code) + r"\b", "", working)

    segments = [_clean_token(s) for s in working.split(",") if _clean_token(s)]

    state: str | None = None
    district: str | None = None
    city: str | None = None

    if segments:
        # State is usually the last or second-to-last comma segment.
        for candidate in reversed(segments[-2:]):
            if candidate.lower() in INDIAN_STATES_AND_UTS:
                state = candidate
                break

        # Remove the state segment (if found) before guessing city/district.
        remaining = [s for s in segments if s != state]

        if remaining:
            # Heuristic: last remaining segment is the district (often the
            # postal-district / city name Google shows just before the
            # state), the one before it (if present and distinct) is the
            # more granular city/locality.
            district = remaining[-1]
            if len(remaining) >= 2:
                city = remaining[-2]
            else:
                city = remaining[-1]

    return ParsedAddress(
        raw=raw,
        pin_code=pin_code,
        district=district,
        city=city,
        state=state,
    )

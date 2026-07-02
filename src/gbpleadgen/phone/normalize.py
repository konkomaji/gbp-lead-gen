"""India-aware phone normalization: Google Maps listings and business
websites render numbers in every format imaginable ("+91 98300 12345",
"033-2461-2345", "098300 12345"), but business_phones.phone_e164 needs one
canonical form to dedupe/match on, and phone_type needs to be collapsed
into the 3-value taxonomy the schema already commits to (mobile|landline|
unknown). This module is the single place that decision - everything else
in the phone/ package should call normalize_phone() rather than touching
the phonenumbers library directly.
"""
from __future__ import annotations

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat, PhoneNumberType

# Indian numbers are frequently misclassified by the underlying metadata as
# FIXED_LINE_OR_MOBILE (ambiguous) rather than a definitive MOBILE - in
# practice that ambiguous bucket is overwhelmingly mobile numbers, so we
# fold it into "mobile" per the plan's classification rule.
_MOBILE_TYPES = {PhoneNumberType.MOBILE, PhoneNumberType.FIXED_LINE_OR_MOBILE}
_LANDLINE_TYPES = {PhoneNumberType.FIXED_LINE}


def normalize_phone(raw: str | None, default_region: str = "IN") -> tuple[str | None, str]:
    """Parse a raw phone string into (e164, phone_type).

    Returns (None, "unknown") for anything unparseable or invalid rather
    than raising - callers (decision_maker.py, future ingestion code) treat
    a failed normalization as "skip this candidate", not a hard error.
    """
    if not raw or not raw.strip():
        return None, "unknown"

    try:
        parsed = phonenumbers.parse(raw, default_region)
    except NumberParseException:
        return None, "unknown"

    if not phonenumbers.is_valid_number(parsed):
        return None, "unknown"

    e164 = phonenumbers.format_number(parsed, PhoneNumberFormat.E164)
    number_type = phonenumbers.number_type(parsed)

    if number_type in _MOBILE_TYPES:
        phone_type = "mobile"
    elif number_type in _LANDLINE_TYPES:
        phone_type = "landline"
    else:
        phone_type = "unknown"

    return e164, phone_type

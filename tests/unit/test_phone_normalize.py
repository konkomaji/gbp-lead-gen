from gbpleadgen.phone.normalize import normalize_phone


def test_normalize_mobile_with_country_code_and_spacing():
    e164, phone_type = normalize_phone("+91 98300 12345")
    assert e164 == "+919830012345"
    assert phone_type == "mobile"


def test_normalize_mobile_missing_country_code_leading_zero():
    e164, phone_type = normalize_phone("098300 12345")
    assert e164 == "+919830012345"
    assert phone_type == "mobile"


def test_normalize_mobile_no_spaces():
    e164, phone_type = normalize_phone("9830012345")
    assert e164 == "+919830012345"
    assert phone_type == "mobile"


def test_normalize_kolkata_landline_with_std_code():
    e164, phone_type = normalize_phone("033-2461-2345")
    assert e164 == "+913324612345"
    assert phone_type == "landline"


def test_normalize_delhi_landline():
    e164, phone_type = normalize_phone("011-23456789")
    assert e164 == "+911123456789"
    assert phone_type == "landline"


def test_normalize_unparseable_returns_unknown():
    e164, phone_type = normalize_phone("not a phone number")
    assert e164 is None
    assert phone_type == "unknown"


def test_normalize_too_short_returns_unknown():
    e164, phone_type = normalize_phone("12345")
    assert e164 is None
    assert phone_type == "unknown"


def test_normalize_empty_string_returns_unknown():
    e164, phone_type = normalize_phone("")
    assert e164 is None
    assert phone_type == "unknown"


def test_normalize_none_returns_unknown():
    e164, phone_type = normalize_phone(None)
    assert e164 is None
    assert phone_type == "unknown"

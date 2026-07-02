from gbpleadgen.scraper.address_parser import extract_pin_code, parse_address


def test_extract_pin_code_present():
    assert extract_pin_code("88, Rashbehari Avenue, Gariahat, Kolkata, West Bengal 700029") == "700029"


def test_extract_pin_code_absent():
    assert extract_pin_code("12 Park Street, Kolkata, West Bengal") is None


def test_extract_pin_code_never_starts_with_zero():
    # 012345 is not a valid 6-digit PIN (first digit 1-9) - regex must not match it.
    assert extract_pin_code("Some Place 012345") is None


def test_extract_pin_code_empty_string():
    assert extract_pin_code("") is None


def test_extract_pin_code_prefers_last_match():
    assert extract_pin_code("700029 something else 700016") == "700016"


def test_parse_address_full():
    parsed = parse_address("88, Rashbehari Avenue, Gariahat, Kolkata, West Bengal 700029")
    assert parsed.pin_code == "700029"
    assert parsed.state == "West Bengal"
    assert parsed.district == "Kolkata"
    assert parsed.city == "Gariahat"
    assert parsed.raw.startswith("88, Rashbehari Avenue")


def test_parse_address_no_state_detected():
    parsed = parse_address("12 Park Street, Kolkata")
    assert parsed.state is None
    assert parsed.district == "Kolkata"


def test_parse_address_none_input():
    parsed = parse_address(None)
    assert parsed.raw == ""
    assert parsed.pin_code is None
    assert parsed.state is None


def test_parse_address_empty_input():
    parsed = parse_address("")
    assert parsed.raw == ""


def test_parse_address_single_segment():
    parsed = parse_address("SomePlace")
    assert parsed.raw == "SomePlace"
    assert parsed.district == "SomePlace"
    assert parsed.city == "SomePlace"

import json
from pathlib import Path


def test_public_fixture_is_synthetic_and_has_no_sensitive_fields() -> None:
    fixture = Path(__file__).parent / "fixtures" / "synthetic_perp_frame.json"
    payload = json.loads(fixture.read_text(encoding="utf-8"))
    assert payload["source"] == "synthetic"
    assert payload["symbol"] == "TESTUSDT"
    rendered = json.dumps(payload).lower()
    for forbidden in ("api_key", "secret", "password", "webhook", "account"):
        assert forbidden not in rendered

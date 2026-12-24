"""`check_models` logic, offline. The live comparison runs weekly in CI."""

from datetime import date

from backend.scripts.check_models import demo_models, problems
from backend.utils.config import Settings


def test_reports_missing_withdrawn_and_no_longer_free_models():
    suggested = [{"id": i, "note": "free"} for i in ("ending", "gone", "fine", "paid")]
    free, paid = {"prompt": "0"}, {"prompt": "0.000001"}
    live = {
        "ending": {"expiration_date": "2026-12-28", "pricing": free},
        "fine": {"expiration_date": "2027-12-28", "pricing": free},
        "paid": {"expiration_date": None, "pricing": paid},
    }
    assert problems(suggested, live, date(2026, 12, 25)) == [
        "ending is withdrawn on 2026-12-28",
        "gone is no longer offered",
        "paid is no longer free",
    ]


def test_every_demo_model_is_checked_at_its_provider():
    checked = {p: {m["id"] for m in demo_models(Settings(), p)} for p in ("groq", "openrouter")}
    assert checked["groq"] == {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}
    assert all(name.endswith(":free") for name in checked["openrouter"])
    assert len(checked["openrouter"]) == 2

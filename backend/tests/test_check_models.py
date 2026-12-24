"""`check_models` logic, offline. The live comparison runs weekly in CI."""

from datetime import date

from backend.scripts.check_models import problems
from backend.utils.config import Settings


def test_reports_missing_and_soon_withdrawn_models():
    s = Settings(
        REWRITER_MODEL="openrouter/a/ending",
        ANSWERER_MODEL="openrouter/a/gone",
        FALLBACK_MODEL="groq/unchecked",
        EMBED_MODEL="openrouter/a/fine",
    )
    live = {"openrouter": {"a/ending": "2026-12-28", "a/fine": "2027-12-28"}}
    assert problems(s, live, date(2026, 12, 25)) == [
        "REWRITER_MODEL: openrouter/a/ending is withdrawn on 2026-12-28",
        "ANSWERER_MODEL: openrouter/a/gone is no longer offered",
    ]

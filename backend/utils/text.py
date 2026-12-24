"""Request text fields."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator


def _clean(value: Any) -> Any:
    # Postgres text columns reject NUL, so it would become a 500 on insert.
    return value.replace("\x00", "").strip() if isinstance(value, str) else value


#: A string with NUL characters and surrounding whitespace removed BEFORE length
#: limits apply, so a blank message fails `min_length=1`.
CleanText = Annotated[str, BeforeValidator(_clean)]

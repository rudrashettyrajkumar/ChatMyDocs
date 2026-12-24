"""Upload and question quotas. The parallel cases are in `tests/integration`."""

from unittest.mock import AsyncMock, patch

import pytest

from backend.ingestion.errors import IngestValidationError
from backend.middleware import rate_limit
from backend.middleware.rate_limit import (
    QuestionLimitExceeded,
    check_and_increment_ip_upload,
    consume_question,
    release_upload,
    reserve_upload,
)


def _redis(*, docs=(), count=1):
    redis = AsyncMock()
    redis.smembers.return_value = list(docs)
    redis.pipeline.return_value = [count, 1]
    return patch("backend.middleware.rate_limit.get_redis", return_value=redis), redis


def _redis_down():
    redis = AsyncMock()
    redis.smembers.side_effect = redis.pipeline.side_effect = ConnectionError("unreachable")
    return patch("backend.middleware.rate_limit.get_redis", return_value=redis)


async def test_running_uploads_count_towards_the_document_limit():
    patched, _ = _redis(docs=["a"])  # MAX_DOCS_PER_SESSION default is 3
    with patched:
        await reserve_upload("sess", "up-1")
        await reserve_upload("sess", "up-2")
        with pytest.raises(IngestValidationError) as rejected:
            await reserve_upload("sess", "up-3")
        assert (rejected.value.error, rejected.value.status_code) == ("too_many_documents", 400)
        release_upload("sess", "up-1")
        await reserve_upload("sess", "up-4")
        await reserve_upload("other-account", "up-5")


async def test_an_abandoned_upload_does_not_hold_its_slot_forever(monkeypatch):
    patched, _ = _redis(docs=["a", "b"])
    with patched:
        await reserve_upload("sess", "abandoned")
        now = rate_limit.time.monotonic()
        monkeypatch.setattr(rate_limit.time, "monotonic", lambda: now + 601)
        await reserve_upload("sess", "later")


async def test_ip_limit_sets_count_and_expiry_together():
    """A counter without an expiry would block the address for good."""
    patched, redis = _redis(count=10)
    with patched:
        await check_and_increment_ip_upload("1.2.3.4")
    incr, expire = redis.pipeline.await_args.args
    assert incr == ("INCR", "dc:iplimit:1.2.3.4")
    assert expire == ("EXPIRE", "dc:iplimit:1.2.3.4", 86400, "NX")


async def test_ip_over_limit_is_rejected():
    patched, _ = _redis(count=11)  # default MAX_UPLOADS_PER_IP_DAY is 10
    with patched, pytest.raises(IngestValidationError) as rejected:
        await check_and_increment_ip_upload("1.2.3.4")
    assert (rejected.value.error, rejected.value.status_code) == ("upload_limit_exceeded", 429)


async def test_limits_still_hold_while_redis_is_down():
    """Regression: an outage used to mean unlimited paid questions and uploads."""
    with _redis_down():
        for _ in range(25):
            await consume_question("sess")
        with pytest.raises(QuestionLimitExceeded):
            await consume_question("sess")
        for _ in range(10):
            await check_and_increment_ip_upload("1.2.3.4")
        with pytest.raises(IngestValidationError):
            await check_and_increment_ip_upload("1.2.3.4")
        await reserve_upload("sess", "up-1")  # the outage itself does not reject

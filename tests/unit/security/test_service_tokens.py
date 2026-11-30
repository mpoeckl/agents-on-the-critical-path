import json
from datetime import UTC, datetime, timedelta
from secrets import token_bytes

import httpx
import jwt
import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.security.service_tokens import PermissionMatrix, ServiceTokenValidator

AUDIENCE = "critical-path-tool-gateway"
REVIEW_ENDPOINT = "https://kubernetes.test/apis/authentication.k8s.io/v1/tokenreviews"
USERNAME = "system:serviceaccount:workflow:workflow-host"
UNIT_MAP = {USERNAME: "workflow-host"}


def make_token(expiry: datetime) -> str:
    return jwt.encode({"exp": expiry.timestamp()}, token_bytes(32), algorithm="HS256")


def make_validator(
    transport: httpx.MockTransport,
    clock: ManualClock,
    *,
    cache_seconds: int = 300,
) -> ServiceTokenValidator:
    return ServiceTokenValidator(
        token_review_url=REVIEW_ENDPOINT,
        audience=AUDIENCE,
        service_account_units=UNIT_MAP,
        client=httpx.Client(transport=transport),
        cache_seconds=cache_seconds,
        now=clock.now,
    )


def token_review(
    *,
    authenticated: bool = True,
    audience: str = AUDIENCE,
    username: str = USERNAME,
) -> dict[str, object]:
    return {
        "status": {
            "authenticated": authenticated,
            "user": {"username": username},
            "audiences": [audience],
        }
    }


def test_token_review_authenticates_and_maps_the_service_account() -> None:
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        assert body["spec"]["audiences"] == [AUDIENCE]
        assert body["spec"]["token"]
        return httpx.Response(200, json=token_review())

    token = make_token(clock.now() + timedelta(hours=1))
    identity = make_validator(httpx.MockTransport(respond), clock).validate(token)

    assert identity.unit == "workflow-host"
    assert identity.namespace == "workflow"
    assert identity.name == "workflow-host"
    assert len(requests) == 1


@pytest.mark.parametrize(
    "review",
    [token_review(authenticated=False), token_review(audience="another-audience")],
)
def test_unvalidated_or_wrong_audience_token_is_refused(
    review: dict[str, object],
) -> None:
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=review))
    )
    validator = ServiceTokenValidator(
        token_review_url=REVIEW_ENDPOINT,
        audience=AUDIENCE,
        service_account_units=UNIT_MAP,
        client=client,
        now=clock.now,
    )

    token = make_token(clock.now() + timedelta(hours=1))
    with pytest.raises(ContentFreeError) as error:
        validator.validate(token)

    assert error.value.code == "authentication-failed"
    assert token not in str(error.value)
    assert token not in repr(error.value)


def test_positive_result_is_cached_by_hash_until_five_minute_expiry() -> None:
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=token_review())

    validator = make_validator(httpx.MockTransport(respond), clock)
    token = make_token(clock.now() + timedelta(hours=1))
    expected = validator.validate(token)

    assert validator.validate(token) == expected
    assert calls == 1
    assert token not in repr(validator._cache)

    clock.advance(timedelta(minutes=5))
    assert validator.validate(token) == expected
    assert calls == 2


def test_positive_cache_never_outlives_token_expiry() -> None:
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    validator = make_validator(
        httpx.MockTransport(lambda request: httpx.Response(200, json=token_review())),
        clock,
        cache_seconds=900,
    )
    token_expiry = clock.now() + timedelta(seconds=60)
    token = make_token(token_expiry)

    validator.validate(token)

    cached_identity, expires_at = next(iter(validator._cache.values()))
    assert cached_identity.unit == "workflow-host"
    assert expires_at == token_expiry
    clock.advance(timedelta(seconds=60))
    with pytest.raises(ContentFreeError):
        validator.validate(token)


def test_adding_cache_entry_removes_all_expired_entries() -> None:
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    validator = make_validator(
        httpx.MockTransport(lambda request: httpx.Response(200, json=token_review())),
        clock,
    )
    first_token = make_token(clock.now() + timedelta(hours=1))
    validator.validate(first_token)
    assert len(validator._cache) == 1

    clock.advance(timedelta(minutes=5))
    second_token = make_token(clock.now() + timedelta(hours=1))
    validator.validate(second_token)

    assert len(validator._cache) == 1
    assert first_token not in repr(validator._cache)


def test_permission_matrix_allows_listed_operations_and_refuses_others() -> None:
    permissions = PermissionMatrix({"workflow-host": {"register-run", "call-tool-gateway"}})

    permissions.authorise("workflow-host", "register-run")
    with pytest.raises(ContentFreeError) as error:
        permissions.authorise("workflow-host", "commit-change")
    with pytest.raises(ContentFreeError):
        permissions.authorise("unknown-unit", "register-run")
    assert error.value.code == "forbidden"

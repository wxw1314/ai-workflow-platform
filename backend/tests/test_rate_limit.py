from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.rate_limit import reset_rate_limiters


def test_login_rate_limited(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_MINUTE", 2)
    reset_rate_limiters()

    try:
        data = {
            "username": "nobody@example.com",
            "password": "wrong-password",
        }

        for _ in range(2):
            r = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data=data,
            )
            assert r.status_code == 400

        r = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data=data,
        )
        assert r.status_code == 429
        assert "Retry-After" in r.headers
    finally:
        reset_rate_limiters()


def test_rate_limit_disabled_by_default(
    client: TestClient,
) -> None:
    reset_rate_limiters()

    data = {
        "username": "nobody@example.com",
        "password": "wrong-password",
    }

    for _ in range(5):
        r = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data=data,
        )
        assert r.status_code == 400

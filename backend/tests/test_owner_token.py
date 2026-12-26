import json

import jwt
import pytest
from jwt import PyJWKClient

from app.modules.platform_auth import oidc
from scripts import owner_token


@pytest.fixture
def paths(tmp_path, monkeypatch):
    public = tmp_path / "jwks.json"
    monkeypatch.setenv("OIDC_ISSUER", owner_token.ISSUER)
    monkeypatch.setenv("OIDC_AUDIENCE", owner_token.AUDIENCE)
    monkeypatch.setenv("OIDC_JWKS_URL", "https://site.example/jwks.json")
    monkeypatch.setattr(
        PyJWKClient,
        "fetch_data",
        lambda _: json.loads(public.read_text(encoding="utf-8")),
    )
    oidc._jwks_client.cache_clear()
    yield tmp_path / "owner.pem", public
    oidc._jwks_client.cache_clear()


def test_backend_accepts_the_owner_and_rejects_other_keys(paths, tmp_path):
    token = owner_token.create_token(*paths)
    principal = oidc.validate_bearer_token(f"Bearer {token}")
    assert principal.subject == "owner"

    stranger = owner_token.create_token(
        tmp_path / "other.pem",
        tmp_path / "other.json",
    )
    with pytest.raises(oidc.InvalidOIDCToken):
        oidc.validate_bearer_token(f"Bearer {stranger}")


def test_key_is_reused_and_its_secret_part_is_never_published(paths):
    first = owner_token.create_token(*paths)
    second = owner_token.create_token(*paths)
    assert (
        jwt.get_unverified_header(first) == jwt.get_unverified_header(second)
    )
    published = json.loads(paths[1].read_text(encoding="utf-8"))["keys"]
    assert [set(key) for key in published] == [
        {"kty", "n", "e", "kid", "use", "alg"},
    ]

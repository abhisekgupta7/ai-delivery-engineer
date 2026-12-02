import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import Base
from app.integrations.gemini.client import GeminiClient
from app.modules.platform_auth import oidc
from app.modules.platform_auth.oidc import (
    InvalidOIDCToken,
    OIDCConfigurationError,
)
from app.modules.platform_auth.schemas import (
    AuthenticatedPrincipal,
    CreateOrganizationRequest,
    OrganizationRole,
)
from app.modules.platform_auth.store import (
    ModelTokenBudgetExceeded,
    PlatformAuthorizationError,
    SqlAlchemyPlatformStore,
)
from app.modules.platform_auth.usage import model_usage_organization


ISSUER = "https://identity.example.test"
AUDIENCE = "ai-delivery-engineer-test"


@pytest.fixture
def platform_store():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    store = SqlAlchemyPlatformStore(sessionmaker(engine))
    yield store
    engine.dispose()


@pytest.fixture
def oidc_keys(monkeypatch):
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )
    public_key = private_key.public_key()

    class FakeJWKClient:
        def get_signing_key_from_jwt(self, token):
            return SimpleNamespace(key=public_key)

    monkeypatch.setattr(
        oidc,
        "_oidc_settings",
        lambda: (ISSUER, AUDIENCE, "https://identity.example.test/jwks"),
    )
    monkeypatch.setattr(
        oidc,
        "_jwks_client",
        lambda url: FakeJWKClient(),
    )
    return private_key


def _token(private_key, **overrides):
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "principal-1",
        "exp": int(time.time()) + 300,
    }
    claims.update(overrides)
    return jwt.encode(
        claims,
        private_key,
        algorithm="RS256",
        headers={"kid": "test-key"},
    )


def test_oidc_validates_signature_issuer_audience_and_expiry(oidc_keys):
    principal = oidc.validate_bearer_token(
        "Bearer " + _token(oidc_keys)
    )
    assert principal == AuthenticatedPrincipal(
        issuer=ISSUER,
        subject="principal-1",
        expires_at=principal.expires_at,
    )

    invalid_tokens = [
        _token(oidc_keys, iss="https://attacker.example"),
        _token(oidc_keys, aud="another-service"),
        _token(oidc_keys, exp=int(time.time()) - 120),
        "not-a-jwt",
    ]
    for token in invalid_tokens:
        with pytest.raises(InvalidOIDCToken):
            oidc.validate_bearer_token("Bearer " + token)


def test_oidc_configuration_missing_fails_closed(monkeypatch):
    for key in ("OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(OIDCConfigurationError):
        oidc.validate_bearer_token("Bearer opaque-token")


def test_membership_and_repository_grants_are_tenant_scoped(platform_store):
    principal = AuthenticatedPrincipal(
        issuer=ISSUER,
        subject="owner",
        expires_at=4_000_000_000,
    )
    organization = platform_store.create_organization(
        CreateOrganizationRequest(slug="first-org"),
        principal,
    )
    platform_store.add_member(
        organization.organization_id,
        ISSUER,
        "operator",
        OrganizationRole.OPERATOR,
    )

    assert platform_store.get_context(
        organization.organization_id,
        AuthenticatedPrincipal(
            issuer=ISSUER,
            subject="operator",
            expires_at=4_000_000_000,
        ),
    ).role == OrganizationRole.OPERATOR
    with pytest.raises(PlatformAuthorizationError):
        platform_store.get_context(
            organization.organization_id,
            AuthenticatedPrincipal(
                issuer=ISSUER,
                subject="outsider",
                expires_at=4_000_000_000,
            ),
        )

    platform_store.register_installation(
        organization.organization_id,
        installation_id=123,
        github_account_id=456,
        github_account_login="Example",
    )
    platform_store.register_repository(
        organization.organization_id,
        installation_id=123,
        repository_id=789,
        repository_identity="Example/Project",
    )
    assert platform_store.require_repository(
        organization.organization_id,
        "example/project",
    ) == 123
    assert platform_store.find_repository_by_github_id(789) == (
        organization.organization_id,
        123,
        "example/project",
    )

    other = platform_store.create_organization(
        CreateOrganizationRequest(slug="second-org"),
        AuthenticatedPrincipal(
            issuer=ISSUER,
            subject="second-owner",
            expires_at=4_000_000_000,
        ),
    )
    with pytest.raises(PlatformAuthorizationError):
        platform_store.require_repository(
            other.organization_id,
            "example/project",
        )
    with pytest.raises(PlatformAuthorizationError):
        platform_store.register_installation(
            other.organization_id,
            installation_id=123,
            github_account_id=456,
            github_account_login="Example",
        )


def test_daily_model_token_budget_is_enforced(platform_store):
    principal = AuthenticatedPrincipal(
        issuer=ISSUER,
        subject="budget-owner",
        expires_at=4_000_000_000,
    )
    organization = platform_store.create_organization(
        CreateOrganizationRequest(
            slug="budget-org",
            daily_model_token_limit=100,
        ),
        principal,
    )

    assert (
        platform_store.consume_model_token_budget(
            organization.organization_id,
            70,
        )
        == 70
    )
    with pytest.raises(ModelTokenBudgetExceeded, match="token budget"):
        platform_store.consume_model_token_budget(
            organization.organization_id,
            31,
        )


@pytest.mark.asyncio
async def test_model_request_is_blocked_before_provider_when_budget_is_exhausted(
    platform_store,
    monkeypatch,
):
    principal = AuthenticatedPrincipal(
        issuer=ISSUER,
        subject="provider-budget-owner",
        expires_at=4_000_000_000,
    )
    organization = platform_store.create_organization(
        CreateOrganizationRequest(
            slug="provider-budget-org",
            daily_model_token_limit=1,
        ),
        principal,
    )
    calls = 0

    class Model:
        async def ainvoke(self, prompt, *, config=None):
            nonlocal calls
            del prompt, config
            calls += 1
            return {}

    client = GeminiClient.__new__(GeminiClient)
    client._structured_model = Model()
    monkeypatch.setattr(
        "app.integrations.gemini.client.get_platform_store",
        lambda: platform_store,
    )

    with model_usage_organization(organization.organization_id):
        with pytest.raises(ModelTokenBudgetExceeded):
            await client.generate_review("A bounded model prompt.")
    assert calls == 0

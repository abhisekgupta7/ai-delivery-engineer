import os
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    PlatformInstallationRecord,
    PlatformMembershipRecord,
    PlatformModelUsageDailyRecord,
    PlatformOrganizationRecord,
    PlatformRepositoryRecord,
)
from app.modules.platform_auth.schemas import (
    AuthenticatedPrincipal,
    CreateOrganizationRequest,
    OrganizationContext,
    OrganizationRole,
)


class PlatformAuthorizationError(PermissionError):
    pass


class PlatformConflict(RuntimeError):
    pass


class ModelTokenBudgetExceeded(RuntimeError):
    pass


class SqlAlchemyPlatformStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def create_organization(
        self,
        payload: CreateOrganizationRequest,
        principal: AuthenticatedPrincipal,
    ) -> OrganizationContext:
        organization_id = str(uuid.uuid4())
        try:
            with self._sessions.begin() as session:
                organization = PlatformOrganizationRecord(
                    organization_id=organization_id,
                    slug=payload.slug,
                    max_concurrent_jobs=payload.max_concurrent_jobs,
                    daily_job_limit=payload.daily_job_limit,
                    daily_model_token_limit=payload.daily_model_token_limit,
                    created_by_issuer=principal.issuer,
                    created_by_subject=principal.subject,
                )
                session.add(organization)
                session.flush()
                session.add(PlatformMembershipRecord(
                    organization_id=organization_id,
                    issuer=principal.issuer,
                    subject=principal.subject,
                    role=OrganizationRole.OWNER.value,
                ))
        except IntegrityError as exc:
            raise PlatformConflict(
                "Organization slug is already registered."
            ) from exc
        return OrganizationContext(
            organization_id=organization_id,
            slug=payload.slug,
            role=OrganizationRole.OWNER,
            max_concurrent_jobs=payload.max_concurrent_jobs,
            daily_job_limit=payload.daily_job_limit,
            daily_model_token_limit=payload.daily_model_token_limit,
        )

    def get_context(
        self,
        organization_id: str,
        principal: AuthenticatedPrincipal,
    ) -> OrganizationContext:
        with self._sessions() as session:
            row = session.execute(
                select(
                    PlatformOrganizationRecord,
                    PlatformMembershipRecord.role,
                )
                .join(
                    PlatformMembershipRecord,
                    PlatformMembershipRecord.organization_id
                    == PlatformOrganizationRecord.organization_id,
                )
                .where(
                    PlatformOrganizationRecord.organization_id
                    == organization_id,
                    PlatformMembershipRecord.issuer == principal.issuer,
                    PlatformMembershipRecord.subject == principal.subject,
                )
            ).first()
        if row is None:
            raise PlatformAuthorizationError(
                "Organization membership is required."
            )
        organization, role = row
        try:
            parsed_role = OrganizationRole(role)
        except ValueError as exc:
            raise PlatformAuthorizationError(
                "Organization membership has an invalid role."
            ) from exc
        return OrganizationContext(
            organization_id=organization.organization_id,
            slug=organization.slug,
            role=parsed_role,
            max_concurrent_jobs=organization.max_concurrent_jobs,
            daily_job_limit=organization.daily_job_limit,
            daily_model_token_limit=organization.daily_model_token_limit,
        )

    def list_contexts(
        self,
        principal: AuthenticatedPrincipal,
    ) -> list[OrganizationContext]:
        with self._sessions() as session:
            rows = session.execute(
                select(
                    PlatformOrganizationRecord,
                    PlatformMembershipRecord.role,
                )
                .join(
                    PlatformMembershipRecord,
                    PlatformMembershipRecord.organization_id
                    == PlatformOrganizationRecord.organization_id,
                )
                .where(
                    PlatformMembershipRecord.issuer == principal.issuer,
                    PlatformMembershipRecord.subject == principal.subject,
                )
                .order_by(PlatformOrganizationRecord.slug)
            ).all()
        contexts: list[OrganizationContext] = []
        for organization, role in rows:
            try:
                parsed_role = OrganizationRole(role)
            except ValueError as exc:
                raise PlatformAuthorizationError(
                    "Organization membership has an invalid role."
                ) from exc
            contexts.append(OrganizationContext(
                organization_id=organization.organization_id,
                slug=organization.slug,
                role=parsed_role,
                max_concurrent_jobs=organization.max_concurrent_jobs,
                daily_job_limit=organization.daily_job_limit,
                daily_model_token_limit=organization.daily_model_token_limit,
            ))
        return contexts

    def consume_model_token_budget(
        self,
        organization_id: str,
        estimated_tokens: int,
    ) -> int:
        if estimated_tokens < 1:
            raise ValueError("Estimated model token usage must be positive.")
        usage_date = datetime.now(timezone.utc).date()
        with self._sessions.begin() as session:
            organization = session.scalar(
                select(PlatformOrganizationRecord)
                .where(
                    PlatformOrganizationRecord.organization_id
                    == organization_id
                )
                .with_for_update()
            )
            if organization is None:
                raise PlatformAuthorizationError("Organization not found.")
            usage = session.get(
                PlatformModelUsageDailyRecord,
                (organization_id, usage_date),
            )
            if usage is None:
                usage = PlatformModelUsageDailyRecord(
                    organization_id=organization_id,
                    usage_date=usage_date,
                    estimated_tokens_used=0,
                )
                session.add(usage)
                session.flush()
            if (
                usage.estimated_tokens_used + estimated_tokens
                > organization.daily_model_token_limit
            ):
                raise ModelTokenBudgetExceeded(
                    "Organization daily model-token budget has been reached."
                )
            usage.estimated_tokens_used += estimated_tokens
            return usage.estimated_tokens_used

    def add_member(
        self,
        organization_id: str,
        issuer: str,
        subject: str,
        role: OrganizationRole,
    ) -> None:
        try:
            with self._sessions.begin() as session:
                if session.get(PlatformOrganizationRecord, organization_id) is None:
                    raise PlatformAuthorizationError("Organization not found.")
                session.add(PlatformMembershipRecord(
                    organization_id=organization_id,
                    issuer=issuer,
                    subject=subject,
                    role=role.value,
                ))
        except IntegrityError as exc:
            raise PlatformConflict(
                "Organization membership already exists."
            ) from exc

    def register_installation(
        self,
        organization_id: str,
        installation_id: int,
        github_account_id: int,
        github_account_login: str,
    ) -> None:
        try:
            with self._sessions.begin() as session:
                organization = session.get(
                    PlatformOrganizationRecord,
                    organization_id,
                )
                if organization is None:
                    raise PlatformAuthorizationError("Organization not found.")
                if (
                    organization.github_account_id is not None
                    and organization.github_account_id != github_account_id
                ):
                    raise PlatformAuthorizationError(
                        "GitHub installation account does not match the organization."
                    )
                installation = session.get(
                    PlatformInstallationRecord,
                    installation_id,
                )
                if (
                    installation is not None
                    and installation.organization_id != organization_id
                ):
                    raise PlatformAuthorizationError(
                        "GitHub installation is already owned by another organization."
                    )
                organization.github_account_id = github_account_id
                organization.github_account_login = github_account_login
                if installation is None:
                    session.add(PlatformInstallationRecord(
                        installation_id=installation_id,
                        organization_id=organization_id,
                        github_account_id=github_account_id,
                        github_account_login=github_account_login,
                    ))
        except IntegrityError as exc:
            raise PlatformConflict(
                "GitHub account or installation is already registered."
            ) from exc

    def register_repository(
        self,
        organization_id: str,
        installation_id: int,
        repository_id: int,
        repository_identity: str,
    ) -> None:
        normalized = repository_identity.strip().casefold()
        with self._sessions.begin() as session:
            installation = session.get(
                PlatformInstallationRecord,
                installation_id,
            )
            if (
                installation is None
                or installation.organization_id != organization_id
            ):
                raise PlatformAuthorizationError(
                    "GitHub installation is not registered to this organization."
                )
            existing = session.get(PlatformRepositoryRecord, repository_id)
            if existing is not None:
                if (
                    existing.organization_id != organization_id
                    or existing.installation_id != installation_id
                    or existing.repository_identity != normalized
                ):
                    raise PlatformAuthorizationError(
                        "GitHub repository ID is already registered differently."
                    )
                return
            session.add(PlatformRepositoryRecord(
                repository_id=repository_id,
                organization_id=organization_id,
                installation_id=installation_id,
                repository_identity=normalized,
            ))

    def require_installation(
        self,
        organization_id: str,
        installation_id: int,
    ) -> tuple[int, str]:
        with self._sessions() as session:
            installation = session.get(
                PlatformInstallationRecord,
                installation_id,
            )
            if (
                installation is None
                or installation.organization_id != organization_id
            ):
                raise PlatformAuthorizationError(
                    "GitHub installation is not registered to this organization."
                )
            return (
                installation.github_account_id,
                installation.github_account_login,
            )

    def require_repository(
        self,
        organization_id: str,
        repository_identity: str,
    ) -> int:
        normalized = repository_identity.strip().casefold()
        with self._sessions() as session:
            repository = session.scalar(
                select(PlatformRepositoryRecord).where(
                    PlatformRepositoryRecord.organization_id == organization_id,
                    PlatformRepositoryRecord.repository_identity == normalized,
                )
            )
        if repository is None:
            raise PlatformAuthorizationError(
                "Repository is not registered to this organization."
            )
        return repository.installation_id

    def find_repository_by_github_id(
        self,
        repository_id: int,
    ) -> tuple[str, int, str] | None:
        with self._sessions() as session:
            row = session.execute(
                select(
                    PlatformRepositoryRecord.organization_id,
                    PlatformRepositoryRecord.installation_id,
                    PlatformRepositoryRecord.repository_identity,
                )
                .where(PlatformRepositoryRecord.repository_id == repository_id)
            ).first()
        return tuple(row) if row is not None else None


def normalize_repository_identity(owner: str, repository: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", owner) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}",
        repository,
    ):
        raise ValueError("Invalid GitHub repository identity.")
    return f"{owner}/{repository}".casefold()


_default_store: SqlAlchemyPlatformStore | None = None


def get_platform_store() -> SqlAlchemyPlatformStore:
    global _default_store
    if _default_store is not None:
        return _default_store
    database_url = os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "Platform authorization requires "
            "REPOSITORY_INTELLIGENCE_DATABASE_URL."
        )
    _default_store = SqlAlchemyPlatformStore(sessionmaker(
        create_engine(database_url, pool_pre_ping=True),
    ))
    return _default_store

from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Iterator


_model_usage_organization: ContextVar[str | None] = ContextVar(
    "model_usage_organization",
    default=None,
)


@contextmanager
def model_usage_organization(organization_id: str) -> Iterator[None]:
    token = _model_usage_organization.set(organization_id)
    try:
        yield
    finally:
        _model_usage_organization.reset(token)


def current_model_usage_organization() -> str | None:
    return _model_usage_organization.get()

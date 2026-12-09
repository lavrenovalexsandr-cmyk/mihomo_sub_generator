"""Pure planning models for safe partial and full removal.

This module deliberately performs no filesystem or system changes. It turns a
user selection into a deterministic plan that can be reviewed and validated
before a later executor performs any removal.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class RemovalComponent(str, Enum):
    """User-selectable groups of installer-managed resources."""

    APPLICATION_FILES = "application_files"
    APPLICATION_SERVICE = "application_service"
    APPLICATION_DATA = "application_data"
    APPLICATION_CONFIG = "application_config"
    NGINX_CONFIG = "nginx_config"
    LETS_ENCRYPT = "lets_encrypt"
    SYSTEM_ACCOUNT = "system_account"


@dataclass(frozen=True)
class RemovalSelection:
    """Explicit components selected by the user."""

    components: frozenset[RemovalComponent]

    def __post_init__(self) -> None:
        normalized: set[RemovalComponent] = set()
        for component in self.components:
            try:
                normalized.add(
                    component
                    if isinstance(component, RemovalComponent)
                    else RemovalComponent(component)
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Unknown removal component: {component!r}") from exc
        object.__setattr__(self, "components", frozenset(normalized))


@dataclass(frozen=True)
class RemovalAction:
    """One exact logical resource group to remove."""

    component: RemovalComponent | None
    resource: str
    automatic: bool = False
    reason: str | None = None


@dataclass(frozen=True)
class RemovalPlan:
    """Immutable, deterministic result of planning a removal operation."""

    requested: frozenset[RemovalComponent]
    effective: frozenset[RemovalComponent]
    automatically_added: frozenset[RemovalComponent]
    actions: tuple[RemovalAction, ...]
    preserved: frozenset[RemovalComponent]
    requires_account_ownership_check: bool
    remove_install_metadata: bool
    preserves_install_metadata: bool


@dataclass(frozen=True)
class RemovalReport:
    """Structured result returned by a future removal executor."""

    removed_resources: tuple[str, ...] = ()
    preserved_resources: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def completed(self) -> bool:
        """Whether execution ended without a critical error."""
        return not self.errors


_COMPONENT_RESOURCES: dict[RemovalComponent, tuple[str, ...]] = {
    RemovalComponent.APPLICATION_SERVICE: ("application_systemd_unit",),
    RemovalComponent.NGINX_CONFIG: ("managed_nginx_config",),
    RemovalComponent.APPLICATION_FILES: (
        "application_code",
        "application_templates",
        "application_requirements",
        "application_virtualenv",
    ),
    RemovalComponent.APPLICATION_DATA: ("sqlite_database", "generated_files"),
    RemovalComponent.APPLICATION_CONFIG: ("application_env",),
    RemovalComponent.LETS_ENCRYPT: (
        "certbot_virtualenv",
        "letsencrypt_config_and_certificates",
        "letsencrypt_work_directory",
        "letsencrypt_logs_directory",
        "acme_webroot",
        "certificate_deploy_hook",
        "certbot_renewal_service",
        "certbot_renewal_timer",
    ),
    RemovalComponent.SYSTEM_ACCOUNT: ("application_system_account",),
}

# All components except the optional system account represent resources whose
# continued management is described by install.json.
_MANAGED_COMPONENTS = frozenset(
    component
    for component in RemovalComponent
    if component is not RemovalComponent.SYSTEM_ACCOUNT
)

# A stable order makes previews, logs and tests predictable.
_COMPONENT_ORDER = (
    RemovalComponent.APPLICATION_SERVICE,
    RemovalComponent.NGINX_CONFIG,
    RemovalComponent.APPLICATION_FILES,
    RemovalComponent.APPLICATION_DATA,
    RemovalComponent.APPLICATION_CONFIG,
    RemovalComponent.LETS_ENCRYPT,
    RemovalComponent.SYSTEM_ACCOUNT,
)


def build_removal_plan(selection: RemovalSelection) -> RemovalPlan:
    """Build a deterministic removal plan without changing the system.

    Dependencies are intentionally conservative. Removing application files
    or app.env also removes its systemd unit. The unit requires app.env through
    a mandatory systemd EnvironmentFile directive. Removing Let's Encrypt
    infrastructure requires the managed Nginx configuration to be selected
    explicitly because that configuration may reference local certificates.
    """
    if not selection.components:
        raise ValueError("Select at least one component to remove")

    requested = selection.components
    effective = set(requested)
    automatic: set[RemovalComponent] = set()

    if (
        RemovalComponent.APPLICATION_FILES in effective
        or RemovalComponent.APPLICATION_CONFIG in effective
    ):
        if RemovalComponent.APPLICATION_SERVICE not in effective:
            effective.add(RemovalComponent.APPLICATION_SERVICE)
            automatic.add(RemovalComponent.APPLICATION_SERVICE)

    if (
        RemovalComponent.LETS_ENCRYPT in effective
        and RemovalComponent.NGINX_CONFIG not in effective
    ):
        raise ValueError(
            "Cannot remove Let's Encrypt infrastructure while preserving the "
            "managed Nginx configuration; select both components explicitly"
        )

    ordered_components = [
        component for component in _COMPONENT_ORDER if component in effective
    ]
    actions: list[RemovalAction] = []
    for component in ordered_components:
        is_automatic = component in automatic
        for resource in _COMPONENT_RESOURCES[component]:
            actions.append(
                RemovalAction(
                    component=component,
                    resource=resource,
                    automatic=is_automatic,
                    reason=(
                        (
                            "Required because application files are being removed"
                            if RemovalComponent.APPLICATION_FILES in requested
                            else "Required because app.env is required by the systemd service"
                        )
                        if is_automatic
                        else None
                    ),
                )
            )

    effective_frozen = frozenset(effective)
    preserved = frozenset(set(RemovalComponent) - effective)
    remove_install_metadata = _MANAGED_COMPONENTS.issubset(effective_frozen)
    if remove_install_metadata:
        actions.append(
            RemovalAction(
                component=None,
                resource="installer_state_metadata",
                automatic=True,
                reason="Removed last because no managed resources remain",
            )
        )

    return RemovalPlan(
        requested=requested,
        effective=effective_frozen,
        automatically_added=frozenset(automatic),
        actions=tuple(actions),
        preserved=preserved,
        requires_account_ownership_check=(
            RemovalComponent.SYSTEM_ACCOUNT in effective_frozen
        ),
        remove_install_metadata=remove_install_metadata,
        preserves_install_metadata=not remove_install_metadata,
    )

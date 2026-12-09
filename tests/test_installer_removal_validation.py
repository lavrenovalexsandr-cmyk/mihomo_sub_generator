from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.installer import removal_validation
from scripts.installer.removal_plan import (
    RemovalComponent,
    RemovalSelection,
)


def _selection(*components):
    return RemovalSelection(frozenset(components))


def test_validation_builds_plan_then_runs_preflight():
    calls = []

    def resolve(plan):
        calls.append(("preflight", plan))
        return SimpleNamespace(paths=())

    result = removal_validation.validate_removal_selection(
        _selection(RemovalComponent.APPLICATION_FILES),
        preflight_resolver=resolve,
    )

    assert [name for name, _value in calls] == ["preflight"]
    assert RemovalComponent.APPLICATION_SERVICE in result.plan.effective
    assert result.account_ownership is None


def test_account_ownership_check_runs_only_when_account_selected():
    calls = []
    preflight = SimpleNamespace(paths=())
    account_result = SimpleNamespace(
        uid=4242, gid=4343, empty_parent_directories=(Path("/opt/app"),)
    )

    def resolve(_plan):
        return preflight

    def check(value):
        calls.append(value)
        return account_result

    result = removal_validation.validate_removal_selection(
        _selection(RemovalComponent.SYSTEM_ACCOUNT),
        preflight_resolver=resolve,
        ownership_checker=check,
    )

    assert calls == [preflight]
    assert result.account_ownership is account_result


def test_account_ownership_check_is_skipped_when_account_not_selected():
    def unexpected_check(_preflight):
        pytest.fail("ownership check must not run without explicit account selection")

    result = removal_validation.validate_removal_selection(
        _selection(RemovalComponent.APPLICATION_CONFIG),
        preflight_resolver=lambda _plan: SimpleNamespace(paths=()),
        ownership_checker=unexpected_check,
    )

    assert result.account_ownership is None


def test_failed_preflight_prevents_ownership_check():
    def fail_preflight(_plan):
        raise RuntimeError("unsafe selected path")

    def unexpected_check(_preflight):
        pytest.fail("ownership check must not run after failed preflight")

    with pytest.raises(RuntimeError, match="unsafe selected path"):
        removal_validation.validate_removal_selection(
            _selection(RemovalComponent.SYSTEM_ACCOUNT),
            preflight_resolver=fail_preflight,
            ownership_checker=unexpected_check,
        )


def test_failed_ownership_check_prevents_validated_result():
    def fail_ownership(_preflight):
        raise RuntimeError("retained resource is owned by app UID")

    with pytest.raises(RuntimeError, match="retained resource"):
        removal_validation.validate_removal_selection(
            _selection(RemovalComponent.SYSTEM_ACCOUNT),
            preflight_resolver=lambda _plan: SimpleNamespace(paths=()),
            ownership_checker=fail_ownership,
        )


def test_preview_shows_automatic_service_and_preserved_data():
    preflight = SimpleNamespace(paths=())
    validated = removal_validation.ValidatedRemoval(
        plan=removal_validation.build_removal_plan(
            _selection(RemovalComponent.APPLICATION_FILES)
        ),
        preflight=preflight,
    )

    preview = removal_validation.format_removal_preview(validated)

    assert "Application files" in preview
    assert "Application systemd service (added automatically)" in preview
    assert "KEEP: Application data" in preview
    assert "KEEP: Application configuration and secrets" in preview
    assert "No changes have been made to the system." in preview


def test_preview_shows_successful_account_check():
    check = SimpleNamespace(
        uid=4242,
        gid=4343,
        empty_parent_directories=(Path("/opt/app"),),
    )
    validated = removal_validation.ValidatedRemoval(
        plan=removal_validation.build_removal_plan(
            _selection(RemovalComponent.SYSTEM_ACCOUNT)
        ),
        preflight=SimpleNamespace(paths=()),
        account_ownership=check,
    )

    preview = removal_validation.format_removal_preview(validated)

    assert "System-account ownership check: PASSED" in preview
    assert "UID: 4242" in preview
    assert "GID: 4343" in preview
    assert "/opt/app" in preview



def test_preview_explains_temporary_service_stop_for_data_removal():
    validated = removal_validation.ValidatedRemoval(
        plan=removal_validation.build_removal_plan(
            _selection(RemovalComponent.APPLICATION_DATA)
        ),
        preflight=SimpleNamespace(paths=()),
    )

    preview = removal_validation.format_removal_preview(validated)

    assert "temporarily stopped while application data is removed" in preview
    assert "restarted afterward if it was active" in preview



def test_preview_explains_nginx_and_lets_encrypt_removal_order():
    validated = removal_validation.ValidatedRemoval(
        plan=removal_validation.build_removal_plan(
            _selection(
                RemovalComponent.NGINX_CONFIG,
                RemovalComponent.LETS_ENCRYPT,
            )
        ),
        preflight=SimpleNamespace(paths=()),
    )

    preview = removal_validation.format_removal_preview(validated)

    assert "only the managed application config is removed" in preview
    assert "remaining configuration is tested" in preview
    assert "renewal timer is disabled and renewal service stopped first" in preview
    assert "certificates are not revoked" in preview

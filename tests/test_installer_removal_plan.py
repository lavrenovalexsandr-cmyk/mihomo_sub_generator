from __future__ import annotations

import pytest

from scripts.installer.removal_plan import (
    RemovalComponent,
    RemovalReport,
    RemovalSelection,
    build_removal_plan,
)


def selection(*components: RemovalComponent) -> RemovalSelection:
    return RemovalSelection(frozenset(components))


def test_empty_selection_is_rejected():
    with pytest.raises(ValueError, match="Select at least one component"):
        build_removal_plan(RemovalSelection(frozenset()))


def test_unknown_component_is_rejected():
    with pytest.raises(ValueError, match="Unknown removal component"):
        RemovalSelection(frozenset({"not-a-component"}))


def test_string_component_values_are_normalized():
    chosen = RemovalSelection(frozenset({"application_service"}))
    assert chosen.components == frozenset({RemovalComponent.APPLICATION_SERVICE})


def test_removing_application_files_automatically_removes_service():
    plan = build_removal_plan(selection(RemovalComponent.APPLICATION_FILES))

    assert plan.requested == frozenset({RemovalComponent.APPLICATION_FILES})
    assert plan.effective == frozenset({
        RemovalComponent.APPLICATION_FILES,
        RemovalComponent.APPLICATION_SERVICE,
    })
    assert plan.automatically_added == frozenset({
        RemovalComponent.APPLICATION_SERVICE,
    })
    service_actions = [
        action for action in plan.actions
        if action.component is RemovalComponent.APPLICATION_SERVICE
    ]
    assert len(service_actions) == 1
    assert service_actions[0].automatic is True
    assert "Required because application files" in service_actions[0].reason


def test_removing_service_alone_preserves_application_files_and_data():
    plan = build_removal_plan(selection(RemovalComponent.APPLICATION_SERVICE))

    assert plan.effective == frozenset({RemovalComponent.APPLICATION_SERVICE})
    assert RemovalComponent.APPLICATION_FILES in plan.preserved
    assert RemovalComponent.APPLICATION_DATA in plan.preserved
    assert RemovalComponent.APPLICATION_CONFIG in plan.preserved


def test_application_files_selection_does_not_cascade_user_data_or_secrets():
    plan = build_removal_plan(selection(RemovalComponent.APPLICATION_FILES))

    assert RemovalComponent.APPLICATION_DATA in plan.preserved
    assert RemovalComponent.APPLICATION_CONFIG in plan.preserved
    assert RemovalComponent.LETS_ENCRYPT in plan.preserved
    assert RemovalComponent.NGINX_CONFIG in plan.preserved
    assert RemovalComponent.SYSTEM_ACCOUNT in plan.preserved


def test_lets_encrypt_cannot_be_removed_while_nginx_config_is_preserved():
    with pytest.raises(ValueError, match="select both components"):
        build_removal_plan(selection(RemovalComponent.LETS_ENCRYPT))


def test_lets_encrypt_can_be_removed_when_nginx_config_is_also_selected():
    plan = build_removal_plan(selection(
        RemovalComponent.LETS_ENCRYPT,
        RemovalComponent.NGINX_CONFIG,
    ))

    assert RemovalComponent.LETS_ENCRYPT in plan.effective
    assert RemovalComponent.NGINX_CONFIG in plan.effective
    assert "managed_nginx_config" in {action.resource for action in plan.actions}
    assert "letsencrypt_config_and_certificates" in {
        action.resource for action in plan.actions
    }


def test_account_removal_requires_runtime_ownership_check():
    plan = build_removal_plan(selection(RemovalComponent.SYSTEM_ACCOUNT))

    assert plan.requires_account_ownership_check is True
    assert plan.effective == frozenset({RemovalComponent.SYSTEM_ACCOUNT})


def test_install_metadata_is_preserved_for_partial_removal():
    plan = build_removal_plan(selection(
        RemovalComponent.APPLICATION_FILES,
        RemovalComponent.APPLICATION_DATA,
    ))

    assert plan.preserves_install_metadata is True
    assert plan.remove_install_metadata is False


def test_install_metadata_is_removed_only_when_all_managed_components_are_selected():
    plan = build_removal_plan(selection(
        RemovalComponent.APPLICATION_FILES,
        RemovalComponent.APPLICATION_SERVICE,
        RemovalComponent.APPLICATION_DATA,
        RemovalComponent.APPLICATION_CONFIG,
        RemovalComponent.NGINX_CONFIG,
        RemovalComponent.LETS_ENCRYPT,
    ))

    assert plan.remove_install_metadata is True
    assert plan.preserves_install_metadata is False
    assert RemovalComponent.SYSTEM_ACCOUNT in plan.preserved


def test_actions_have_stable_safe_order():
    plan = build_removal_plan(selection(
        RemovalComponent.LETS_ENCRYPT,
        RemovalComponent.APPLICATION_FILES,
        RemovalComponent.NGINX_CONFIG,
        RemovalComponent.APPLICATION_DATA,
    ))

    components = [action.component for action in plan.actions]
    assert components.index(RemovalComponent.APPLICATION_SERVICE) < components.index(
        RemovalComponent.NGINX_CONFIG
    )
    assert components.index(RemovalComponent.NGINX_CONFIG) < components.index(
        RemovalComponent.APPLICATION_FILES
    )
    assert components.index(RemovalComponent.APPLICATION_FILES) < components.index(
        RemovalComponent.APPLICATION_DATA
    )
    assert components.index(RemovalComponent.APPLICATION_DATA) < components.index(
        RemovalComponent.LETS_ENCRYPT
    )


def test_removal_report_completion_reflects_critical_errors():
    assert RemovalReport(removed_resources=("application_systemd_unit",)).completed
    assert not RemovalReport(errors=("systemctl stop failed",)).completed


def test_install_metadata_is_an_explicit_final_plan_action():
    plan = build_removal_plan(selection(
        RemovalComponent.APPLICATION_FILES,
        RemovalComponent.APPLICATION_SERVICE,
        RemovalComponent.APPLICATION_DATA,
        RemovalComponent.APPLICATION_CONFIG,
        RemovalComponent.NGINX_CONFIG,
        RemovalComponent.LETS_ENCRYPT,
    ))

    assert plan.actions[-1].component is None
    assert plan.actions[-1].resource == "installer_state_metadata"
    assert plan.actions[-1].automatic is True


def test_removing_app_config_automatically_removes_required_service_unit():
    plan = build_removal_plan(selection(RemovalComponent.APPLICATION_CONFIG))

    assert plan.requested == frozenset({RemovalComponent.APPLICATION_CONFIG})
    assert plan.effective == frozenset({
        RemovalComponent.APPLICATION_CONFIG,
        RemovalComponent.APPLICATION_SERVICE,
    })
    service_action = next(
        action for action in plan.actions
        if action.component is RemovalComponent.APPLICATION_SERVICE
    )
    assert service_action.automatic is True
    assert "app.env is required" in service_action.reason



def test_full_plan_removes_account_before_final_installer_metadata():
    plan = build_removal_plan(selection(
        RemovalComponent.APPLICATION_FILES,
        RemovalComponent.APPLICATION_DATA,
        RemovalComponent.APPLICATION_CONFIG,
        RemovalComponent.NGINX_CONFIG,
        RemovalComponent.LETS_ENCRYPT,
        RemovalComponent.SYSTEM_ACCOUNT,
    ))

    resources = [action.resource for action in plan.actions]
    assert plan.remove_install_metadata is True
    assert resources[-2:] == [
        "application_system_account",
        "installer_state_metadata",
    ]

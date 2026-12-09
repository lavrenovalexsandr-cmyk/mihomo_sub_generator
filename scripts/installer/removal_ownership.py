"""Read-only ownership checks for the application's private account.

Only the installer's private data roots are traversed. Symlinks are inspected
with lstat semantics and are never followed. This module never changes owners
or removes filesystem entries.
"""
from __future__ import annotations

import grp
import os
import pwd
import stat
from dataclasses import dataclass
from pathlib import Path

from .removal_preflight import RemovalPreflight
from .settings import (
    APP_NAME,
    CERTBOT_VENV,
    DEPLOY_HOOK,
    CONFIG_DIR,
    ENV_FILE,
    INSTALL_DIR,
    LE_CONFIG_DIR,
    LE_LOGS_DIR,
    LE_WORK_DIR,
    NGINX_MANAGED_CONFIGS,
    RENEW_SERVICE,
    RENEW_TIMER,
    STATE_DIR,
    STATE_FILE,
    UNIT_FILE,
    WEBROOT,
)


@dataclass(frozen=True)
class AccountOwnershipCheck:
    """Verified account IDs and shared roots that can become empty after removal."""

    uid: int | None
    gid: int | None
    empty_parent_directories: tuple[Path, ...]


def _resource_roots() -> tuple[tuple[Path, str], ...]:
    """Return all known resources beneath private roots, including preserved ones."""
    return (
        (INSTALL_DIR / "app", "application_code"),
        (INSTALL_DIR / "templates", "application_templates"),
        (INSTALL_DIR / "requirements.txt", "application_requirements"),
        (INSTALL_DIR / ".venv", "application_virtualenv"),
        (CERTBOT_VENV, "certbot_virtualenv"),
        (STATE_DIR / "app.sqlite3", "sqlite_database"),
        (STATE_DIR / "generated", "generated_files"),
        (LE_WORK_DIR, "letsencrypt_work_directory"),
        (LE_LOGS_DIR, "letsencrypt_logs_directory"),
        (ENV_FILE, "application_env"),
        (STATE_FILE, "installer_state_metadata"),
        (LE_CONFIG_DIR, "letsencrypt_config_and_certificates"),
        (WEBROOT, "acme_webroot"),
        (UNIT_FILE, "application_systemd_unit"),
        (RENEW_SERVICE, "certbot_renewal_service"),
        (RENEW_TIMER, "certbot_renewal_timer"),
        (DEPLOY_HOOK, "certificate_deploy_hook"),
        *((path, "managed_nginx_config") for path in NGINX_MANAGED_CONFIGS),
    )


def _is_selected(path: Path, selected_paths: tuple[Path, ...]) -> bool:
    return any(path == selected or path.is_relative_to(selected) for selected in selected_paths)


def _known_resource_for(path: Path, resources: tuple[tuple[Path, str], ...]) -> bool:
    return any(path == resource or path.is_relative_to(resource) for resource, _ in resources)


def _has_known_descendant(path: Path, resources: tuple[tuple[Path, str], ...]) -> bool:
    return any(resource.is_relative_to(path) and resource != path for resource, _ in resources)


def _check_node_ownership(
    path: Path, uid: int | None, gid: int | None
) -> os.stat_result:
    try:
        info = path.lstat()
    except OSError as exc:
        raise RuntimeError(f"Cannot safely inspect ownership of {path}: {exc}") from exc
    if (uid is not None and info.st_uid == uid) or (gid is not None and info.st_gid == gid):
        raise RuntimeError(
            f"Cannot remove system account {APP_NAME}: retained resource "
            f"is owned by its UID/GID: {path}"
        )
    return info


def _scan_preserved_tree(
    path: Path,
    *,
    uid: int | None,
    gid: int | None,
    resources: tuple[tuple[Path, str], ...],
    selected_paths: tuple[Path, ...],
) -> None:
    if _is_selected(path, selected_paths):
        return
    info = _check_node_ownership(path, uid, gid)
    if not stat.S_ISDIR(info.st_mode):
        return

    try:
        entries = list(os.scandir(path))
    except OSError as exc:
        raise RuntimeError(f"Cannot safely inspect directory {path}: {exc}") from exc

    for entry in entries:
        child = Path(entry.path)
        if _is_selected(child, selected_paths):
            continue
        if not _known_resource_for(child, resources) and not _has_known_descendant(child, resources):
            raise RuntimeError(
                f"Cannot remove system account {APP_NAME}: unknown retained path "
                f"inside a managed directory: {child}"
            )
        _scan_preserved_tree(
            child,
            uid=uid,
            gid=gid,
            resources=resources,
            selected_paths=selected_paths,
        )


def check_account_ownership(
    preflight: RemovalPreflight,
    *,
    user_lookup=None,
    group_lookup=None,
    passwd_lookup=None,
) -> AccountOwnershipCheck:
    """Fail closed if any retained managed resource uses the app UID or GID.

    The selected resource paths are treated as scheduled for removal. Common
    parent directories are returned only when no retained entries will remain
    after those selected paths are removed; the caller may later attempt rmdir
    after resource deletion. No filesystem mutation occurs here.
    """
    get_user = user_lookup or pwd.getpwnam
    get_group = group_lookup or grp.getgrnam
    get_passwd_entries = passwd_lookup or pwd.getpwall
    try:
        account = get_user(APP_NAME)
    except KeyError:
        account = None
    try:
        group = get_group(APP_NAME)
    except KeyError:
        group = None

    if account is None and group is None:
        return AccountOwnershipCheck(uid=None, gid=None, empty_parent_directories=())
    uid = account.pw_uid if account is not None else None
    gid = group.gr_gid if group is not None else None
    if account is not None and group is not None and account.pw_gid != group.gr_gid:
        raise RuntimeError(
            f"Cannot remove system account {APP_NAME}: the named group is not "
            "the account's private primary group"
        )
    if group is not None and getattr(group, "gr_mem", ()):
        raise RuntimeError(
            f"Cannot remove system account {APP_NAME}: the named group has "
            "other supplementary members"
        )
    if group is not None:
        try:
            other_primary_users = [
                entry.pw_name
                for entry in get_passwd_entries()
                if entry.pw_name != APP_NAME and entry.pw_gid == group.gr_gid
            ]
        except Exception as exc:
            raise RuntimeError(
                f"Cannot verify primary-group usage for {APP_NAME}: {exc}"
            ) from exc
        if other_primary_users:
            raise RuntimeError(
                f"Cannot remove system group {APP_NAME}: it is also the primary "
                f"group of other accounts: {', '.join(other_primary_users)}"
            )
    selected_paths = tuple(
        path
        for _resource, paths in preflight.paths
        for path in paths
    )
    resources = _resource_roots()

    shared_roots = (INSTALL_DIR, STATE_DIR, CONFIG_DIR)
    empty_roots: list[Path] = []
    non_empty_roots: list[Path] = []
    for root in shared_roots:
        if root.is_symlink():
            raise RuntimeError(f"Cannot safely inspect managed directory symlink: {root}")
        if root.exists() and os.path.ismount(root):
            raise RuntimeError(f"Cannot safely inspect managed mount point: {root}")
        if not root.exists():
            continue
        try:
            root_info = root.lstat()
        except OSError as exc:
            raise RuntimeError(f"Cannot safely inspect ownership of {root}: {exc}") from exc
        try:
            entries = list(os.scandir(root))
        except OSError as exc:
            raise RuntimeError(f"Cannot safely inspect directory {root}: {exc}") from exc

        retained_entries = [
            Path(entry.path)
            for entry in entries
            if not _is_selected(Path(entry.path), selected_paths)
        ]
        if retained_entries and (
            (uid is not None and root_info.st_uid == uid)
            or (gid is not None and root_info.st_gid == gid)
        ):
            raise RuntimeError(
                f"Cannot remove system account {APP_NAME}: retained managed directory "
                f"is owned by its UID/GID: {root}"
            )
        for child in retained_entries:
            if not _known_resource_for(child, resources) and not _has_known_descendant(child, resources):
                raise RuntimeError(
                    f"Cannot remove system account {APP_NAME}: unknown retained path "
                    f"inside a managed directory: {child}"
                )
            _scan_preserved_tree(
                child,
                uid=uid,
                gid=gid,
                resources=resources,
                selected_paths=selected_paths,
            )
        if retained_entries:
            non_empty_roots.append(root)
        else:
            empty_roots.append(root)

    # ACME webroot is a standalone managed directory rather than a child of a
    # shared root. It is checked separately unless selected for removal.
    if WEBROOT.exists() and not _is_selected(WEBROOT, selected_paths):
        if WEBROOT.is_symlink() or os.path.ismount(WEBROOT):
            raise RuntimeError(f"Cannot safely inspect managed ACME webroot: {WEBROOT}")
        _scan_preserved_tree(
            WEBROOT,
            uid=uid,
            gid=gid,
            resources=resources,
            selected_paths=selected_paths,
        )

    external_resources = (
        UNIT_FILE,
        RENEW_SERVICE,
        RENEW_TIMER,
        DEPLOY_HOOK,
        *NGINX_MANAGED_CONFIGS,
        *((Path(preflight.state.nginx_config_file),)
          if preflight.state.nginx_config_file else ()),
    )
    for path in external_resources:
        if not path.exists() and not path.is_symlink():
            continue
        if path.is_symlink() or os.path.ismount(path):
            raise RuntimeError(f"Cannot safely inspect managed resource: {path}")
        if not _is_selected(path, selected_paths):
            _scan_preserved_tree(
                path,
                uid=uid,
                gid=gid,
                resources=resources,
                selected_paths=selected_paths,
            )

    # Inspect external managed resources before reporting non-empty shared
    # roots. A retained systemd unit, for example, may be the more important
    # reason account deletion is unsafe and should be reported precisely.
    if non_empty_roots:
        root = non_empty_roots[0]
        raise RuntimeError(
            f"Cannot remove system account {APP_NAME}: managed directory "
            f"will remain non-empty after the selected removal: {root}"
        )

    return AccountOwnershipCheck(
        uid=uid,
        gid=gid,
        empty_parent_directories=tuple(empty_roots),
    )

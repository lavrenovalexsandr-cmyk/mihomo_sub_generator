"""Canonical names, paths and shared switches for the VPS installer."""
from pathlib import Path


APP_NAME = "mihomo-sub-generator"
MANAGED_MARKER = f"# Managed by {APP_NAME}. Do not edit."
SERVICE_NAME = APP_NAME
SERVICE_USER = APP_NAME
SERVICE_GROUP = APP_NAME

INSTALL_DIR = Path("/opt") / APP_NAME
STATE_DIR = Path("/var/lib") / APP_NAME
CONFIG_DIR = Path("/etc") / APP_NAME
STATE_FILE = CONFIG_DIR / "install.json"
ENV_FILE = CONFIG_DIR / "app.env"

SYSTEMD_DIR = Path("/etc/systemd/system")
UNIT_FILE = SYSTEMD_DIR / f"{SERVICE_NAME}.service"
RENEW_SERVICE = SYSTEMD_DIR / f"{APP_NAME}-certbot-renew.service"
RENEW_TIMER = SYSTEMD_DIR / f"{APP_NAME}-certbot-renew.timer"

NGINX_CONFIG_DIR = Path("/etc/nginx/conf.d")
NGINX_IP_MANAGED_CONF = NGINX_CONFIG_DIR / f"{APP_NAME}-ip.conf"
NGINX_DOMAIN_MANAGED_CONF = NGINX_CONFIG_DIR / f"{APP_NAME}-domain.conf"
NGINX_MANAGED_CONFIGS = (
    NGINX_IP_MANAGED_CONF,
    NGINX_DOMAIN_MANAGED_CONF,
)

CERTBOT_VENV = INSTALL_DIR / "certbot"
LE_CONFIG_DIR = CONFIG_DIR / "letsencrypt"
LE_WORK_DIR = STATE_DIR / "letsencrypt-work"
LE_LOGS_DIR = STATE_DIR / "letsencrypt-logs"
WEBROOT = Path("/var/lib") / f"{APP_NAME}-acme"
DEPLOY_HOOK = Path("/usr/local/sbin") / f"{APP_NAME}-cert-deploy"
SYSTEM_LETSENCRYPT_LIVE_DIR = Path("/etc/letsencrypt/live")

APT_GET = "/usr/bin/apt-get"
SYSTEMCTL = "/usr/bin/systemctl"
NGINX = "/usr/sbin/nginx"
OPENSSL = "/usr/bin/openssl"
CURL = "/usr/bin/curl"
USERADD = "/usr/sbin/useradd"
USERDEL = "/usr/sbin/userdel"
GROUPDEL = "/usr/sbin/groupdel"

# Keep all ACME issuance in the untrusted staging environment until explicitly changed.
USE_LETSENCRYPT_STAGING = True

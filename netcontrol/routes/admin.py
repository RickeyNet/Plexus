"""
admin.py -- Core admin routes: capabilities, security-check, users CRUD,
access-groups CRUD, audit-events, login-rules, auth-config, retention cleanup.

Domain-specific admin routes (discovery-sync, topology-discovery, config-drift,
config-backups, compliance, monitoring, SNMP) remain in app.py for now.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from datetime import UTC, datetime

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from routes.secret_resolver import referenced_secret_names, schema_secret_references, secret_rule

import netcontrol.routes.state as state
from netcontrol import (
    account_rules,
    idle_accounts,
    lab_images,
    ldap_recheck,
    listener_sources,
    oidc,
    poller_health,
    public_url,
    saml,
)
from netcontrol.job_inputs import is_open_rule
from netcontrol.mcp import auth as mcp_auth
from netcontrol.object_scope import scope_for_user
from netcontrol.routes.auth import (
    _oidc_redirect_uri,
    _session_cookie_secure,
    ldap_sign_in_in_use,
    oidc_default_redirect_uri,
    saml_acs_url,
    saml_default_sp_urls,
    saml_sp_entity_id,
    sign_in_in_use,
    unknown_password_hash,
    username_taken,
)
from netcontrol.routes.outbound_http import OutboundRequestError, guard_host
from netcontrol.routes.shared import _audit, _corr_id, _get_session, _session_user, request_session
from netcontrol.routes.state import _env_flag
from netcontrol.secret_fields import (
    SECRET_MASK,
    SIEM_SINK_SECRET_FIELDS,
    compared_tls_verify,
    refuse_secret_reuse,
    url_origin,
)
from netcontrol.sso import DISPLAY_NAME_MAX_LENGTH, clean_display_name
from netcontrol.telemetry import configure_logging, configure_syslog_logging, syslog_logging_enabled

LOGGER = configure_logging("plexus.admin")

# ── Late-binding dependency injection ─────────────────────────────────────────

_require_admin = None
_hash_password_fn = None
_get_user_features_fn = None
_cleanup_expired_jobs_fn = None


def _app_module():
    """Return the netcontrol.app module for late-bound lookups.

    This allows tests to monkeypatch ``app_module.X`` and have the patched
    version picked up by functions in this module.
    """
    return sys.modules["netcontrol.app"]


def init_admin(
    *,
    require_admin_fn,
    hash_password_fn,
    get_user_features_fn,
    cleanup_expired_jobs_fn,
):
    """Called from app.py after helpers are defined."""
    global _require_admin, _hash_password_fn, _get_user_features_fn
    global _cleanup_expired_jobs_fn
    _require_admin = require_admin_fn
    _hash_password_fn = hash_password_fn
    _get_user_features_fn = get_user_features_fn
    _cleanup_expired_jobs_fn = cleanup_expired_jobs_fn


# ── Pydantic models ──────────────────────────────────────────────────────────


class AdminUserCreateRequest(BaseModel):
    username: str
    password: str
    display_name: str = Field(default="", max_length=DISPLAY_NAME_MAX_LENGTH)
    role: str = "user"
    group_ids: list[int] = []
    # The admin knows this password: true makes the user replace it at the
    # first sign-in.
    must_change_password: bool = False


class AdminUserUpdateRequest(BaseModel):
    username: str | None = None
    display_name: str | None = Field(default=None, max_length=DISPLAY_NAME_MAX_LENGTH)
    role: str | None = None
    session_never_expires: bool | None = None
    # Switch the account off (or back on) without deleting it.
    disabled: bool | None = None
    # Which sign-in provider the account belongs to (ACCOUNT_PROVIDERS).
    auth_provider: str | None = None
    # Forget the SSO subject or LDAP entry the account is bound to; the next
    # sign-in through its provider binds its own.
    forget_sign_in_binding: bool | None = None


# The values of ``users.auth_provider`` an admin may set: "local" (stored as
# an empty string) or the external provider whose sign-ins may use the
# account (``auth.upsert_external_user`` refuses every other one).
ACCOUNT_PROVIDERS = ("local", "ldap", "radius", "tacacs", "oidc", "saml")
# How messages for an admin name the external ones.
_PROVIDER_LABELS = {"ldap": "LDAP", "radius": "RADIUS", "tacacs": "TACACS+", "oidc": "OIDC", "saml": "SAML"}


def _requested_account_provider(value: str | None) -> str | None:
    """The stored form of a requested ``auth_provider`` ("" for local), None
    when the request does not set one; 400 for an unknown provider."""
    if value is None:
        return None
    provider = value.strip().lower()
    if provider not in ACCOUNT_PROVIDERS:
        raise HTTPException(status_code=400, detail=f"auth_provider must be one of: {', '.join(ACCOUNT_PROVIDERS)}")
    return "" if provider == "local" else provider


class AdminUserPasswordResetRequest(BaseModel):
    new_password: str
    # True makes the user replace this password at the next sign-in.
    must_change_password: bool = False


class AdminUserGroupAssignmentRequest(BaseModel):
    group_ids: list[int]


class InventoryScopeGrant(BaseModel):
    inventory_group_id: int
    can_write: bool = False


class AdminAccessGroupCreateRequest(BaseModel):
    name: str
    description: str = ""
    feature_keys: list[str] = []
    # "all" (every device) or "groups" (only inventory_scopes and their sub-groups).
    object_scope: str = "all"
    inventory_scopes: list[InventoryScopeGrant] = Field(default_factory=list, max_length=500)


class AdminAccessGroupUpdateRequest(BaseModel):
    name: str
    description: str = ""
    feature_keys: list[str] = []
    # Omitted: the scope and its grants stay as they are.
    object_scope: str | None = None
    inventory_scopes: list[InventoryScopeGrant] = Field(default_factory=list, max_length=500)


class AdminLoginRulesRequest(BaseModel):
    max_attempts: int
    lockout_time: int
    rate_limit_window: int
    rate_limit_max: int
    session_idle_timeout: int = 1800
    # Omitted = keep the saved value (a client that does not know the field).
    external_idle_days: int | None = None


class RadiusConfigRequest(BaseModel):
    enabled: bool = False
    server: str = ""
    port: int = 1812
    secret: str = ""
    timeout: int = 5
    # Omitted = keep the saved setting (on for a new install).
    enforce_message_authenticator: bool | None = None
    fallback_to_local: bool = True
    fallback_on_reject: bool = False
    default_group_ids: list[int] = []


class TacacsConfigRequest(BaseModel):
    enabled: bool = False
    server: str = ""
    port: int = 49
    secret: str = ""
    timeout: int = 5
    authen_type: str = "ascii"
    authorize: bool = True
    service: str = "shell"
    role_attribute: str = "plexus-role"
    admin_priv_lvl: int = 15
    default_role: str = "user"
    fallback_to_local: bool = True
    fallback_on_reject: bool = False
    default_group_ids: list[int] = []


class LdapConfigRequest(BaseModel):
    enabled: bool = False
    server: str = ""
    # Omitted = keep the saved value: port, use_ssl, allow_cleartext and
    # username_attribute (LDAPS on 636 and no clear text for a new install).
    port: int | None = None
    use_ssl: bool | None = None
    use_starttls: bool = False
    allow_cleartext: bool | None = None
    tls_verify: str = "demand"
    ca_cert_file: str = ""
    bind_dn: str = ""
    bind_password: str = ""
    base_dn: str = ""
    user_search_filter: str = "(sAMAccountName={username})"
    username_attribute: str | None = None
    user_dn_template: str = ""
    group_search_base: str = ""
    group_search_filter: str = "(&(objectClass=group)(member={user_dn}))"
    admin_group_dn: str = ""
    default_role: str = "user"
    timeout: int = 10
    fallback_to_local: bool = True
    fallback_on_reject: bool = False
    default_group_ids: list[int] = []
    # Omitted = keep the saved value; 0 = off, others are clamped to 5..1440.
    recheck_interval_minutes: int | None = None


class OidcGroupMappingRequest(BaseModel):
    group: str
    access_group_id: int


class OidcConfigRequest(BaseModel):
    enabled: bool = False
    issuer: str = ""
    client_id: str = ""
    # Write-only: answered masked; send the mask back to keep the saved one.
    client_secret: str = ""
    token_auth_method: str = "client_secret_basic"
    scopes: str = "openid profile email"
    username_claim: str = "preferred_username"
    # Omitted = keep the saved setting (older clients do not send it).
    allow_unverified_email: bool | None = None
    display_name_claim: str = "name"
    groups_claim: str = "groups"
    admin_groups: list[str] = []
    default_role: str = "user"
    default_group_ids: list[int] = []
    sync_groups: bool = False
    group_mappings: list[OidcGroupMappingRequest] = []
    button_label: str = "Sign in with SSO"
    primary: bool = False
    redirect_uri: str = ""
    ca_cert_file: str = ""


class SamlConfigRequest(BaseModel):
    enabled: bool = False
    idp_entity_id: str = ""
    idp_sso_url: str = ""
    # PEM (or the bare base64 of metadata); at most 5, for a rollover.
    idp_certs: list[str] = []
    idp_metadata_url: str = ""
    sp_entity_id: str = ""
    acs_url: str = ""
    ca_cert_file: str = ""
    username_attribute: str = ""
    email_attribute: str = ""
    display_name_attribute: str = ""
    groups_attribute: str = "groups"
    # Omitted = keep the saved settings (older clients do not send them).
    subject_attribute: str | None = None
    required_authn_context: list[str] | None = None
    admin_groups: list[str] = []
    default_role: str = "user"
    default_group_ids: list[int] = []
    sync_groups: bool = False
    group_mappings: list[OidcGroupMappingRequest] = []
    button_label: str = "Sign in with SAML"
    primary: bool = False


class SamlMetadataRequest(BaseModel):
    # Pasted metadata XML, or a URL to fetch it from (one of the two).
    xml: str = Field(default="", max_length=1_000_000)
    url: str = ""
    # Picks one IdP from an EntitiesDescriptor.
    entity_id: str = ""
    ca_cert_file: str | None = None


class AuthConfigRequest(BaseModel):
    provider: str = "local"
    default_credential_id: int | None = None
    service_credential_id: int | None = None
    job_retention_days: int = Field(default=30, ge=30)
    # Omitted = keep the saved change log retention (older clients do not send it).
    change_log_retention_days: int | None = Field(
        default=None, ge=state.CHANGE_LOG_RETENTION_MIN_DAYS, le=state.CHANGE_LOG_RETENTION_MAX_DAYS
    )
    radius: RadiusConfigRequest = RadiusConfigRequest()
    tacacs: TacacsConfigRequest = TacacsConfigRequest()
    ldap: LdapConfigRequest = LdapConfigRequest()
    # Omitted = keep the saved OIDC settings (older clients do not send it).
    oidc: OidcConfigRequest | None = None
    # Omitted = keep the saved SAML settings (older clients do not send it).
    saml: SamlConfigRequest | None = None


class OidcTestRequest(BaseModel):
    issuer: str | None = None
    ca_cert_file: str | None = None


class SyslogConfigRequest(BaseModel):
    enabled: bool = False
    host: str = ""
    port: int = Field(default=514, ge=1, le=65535)
    protocol: str = "udp"
    facility: str = "local0"
    level: str = "INFO"
    app_name: str = "plexus"


class SiemSinkRequest(BaseModel):
    """One audit-event and alert forwarding sink. Validated by
    siem_forwarder.sanitize_sink before being stored."""

    id: str = ""  # generated if blank on create
    name: str = ""
    enabled: bool = True
    protocol: str = "udp"  # udp | tcp | tls | https
    format: str = "json"  # cef | json
    host: str = ""
    port: int = Field(default=514, ge=1, le=65535)
    url: str = ""
    bearer_token: str = ""
    tls_verify: bool = True
    tls_ca_pem: str = ""
    tls_client_cert_pem: str = ""
    tls_client_key_pem: str = ""
    severity_floor: str = "info"
    queue_size: int = Field(default=1000, ge=10, le=100_000)
    max_retries: int = Field(default=5, ge=0, le=20)
    backoff_base: float = Field(default=1.0, ge=0.1, le=30.0)
    backoff_cap: float = Field(default=60.0, ge=1.0, le=600.0)
    # What the sink takes (siem_forwarder.SUPPORTED_SOURCES): audit events, alerts
    sources: list[str] = Field(default_factory=lambda: ["audit"], max_length=2)


class NotificationChannelRequest(BaseModel):
    """One outbound alert notification channel. Validated by
    notification_channels.sanitize_channel before being stored."""

    id: str = ""  # generated if blank on create
    name: str = ""
    enabled: bool = True
    type: str = "webhook"
    severity_floor: str = "warning"
    queue_size: int = Field(default=1000, ge=10, le=100_000)
    max_retries: int = Field(default=4, ge=0, le=20)
    backoff_base: float = Field(default=1.0, ge=0.1, le=30.0)
    backoff_cap: float = Field(default=60.0, ge=1.0, le=600.0)
    # email
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    smtp_username: str = ""
    smtp_password: str = ""
    mail_from: str = ""
    mail_to: str = ""
    # pagerduty: integration key; opsgenie: API key
    routing_key: str = ""
    opsgenie_region: str = Field(default="us", max_length=10)
    # servicenow / jira: instance address, user name, password or API token,
    # Jira project key or ServiceNow assignment group, Jira issue type,
    # Jira resolve transition or ServiceNow close code
    ticket_url: str = Field(default="", max_length=500)
    ticket_username: str = Field(default="", max_length=200)
    ticket_token: str = Field(default="", max_length=2000)
    ticket_project: str = Field(default="", max_length=200)
    ticket_issue_type: str = Field(default="", max_length=100)
    ticket_resolve_as: str = Field(default="", max_length=100)
    # pagerduty / servicenow / jira: signs inbound acknowledge / resolve messages
    inbound_secret: str = Field(default="", max_length=500)
    # webhook
    webhook_url: str = ""
    webhook_auth_header: str = ""
    webhook_auth_value: str = ""
    verify_tls: bool = True
    # teams
    teams_webhook_url: str = ""
    # Slack/Webex/Matrix/Session destination
    chat_channel: str = Field(default="", max_length=200)
    # Matrix/Session relay
    relay_url: str = ""
    relay_token: str = ""
    # Notice templates (notification_channels.TEMPLATE_VARIABLES); empty: built-in wording
    title_template: str = Field(default="", max_length=300)
    body_template: str = Field(default="", max_length=4000)
    # Storm control: at most this many notices per window, the rest as one digest (0: off)
    rate_limit_count: int = Field(default=0, ge=0, le=10_000)
    rate_limit_window_seconds: int = Field(default=300, ge=10, le=86_400)


class NotificationRouteRequest(BaseModel):
    """One routing rule (``notification_channels.RouteRule``): an alert that
    matches every condition it sets is also sent to its channels."""

    id: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=200)
    enabled: bool = True
    channel_ids: list[str] = Field(default_factory=list, max_length=200)
    group_ids: list[int] = Field(default_factory=list, max_length=200)
    site_ids: list[int] = Field(default_factory=list, max_length=200)
    severities: list[str] = Field(default_factory=list, max_length=3)
    sources: list[str] = Field(default_factory=list, max_length=200)
    stop: bool = False


class NotificationRoutesRequest(BaseModel):
    """The whole ordered list of routing rules (it replaces the stored one)."""

    routes: list[NotificationRouteRequest] = Field(default_factory=list, max_length=200)


class NotificationDefaultsRequest(BaseModel):
    """The set of channels used for alerts not tied to a user rule."""

    default_channel_ids: list[str] = Field(default_factory=list)


class PublicUrlRequest(BaseModel):
    """The public base URL alert messages build their links on; empty
    clears it. Checked by ``public_url.normalize`` (400 with its reason)."""

    base_url: str = Field(default="", max_length=2048)


# ── Helpers ───────────────────────────────────────────────────────────────────

FEATURE_FLAGS = state.FEATURE_FLAGS
APP_API_TOKEN = os.getenv("APP_API_TOKEN", "").strip()
APP_HTTPS_ENABLED = state.APP_HTTPS_ENABLED
APP_HSTS_ENABLED = state.APP_HSTS_ENABLED
APP_HSTS_MAX_AGE = state.APP_HSTS_MAX_AGE
APP_CORS_ALLOW_ORIGINS = state.APP_CORS_ALLOW_ORIGINS
_CSRF_PROTECTED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _validate_feature_keys(feature_keys: list[str]) -> list[str]:
    valid = []
    seen = set()
    for key in feature_keys:
        if key in FEATURE_FLAGS and key not in seen:
            valid.append(key)
            seen.add(key)
    return valid


async def _admin_user_payload(user: dict) -> dict:
    group_ids = await db.get_user_group_ids(int(user["id"]))
    features = await _get_user_features_fn(user)
    return {
        "id": user["id"],
        "username": user["username"],
        "display_name": user.get("display_name") or user["username"],
        "role": user.get("role", "user"),
        "created_at": user.get("created_at"),
        "group_ids": group_ids,
        "feature_access": features,
        "session_never_expires": bool(user.get("session_never_expires")),
        "disabled": bool(user.get("disabled")),
        "object_scope_restricted": (await scope_for_user(user)).restricted,
        # The provider whose sign-ins use this account ("local": its own password).
        "auth_provider": user.get("auth_provider") or "local",
        # Bound to an SSO subject or an LDAP entry: a sign-in by another
        # identity under the same name is refused.
        "sign_in_bound": bool(user.get("sign_in_bound")),
    }


def _sign_in_provider_warnings(auth_config: dict) -> list[str]:
    """Security-check warnings for the enabled sign-in providers: settings
    that leave a password or a sign-in decision unprotected on the network,
    or that make every directory user an admin."""
    warnings: list[str] = []
    radius = auth_config.get("radius") or {}
    if radius.get("enabled") and not radius.get("enforce_message_authenticator"):
        warnings.append(
            "RADIUS is enabled without Message-Authenticator enforcement: a reply can be forged on the network "
            "path to the server (CVE-2024-3596). Turn on 'Require Message-Authenticator' once the server sends it."
        )
    ldap = auth_config.get("ldap") or {}
    if ldap.get("enabled"):
        if not state.ldap_uses_tls(ldap):
            warnings.append(
                "LDAP is enabled without TLS: the bind password and every user's password cross the network "
                "in clear text. Turn on 'Use SSL' or 'Use STARTTLS'."
            )
        elif str(ldap.get("tls_verify") or "demand") != "demand":
            warnings.append(
                "LDAP certificate verification is below 'demand': the connection is encrypted but the server "
                "is not authenticated."
            )
        user_filter = str(ldap.get("user_search_filter") or "")
        if user_filter.count("{username}") > 1 and not ldap.get("username_attribute"):
            warnings.append(
                "The LDAP user search filter matches the sign-in name against more than one attribute and no "
                "'Username attribute' is set: one person gets one Plexus account per way of typing their name."
            )
    oidc_cfg = auth_config.get("oidc") or {}
    if oidc_cfg.get("enabled") and oidc_cfg.get("username_claim") == "email" and oidc_cfg.get("allow_unverified_email"):
        warnings.append(
            "OIDC names accounts by email and accepts addresses the provider does not mark verified: use a "
            "username claim people cannot edit, or turn off 'Allow unverified email'."
        )
    warnings.extend(_ldap_recheck_warnings(auth_config))
    for key in ("tacacs", "ldap", "oidc", "saml"):
        label = _PROVIDER_LABELS[key]
        block = auth_config.get(key) or {}
        if block.get("enabled") and block.get("default_role") == "admin":
            warnings.append(
                f"{label} default role is admin: every account that signs in through it becomes an administrator."
            )
    return warnings


def _ldap_recheck_warnings(auth_config: dict) -> list[str]:
    """The security-check warning while LDAP is the sign-in in use and its
    accounts are not re-checked against the directory between sign-ins
    (``netcontrol.ldap_recheck``)."""
    if not ldap_sign_in_in_use(auth_config):
        return []
    reason = ldap_recheck.off_reason(auth_config)
    if not reason:
        return []
    return [
        f"LDAP accounts are not re-checked against the directory between sign-ins ({reason}): a person "
        "removed or disabled in the directory keeps their open sessions and AI access tokens until an "
        "admin disables the account."
    ]


async def _ldap_recheck_refused_warnings(auth_config: dict) -> list[str]:
    """The security-check warning while LDAP is the sign-in in use and the
    last re-check refused to disable accounts. The outcome is read from the
    database, so every app process shows it."""
    if not ldap_sign_in_in_use(auth_config):
        return []
    tripped = await ldap_recheck.breaker_outcome()
    if not tripped:
        return []
    found = (
        f"found none of the {tripped['checked']} accounts it checked"
        if tripped.get("none_found")
        else f"would have disabled {tripped['would_disable']} of {tripped['checked']} accounts"
    )
    return [
        f"The last LDAP re-check {found} and disabled none: check the LDAP settings and the directory, "
        "and disable by hand the accounts of people who left. The warning clears after a re-check that "
        "does not stop."
    ]


async def _unused_sign_in_warnings(auth_config: dict) -> list[str]:
    """One warning per external sign-in that is not in use but still has
    enabled accounts, naming them: they cannot sign in, their AI access
    tokens are refused, work in their name does not run
    (``shared.unattended_refusal``), and nothing checks them against their
    provider."""
    by_provider: dict[str, list[str]] = {}
    for user in await db.get_all_users():
        provider = str(user.get("auth_provider") or "")
        if not user.get("disabled") and not sign_in_in_use(provider, auth_config):
            by_provider.setdefault(provider, []).append(str(user["username"]))
    return [
        f"{len(names)} enabled account(s) belong to the {_PROVIDER_LABELS.get(provider, provider)} sign-in, "
        f"which is not in use: {_listed_names(names)}. They cannot sign in, their AI access tokens are "
        "refused, and jobs, schedules and chat commands in their name do not run. Disable or delete the "
        "accounts of people who left; give the others another sign-in under Edit User Account."
        for provider, names in sorted(by_provider.items())
    ]


async def _idle_account_warnings() -> list[str]:
    """Security-check warnings of the idle rule for external accounts
    (``netcontrol.idle_accounts``): the rule is off while such accounts
    exist, accounts it disables within ``WARN_WITHIN_DAYS``, accounts a
    stricter limit disables when its grace period is over, and accounts
    past the limit in effect that are still enabled. Accounts the rule does
    not cover (local, session never expires) raise nothing."""
    accounts = await idle_accounts.covered_accounts()
    if not accounts:
        return []
    limit = idle_accounts.idle_days()
    if not limit:
        return [
            "External accounts are never disabled for inactivity (Login Rules, External account idle limit "
            f"is 0): {len(accounts)} enabled LDAP, RADIUS, TACACS+, OIDC or SAML account(s) stay usable, with their "
            "AI access tokens, after the person has left, until an admin disables them."
        ]
    now = datetime.now(UTC)
    rule = await idle_accounts.load_state()
    # Differs from ``limit`` while a stricter limit does not apply yet.
    in_effect = idle_accounts.limit_in_effect(rule, limit, now)
    soon: list[str] = []
    waiting: list[str] = []
    past: list[str] = []
    for account in accounts:
        idle = idle_accounts.idle_since(account, now)
        provider = str(account.get("auth_provider") or "")
        label = f"{account['username']} ({_PROVIDER_LABELS.get(provider, provider)})"
        if in_effect and idle >= in_effect:
            past.append(label)
        elif idle >= limit:
            waiting.append(label)
        elif idle >= idle_accounts.warn_from_days(limit):
            soon.append(label)
    warnings: list[str] = []
    applies_from = rule.applies_from()
    if waiting and applies_from is not None:
        warnings.append(
            f"The idle limit for external accounts was set to {limit} days and applies from "
            f"{applies_from.strftime('%Y-%m-%d %H:%M')} UTC: {len(waiting)} account(s) not used for that long are "
            f"disabled then: {_listed_names(waiting)}. Raise the limit before then to keep them."
        )
    if soon:
        warnings.append(
            f"{len(soon)} external account(s) will be disabled for inactivity within "
            f"{idle_accounts.WARN_WITHIN_DAYS} days: {_listed_names(soon)}. A sign-in keeps an account."
        )
    most = ldap_recheck.breaker_limit(len(accounts))
    if len(past) > most:
        # The hourly check waits before it disables this many
        # (``idle_accounts._held``); until its first run saw them, the wait
        # has no end yet.
        held_until = rule.held_until()
        when = (
            f"from {held_until.strftime('%Y-%m-%d %H:%M')} UTC"
            if held_until
            else f"{idle_accounts.GRACE_HOURS} hours after the next hourly check"
        )
        warnings.append(
            f"{len(past)} external account(s) have not been used for {in_effect} days or more and are still "
            f"enabled: {_listed_names(past)}. That is more than the {most} one hourly check disables, so they "
            f"are disabled {when}. Check the server's clock and whether the database was restored from an old "
            "backup; raise the idle limit or set it to 0 before then to keep the accounts."
        )
    elif past:
        warnings.append(
            f"{len(past)} external account(s) have not been used for {in_effect} days or more and are still "
            f"enabled: {_listed_names(past)}. The last enabled admin is never disabled for inactivity; the "
            "others are disabled at the next hourly check."
        )
    return warnings


# How many names one security-check warning lists.
_WARNING_NAME_LIMIT = 10


def _listed_names(names: list[str]) -> str:
    """``names`` as the list a security-check warning shows: the first
    ``_WARNING_NAME_LIMIT``, then how many more there are."""
    listed = ", ".join(names[:_WARNING_NAME_LIMIT])
    if len(names) > _WARNING_NAME_LIMIT:
        listed += f" and {len(names) - _WARNING_NAME_LIMIT} more"
    return listed


async def _secret_variable_warnings() -> list[str]:
    """A warning naming the secret variables left on the open "Usable by"
    rule (``usable_by`` empty): every user who can run a job may have them
    resolved. A rule that names a role or an access group, "Every user"
    included, was chosen by an admin and raises nothing. Then the warning of
    ``_unchecked_secret_reference_warnings`` for the secrets that do have a
    rule."""
    secrets_rows = await db.get_all_secret_variables()
    names = [str(row["name"]) for row in secrets_rows if is_open_rule(secret_rule(row.get("usable_by")))]
    restricted = {str(row["name"]) for row in secrets_rows} - set(names)
    warnings: list[str] = []
    if names:
        warnings.append(
            f'{len(names)} secret variable(s) have no "Usable by" rule, so every user who can run a job '
            f"may use them: {_listed_names(names)}. Set a rule on each under Secret Variables."
        )
    warnings.extend(await _unchecked_secret_reference_warnings(restricted))
    return warnings


async def _unchecked_secret_reference_warnings(restricted: set[str]) -> list[str]:
    """A warning naming the templates and playbooks that reference a secret
    variable with a "Usable by" rule (``restricted``) and have no recorded
    saver (``updated_by``): they were saved before a save checked that the
    saver may use each secret they name, so nobody knows whether it was
    allowed. Saving one runs that check and records the saver. A template's
    body is checked, a playbook's input schema (the text a save checks).
    Rows a Git source owns come from a repository only an admin connects
    and raise nothing."""
    if not restricted:
        return []
    found: list[str] = []
    for tpl in await db.get_all_templates():
        if tpl.get("updated_by") or tpl.get("git_source_id"):
            continue
        if referenced_secret_names([str(tpl.get("content") or "")]) & restricted:
            variant = f" ({tpl['device_type']})" if tpl.get("device_type") else ""
            found.append(f'template "{tpl["name"]}"{variant}')
    for playbook in await db.get_all_playbooks():
        if playbook.get("updated_by") or playbook.get("git_source_id"):
            continue
        texts, defaults = schema_secret_references(playbook.get("input_schema"))
        if referenced_secret_names(texts, names=defaults) & restricted:
            found.append(f'playbook "{playbook["name"]}"')
    if not found:
        return []
    return [
        f'{len(found)} template(s) or playbook(s) reference a secret variable that has a "Usable by" rule but '
        f"have no recorded saver, so nobody checked that whoever wrote them may use it: {_listed_names(found)}. "
        "Open and save each one (Templates, or a playbook's inputs): the save checks every secret it names "
        "against you and records you as its saver."
    ]


async def _mcp_token_warnings() -> list[str]:
    """Warnings naming the AI access (MCP) tokens that never expire (rows
    without an expiry date; every new token gets one and an upgrade dated
    the old ones) and those that end within
    ``mcp_auth.TOKEN_ENDS_SOON_DAYS``, so whatever uses one does not stop
    without notice. A revoked token, or one whose owner's account is gone,
    is no longer accepted and raises nothing."""
    undated: list[str] = []
    ending: list[str] = []
    for token in await db.list_mcp_tokens():
        if token.get("revoked_at") or not token.get("owner_username"):
            continue
        expires_at = str(token.get("expires_at") or "").strip()
        if not expires_at:
            undated.append(str(token["name"]))
        elif mcp_auth.ends_soon(expires_at):
            ending.append(str(token["name"]))
    warnings: list[str] = []
    if undated:
        warnings.append(
            f"{len(undated)} AI access token(s) have no expiry date and work until they are revoked: "
            f"{_listed_names(undated)}. Give each a date with Change expiry under Settings > AI Access."
        )
    if ending:
        warnings.append(
            f"{len(ending)} AI access token(s) end within {mcp_auth.TOKEN_ENDS_SOON_DAYS} days: "
            f"{_listed_names(ending)}. Use Change expiry under Settings > AI Access for those still in use; "
            "an expired token cannot be brought back."
        )
    return warnings


def _security_check_payload() -> dict:
    """Build a runtime snapshot of transport and app hardening settings.

    Looks up config values through the app module so tests can monkeypatch them.
    """
    _app = _app_module()
    _https = getattr(_app, "APP_HTTPS_ENABLED", APP_HTTPS_ENABLED)
    _hsts = getattr(_app, "APP_HSTS_ENABLED", APP_HSTS_ENABLED)
    _hsts_age = getattr(_app, "APP_HSTS_MAX_AGE", APP_HSTS_MAX_AGE)
    _https_redirect = getattr(_app, "APP_HTTPS_REDIRECT", getattr(state, "APP_HTTPS_REDIRECT", False))
    _cors = getattr(_app, "APP_CORS_ALLOW_ORIGINS", APP_CORS_ALLOW_ORIGINS)
    _api_token = getattr(_app, "APP_API_TOKEN", APP_API_TOKEN)

    api_token_required = _env_flag("APP_REQUIRE_API_TOKEN", False)
    warnings = []
    if not _https:
        warnings.append(
            "APP_HTTPS is false: browser traffic may be sent over HTTP if your proxy does not enforce HTTPS."
        )
    if not _hsts:
        warnings.append("APP_HSTS is false: browsers are not instructed to enforce HTTPS for future requests.")
    if not _https_redirect:
        warnings.append(
            "APP_HTTPS_REDIRECT is false: plaintext HTTP requests are not redirected to HTTPS at the app level."
        )
    if not api_token_required:
        warnings.append("APP_REQUIRE_API_TOKEN is false: non-session API calls are not forced to present an API token.")
    if not _api_token:
        warnings.append("APP_API_TOKEN is not set: token-based API auth cannot be used.")
    cookie_secure = _session_cookie_secure()
    if not cookie_secure:
        warnings.append(
            "The session cookie is issued without Secure (APP_HTTPS and APP_COOKIE_SECURE are both false): "
            "set APP_COOKIE_SECURE=true when TLS ends at a reverse proxy."
        )
    warnings.extend(_sign_in_provider_warnings(state.AUTH_CONFIG))

    return {
        "ok": True,
        "transport": {
            "https_enabled": _https,
            "https_redirect": _https_redirect,
            "hsts_enabled": _hsts,
            "hsts_max_age": max(0, _hsts_age),
        },
        "cookies": {
            "session_cookie_secure": cookie_secure,
            "session_cookie_httponly": True,
            "session_cookie_samesite": "strict",
        },
        "cors": {
            "allow_origins": _cors,
            "allow_credentials": True,
        },
        "auth": {
            "csrf_protected_methods": sorted(_CSRF_PROTECTED_METHODS),
            "api_token_required": api_token_required,
            "api_token_configured": bool(_api_token),
        },
        "warnings": warnings,
    }


# ── Router ────────────────────────────────────────────────────────────────────

router = APIRouter()


def _admin_dep():
    """Return the require_admin dependency; resolved at call time."""
    return Depends(lambda request: _require_admin(request))


@router.get("/api/admin/capabilities")
async def admin_capabilities():
    return {
        "feature_flags": FEATURE_FLAGS,
        "auth_providers": ["local", "radius", "tacacs", "ldap"],
        "feature_visibility": {
            "catalog": state.FEATURE_VISIBILITY_CATALOG,
            "hidden": list(state.FEATURE_VISIBILITY_HIDDEN),
        },
    }


class AdminFeatureVisibilityRequest(BaseModel):
    hidden: list[str] = []


@router.get("/api/admin/feature-visibility")
async def admin_get_feature_visibility():
    return {
        "catalog": state.FEATURE_VISIBILITY_CATALOG,
        "hidden": list(state.FEATURE_VISIBILITY_HIDDEN),
    }


@router.put("/api/admin/feature-visibility")
async def admin_update_feature_visibility(body: AdminFeatureVisibilityRequest, request: Request):
    sanitized = state._sanitize_feature_visibility(body.hidden)
    state.FEATURE_VISIBILITY_HIDDEN = sanitized
    await db.set_auth_setting("feature_visibility", {"hidden": sanitized})
    session = _get_session(request)
    await _audit(
        "auth",
        "feature_visibility.update",
        user=session["user"] if session else "",
        detail=f"hidden={sanitized}",
        correlation_id=_corr_id(request),
    )
    return {
        "catalog": state.FEATURE_VISIBILITY_CATALOG,
        "hidden": list(state.FEATURE_VISIBILITY_HIDDEN),
    }


class AdminLabImageAllowlistRequest(BaseModel):
    entries: list[str] = []


@router.get("/api/admin/lab-image-allowlist")
async def admin_get_lab_image_allowlist():
    """The container images (or registry / repository prefixes) users who
    are not admins may deploy in the lab (``netcontrol.lab_images``)."""
    return {"entries": await lab_images.load_allowlist()}


@router.put("/api/admin/lab-image-allowlist")
async def admin_update_lab_image_allowlist(body: AdminLabImageAllowlistRequest, request: Request):
    try:
        entries = await lab_images.save_allowlist(body.entries)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    session = _get_session(request)
    await _audit(
        "lab",
        "image_allowlist.update",
        user=session["user"] if session else "",
        detail=f"entries={entries}",
        correlation_id=_corr_id(request),
    )
    return {"entries": entries}


class AdminListenerSourcesRequest(BaseModel):
    """PUT body of the listener source settings: a field left out keeps its
    saved value (``netcontrol.listener_sources``)."""

    policy: str | None = None
    extra_cidrs: list[str] | None = Field(default=None, max_length=listener_sources.MAX_EXTRA_CIDRS)
    trap_rate_limit: int | None = None
    syslog_rate_limit: int | None = None
    flow_rate_limit: int | None = None
    telemetry_rate_limit: int | None = None


@router.get("/api/admin/listener-sources")
async def admin_get_listener_sources():
    """Who may send to the SNMP trap, syslog, flow and streaming telemetry listeners (inventory
    hosts only, plus ``extra_cidrs``, or ``any`` source), the per-source
    rate limits, and each listener's drop counters."""
    return listener_sources.snapshot()


@router.put("/api/admin/listener-sources")
async def admin_update_listener_sources(body: AdminListenerSourcesRequest, request: Request):
    merged = {**listener_sources.CONFIG, **body.model_dump(exclude_none=True)}
    try:
        cfg = listener_sources.sanitize_config(merged, strict=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await db.set_auth_setting("listener_sources", cfg)
    listener_sources.apply_config(cfg)
    session = _get_session(request)
    await _audit(
        "system",
        "listener_sources.updated",
        user=session["user"] if session else "",
        detail=(
            f"policy={cfg['policy']} extra_cidrs={','.join(cfg['extra_cidrs']) or '-'} "
            f"rate_limits=trap:{cfg['trap_rate_limit']} syslog:{cfg['syslog_rate_limit']} "
            f"flow:{cfg['flow_rate_limit']} telemetry:{cfg['telemetry_rate_limit']}"
        ),
        correlation_id=_corr_id(request),
    )
    return listener_sources.snapshot()


@router.get("/api/admin/system-health")
async def admin_system_health():
    """Plexus's own poller (``netcontrol.poller_health``): whether the poll
    loop is behind, the newest sweeps' figures, each background loop's
    heartbeat and task, the receivers' drop counters and the delivery
    queues' depths."""
    try:
        return await poller_health.snapshot()
    except Exception as exc:
        LOGGER.warning("system health: reading failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="System health could not be read") from exc


@router.get("/api/admin/security-check")
async def admin_security_check():
    """Return active security-relevant runtime settings for quick verification."""
    payload = _security_check_payload()
    payload["warnings"].extend(await _secret_variable_warnings())
    payload["warnings"].extend(await _mcp_token_warnings())
    payload["warnings"].extend(await _ldap_recheck_refused_warnings(state.AUTH_CONFIG))
    payload["warnings"].extend(await _unused_sign_in_warnings(state.AUTH_CONFIG))
    payload["warnings"].extend(await _idle_account_warnings())
    return payload


@router.get("/api/admin/users")
async def admin_list_users():
    users = await db.get_all_users()
    result = []
    for user in users:
        result.append(await _admin_user_payload(user))
    return result


@router.post("/api/admin/users", status_code=201)
async def admin_create_user(body: AdminUserCreateRequest, request: Request):
    username = body.username.strip()
    problem = account_rules.username_problem(username) or account_rules.password_problem(body.password, username)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    if body.role is not None and body.role not in {"admin", "user"}:
        raise HTTPException(status_code=400, detail="role must be 'admin' or 'user'")
    role = body.role or "user"
    if await username_taken(username):
        raise HTTPException(status_code=400, detail=f"Username '{username}' already exists.")

    salt = secrets.token_hex(16)
    pw_hash = await asyncio.to_thread(_hash_password_fn, body.password, salt)
    display = clean_display_name(body.display_name) or username.title()
    try:
        user_id = await db.create_user(
            username,
            pw_hash,
            salt,
            display_name=display,
            role=role,
            must_change_password=body.must_change_password,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if body.group_ids:
        try:
            await db.set_user_groups(user_id, body.group_ids)
        except ValueError as e:
            # Roll back the just-created user so a bad group id doesn't leave an
            # orphaned account (whose name then blocks the admin's retry).
            await db.delete_user(user_id)
            raise HTTPException(status_code=400, detail=str(e))
    session = _get_session(request)
    await _audit(
        "auth",
        "user.create",
        user=session["user"] if session else "",
        detail=f"created user '{username}' role={role}",
        correlation_id=_corr_id(request),
    )
    user = await db.get_user_by_id(user_id)
    return await _admin_user_payload(user)


@router.put("/api/admin/users/{user_id}")
async def admin_update_user(user_id: int, body: AdminUserUpdateRequest, request: Request):
    target = await db.get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    username = body.username.strip() if body.username is not None else None
    if username is not None and username != (target.get("username") or ""):
        problem = account_rules.username_problem(username)
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        if await username_taken(username, except_user_id=user_id):
            raise HTTPException(status_code=400, detail="Username already exists")
    if body.role is not None and body.role not in {"admin", "user"}:
        raise HTTPException(status_code=400, detail="role must be 'admin' or 'user'")
    role = body.role if body.role in {"admin", "user"} else None
    provider = _requested_account_provider(body.auth_provider)
    session = _get_session(request)
    if role == "user" and session and int(session["user_id"]) == user_id:
        raise HTTPException(status_code=400, detail="You cannot remove your own admin role")
    if body.disabled and session and int(session["user_id"]) == user_id:
        raise HTTPException(status_code=400, detail="You cannot disable your own account")
    was_disabled = bool(target.get("disabled"))
    now_disabled = was_disabled if body.disabled is None else bool(body.disabled)
    display_name = clean_display_name(body.display_name) if body.display_name is not None else None
    # A session that never expires is for a display (kiosk) account. An admin
    # session without an end date is a standing admin credential, so the
    # combination cannot be created; an account that already has both keeps
    # them until one is changed.
    was_never = bool(target.get("session_never_expires"))
    now_never = was_never if body.session_never_expires is None else bool(body.session_never_expires)
    was_admin = (target.get("role") or "") == "admin"
    now_admin = was_admin if role is None else role == "admin"
    if now_never and now_admin and not (was_never and was_admin):
        raise HTTPException(
            status_code=400,
            detail="A session that never expires cannot be combined with the admin role: use a non-admin account.",
        )

    try:
        updated = await db.update_user_admin(
            user_id,
            username=username,
            display_name=display_name,
            role=role,
            session_never_expires=body.session_never_expires,
            disabled=body.disabled,
            keep_enabled_admin=True,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if updated is False:
        raise HTTPException(status_code=400, detail="Cannot demote or disable the last enabled admin user")
    # A role change alters privileges; revoke the target's outstanding
    # sessions so a demotion/promotion takes effect immediately. A rename
    # does too: tokens and CSRF tokens carry the old username, which owner
    # checks compare and which a new account may later take. Disabling
    # does too, so re-enabling later does not bring the old cookies back.
    role_changed = role is not None and role != (target.get("role") or "")
    renamed = username is not None and username != (target.get("username") or "")
    disabled_changed = now_disabled != was_disabled
    if role_changed or renamed or (disabled_changed and now_disabled):
        await db.bump_user_session_epoch(user_id)
    # Re-enabling restarts the idle clock, as does a hand-over to another
    # sign-in provider (below): otherwise the next idle check
    # (netcontrol.idle_accounts) would disable the account again at once.
    if disabled_changed and not now_disabled:
        await db.touch_user_last_active(user_id)
    # Handing the account to another sign-in provider (or back to local):
    # the explicit, audited way to let an external sign-in use an existing
    # account, which it never does on its own (auth.upsert_external_user).
    # The SSO subject bound under the old provider is forgotten (the next
    # OIDC / SAML sign-in binds its own) and open sessions end. So does the
    # local password, in both directions: the one the account had before
    # the hand-over must not come back with a later change to local, where
    # an admin sets a new one (admin_reset_user_password).
    old_provider = target.get("auth_provider") or ""
    provider_changed = provider is not None and provider != old_provider
    if provider_changed:
        await db.set_user_auth_provider(user_id, provider or "", clear_external_id=True)
        pw_hash, salt = await unknown_password_hash()
        await db.update_user_password(user_id, pw_hash, salt)
        await db.bump_user_session_epoch(user_id)
        await db.touch_user_last_active(user_id)
        await _audit(
            "auth",
            "user.provider_change",
            user=session["user"] if session else "",
            detail=(
                f"user id={user_id} ('{target.get('username', '')}') "
                f"provider {old_provider or 'local'} -> {provider or 'local'}, local password cleared"
            ),
            correlation_id=_corr_id(request),
        )
    # Forgetting only the binding: for a person whose directory entry or
    # SSO identity was created anew, whom the bound account now refuses.
    # Open sessions end, as they belong to the identity that was bound.
    if body.forget_sign_in_binding and not provider_changed and target.get("sign_in_bound"):
        await db.set_user_external_id(user_id, "")
        await db.bump_user_session_epoch(user_id)
        await _audit(
            "auth",
            "user.binding_forgotten",
            user=session["user"] if session else "",
            detail=(
                f"user id={user_id} ('{target.get('username', '')}') provider {old_provider or 'local'}: "
                "sign-in binding forgotten, the next sign-in binds its own"
            ),
            correlation_id=_corr_id(request),
        )
    # What changed, so the entry can be read on its own.
    changes = []
    if renamed:
        changes.append(f"username '{target.get('username', '')}' -> '{username}'")
    if display_name is not None and display_name != (target.get("display_name") or ""):
        changes.append(f"display name '{target.get('display_name') or ''}' -> '{display_name}'")
    if role_changed:
        changes.append(f"role {target.get('role') or ''} -> {role}")
    if now_never != was_never:
        changes.append(f"session never expires {was_never} -> {now_never}")
    if disabled_changed:
        changes.append(f"disabled {was_disabled} -> {now_disabled}")
    changed = f" ({'; '.join(changes)})" if changes else ""
    await _audit(
        "auth",
        "user.update",
        user=session["user"] if session else "",
        detail=f"updated user id={user_id}" + (f" role={role}" if role else "") + changed,
        correlation_id=_corr_id(request),
    )
    user = await db.get_user_by_id(user_id)
    return await _admin_user_payload(user)


@router.put("/api/admin/users/{user_id}/password")
async def admin_reset_user_password(user_id: int, body: AdminUserPasswordResetRequest, request: Request):
    target = await db.get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    managed_by = target.get("auth_provider") or ""
    if managed_by:
        # A local password would never be accepted for it (app.verify_user).
        raise HTTPException(
            status_code=400,
            detail=(
                f"This account signs in through {managed_by}; it has no local password. "
                "Set its sign-in provider to local first to give it one."
            ),
        )
    problem = account_rules.password_problem(body.new_password, target.get("username") or "")
    if problem:
        raise HTTPException(status_code=400, detail=problem)

    salt = secrets.token_hex(16)
    pw_hash = await asyncio.to_thread(_hash_password_fn, body.new_password, salt)
    await db.update_user_password(user_id, pw_hash, salt, must_change_password=body.must_change_password)
    # Force the target off all existing sessions after an admin reset.
    await db.bump_user_session_epoch(user_id)
    session = _get_session(request)
    await _audit(
        "auth",
        "user.password_reset",
        user=session["user"] if session else "",
        detail=f"reset password for user id={user_id} ('{target.get('username', '')}')"
        + (", must change it at next sign-in" if body.must_change_password else ""),
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.put("/api/admin/users/{user_id}/groups")
async def admin_set_user_groups(user_id: int, body: AdminUserGroupAssignmentRequest, request: Request):
    target = await db.get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    try:
        await db.set_user_groups(user_id, body.group_ids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # Group membership drives effective feature access; revoke the target's
    # sessions so the new privilege set applies on their next request.
    await db.bump_user_session_epoch(user_id)
    session = _get_session(request)
    await _audit(
        "auth",
        "user.groups_changed",
        user=session["user"] if session else "",
        detail=f"set groups for user id={user_id}: {body.group_ids}",
        correlation_id=_corr_id(request),
    )
    user = await db.get_user_by_id(user_id)
    return await _admin_user_payload(user)


@router.delete("/api/admin/users/{user_id}")
async def admin_delete_user(user_id: int, request: Request):
    target = await db.get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    session = _get_session(request)
    if session and int(session["user_id"]) == user_id:
        raise HTTPException(status_code=400, detail="You cannot delete your own account")

    # Atomic last-admin guard (the check lives inside the DELETE), so two
    # concurrent deletes of the final admins can't both slip through.
    outcome = await db.delete_user_guarded(user_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="User not found")
    if outcome == "last_admin":
        raise HTTPException(status_code=400, detail="Cannot delete the last admin user")
    await _audit(
        "auth",
        "user.delete",
        user=session["user"] if session else "",
        detail=f"deleted user '{target['username']}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.get("/api/admin/access-groups")
async def admin_list_access_groups():
    return await db.get_all_access_groups()


def _object_scope_values(object_scope: str, grants: list[InventoryScopeGrant]) -> tuple[str, list[dict]]:
    """The validated ``(object_scope, inventory_scopes)`` of an access group
    request; grants are dropped for ``all``. Unknown inventory group ids are
    rejected by the database (400)."""
    scope = (object_scope or "").strip().lower()
    if scope not in db.OBJECT_SCOPES:
        raise HTTPException(status_code=400, detail="object_scope must be 'all' or 'groups'")
    if scope == "all":
        return scope, []
    return scope, [g.model_dump() for g in grants]


def _object_scope_summary(group: dict | None) -> str:
    """The audit text of an access group's object scope."""
    if not group:
        return "object_scope=-"
    if group.get("object_scope") != "groups":
        return "object_scope=all"
    grants = ",".join(
        f"{g['inventory_group_id']}:{'rw' if g['can_write'] else 'r'}" for g in group.get("inventory_scopes") or []
    )
    return f"object_scope=groups grants=[{grants}]"


async def _audit_access_group(request: Request, action: str, detail: str) -> None:
    await _audit("auth", action, user=_session_user(request), detail=detail, correlation_id=_corr_id(request))


@router.post("/api/admin/access-groups", status_code=201)
async def admin_create_access_group(body: AdminAccessGroupCreateRequest, request: Request):
    name = body.name.strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Group name must be at least 2 characters")
    scope, grants = _object_scope_values(body.object_scope, body.inventory_scopes)
    try:
        group_id = await db.create_access_group(
            name,
            body.description.strip(),
            _validate_feature_keys(body.feature_keys),
            object_scope=scope,
            inventory_scopes=grants,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    group = await db.get_access_group(group_id)
    await _audit_access_group(
        request, "access_group.create", f"created access group id={group_id} '{name}' {_object_scope_summary(group)}"
    )
    return group


@router.put("/api/admin/access-groups/{group_id}")
async def admin_update_access_group(group_id: int, body: AdminAccessGroupUpdateRequest, request: Request):
    existing = await db.get_access_group(group_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Access group not found")
    name = body.name.strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Group name must be at least 2 characters")
    scope_change: dict = {}
    if body.object_scope is not None:
        scope, grants = _object_scope_values(body.object_scope, body.inventory_scopes)
        scope_change = {"object_scope": scope, "inventory_scopes": grants}
    try:
        await db.update_access_group(
            group_id,
            name,
            body.description.strip(),
            _validate_feature_keys(body.feature_keys),
            **scope_change,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    group = await db.get_access_group(group_id)
    before, after = _object_scope_summary(existing), _object_scope_summary(group)
    scope_text = after if before == after else f"{before} -> {after}"
    await _audit_access_group(request, "access_group.update", f"updated access group id={group_id} {scope_text}")
    return group


@router.delete("/api/admin/access-groups/{group_id}")
async def admin_delete_access_group(group_id: int, request: Request):
    existing = await db.get_access_group(group_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Access group not found")
    await db.delete_access_group(group_id)
    await _audit_access_group(
        request,
        "access_group.delete",
        f"deleted access group id={group_id} '{existing['name']}' {_object_scope_summary(existing)}",
    )
    return {"ok": True}


@router.get("/api/admin/audit-events")
async def admin_get_audit_events(limit: int = Query(200, ge=1, le=1000)):
    """Return recent audit events for the admin dashboard."""
    return await db.get_audit_events(limit=limit)


@router.get("/api/admin/audit-events/verify")
async def admin_verify_audit_chain():
    """Walk the audit_events hash chain and report tamper status."""
    return await db.verify_audit_chain()


@router.get("/api/admin/login-rules")
async def admin_get_login_rules():
    return state.LOGIN_RULES


# Settings whose value never goes into an audit entry (only "changed").
_AUDIT_SECRET_SETTINGS = frozenset({"secret", "bind_password", "client_secret", "client_secret_enc"})
_AUDIT_VALUE_MAX = 80
_AUDIT_CHANGES_MAX = 3000


def _audit_setting_value(key: str, value) -> str:
    if key == "idp_certs":  # a PEM says nothing in an audit entry; its fingerprint does
        value = [saml.cert_fingerprint(pem) for pem in value or []]
    text = json.dumps(value, sort_keys=True, default=str) if isinstance(value, (dict, list)) else str(value)
    return text if len(text) <= _AUDIT_VALUE_MAX else text[:_AUDIT_VALUE_MAX] + "..."


def _settings_changes(old: dict, new: dict, prefix: str = "") -> list[str]:
    """One ``name: old -> new`` entry per setting that differs between two
    settings dicts, a nested block's settings as ``block.name``. A secret is
    only named as changed, and a long value is cut."""
    changes: list[str] = []
    for key in sorted(set(old) | set(new)):
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        name = f"{prefix}{key}"
        if isinstance(before, dict) or isinstance(after, dict):
            changes.extend(
                _settings_changes(
                    before if isinstance(before, dict) else {}, after if isinstance(after, dict) else {}, f"{name}."
                )
            )
        elif key in _AUDIT_SECRET_SETTINGS:
            changes.append(f"{name}: changed")
        else:
            changes.append(f"{name}: {_audit_setting_value(key, before)} -> {_audit_setting_value(key, after)}")
    return changes


async def _audit_settings_change(request: Request | None, action: str, old: dict, new: dict) -> None:
    """Audit a change to the settings that decide who may sign in and how
    (``auth`` / ``action``), listing what changed."""
    changes = "; ".join(_settings_changes(old, new)) or "no changes"
    if len(changes) > _AUDIT_CHANGES_MAX:
        changes = changes[:_AUDIT_CHANGES_MAX] + "..."
    # request_session, so a change made with the server API token names it.
    await _audit(
        "auth",
        action,
        user=(request_session(request) or {}).get("user", "") if request is not None else "",
        detail=changes,
        correlation_id=_corr_id(request) if request is not None else "",
    )


@router.put("/api/admin/login-rules")
async def admin_update_login_rules(body: AdminLoginRulesRequest, request: Request = None):  # type: ignore[assignment]
    old_rules = dict(state.LOGIN_RULES)
    state.LOGIN_RULES = state._sanitize_login_rules({**old_rules, **body.model_dump(exclude_none=True)})
    await db.set_auth_setting("login_rules", state.LOGIN_RULES)
    await _audit_settings_change(request, "login_rules.update", old_rules, state.LOGIN_RULES)
    # A stricter idle limit for external accounts starts its grace period now.
    await idle_accounts.note_limit()
    return state.LOGIN_RULES


_SECRET_MASK = SECRET_MASK

# Each directory block's stored secret and the settings that decide where
# it is sent: an update that changes one of them must send the secret again.
_AUTH_SECRET_DESTINATIONS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("radius", "RADIUS", "secret", ("server", "port")),
    ("tacacs", "TACACS+", "secret", ("server", "port")),
    (
        "ldap",
        "LDAP",
        "bind_password",
        ("server", "port", "use_ssl", "use_starttls", "tls_verify", "ca_cert_file"),
    ),
)


def _refuse_moved_auth_secrets(old: dict, new: dict, reused: list[str]) -> None:
    """400 when a block in ``reused`` (its stored secret kept by the mask)
    now sends that secret to another server or over other TLS settings
    (``secret_fields.refuse_secret_reuse``)."""
    for block, label, field, where in _AUTH_SECRET_DESTINATIONS:
        if block not in reused:
            continue
        try:
            refuse_secret_reuse(
                old.get(block) or {}, new.get(block) or {}, where, stored=[field.replace("_", " ")], resent=[]
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"{label}: {exc}") from exc


def _keep_saved_when_omitted(submitted: dict, block: str) -> dict:
    """``submitted`` with each setting the client left out (``None``) taken
    from the saved ``block`` of the auth config, else from its default."""
    saved = state.AUTH_CONFIG.get(block) or {}
    defaults = state.AUTH_CONFIG_DEFAULTS[block]
    return {key: saved.get(key, defaults.get(key)) if value is None else value for key, value in submitted.items()}


def _refuse_cleartext_ldap(new: dict) -> None:
    """400 when LDAP is enabled without SSL or STARTTLS and the admin did
    not accept a clear-text connection."""
    ldap = new.get("ldap") or {}
    if ldap.get("enabled") and not state.ldap_uses_tls(ldap) and not ldap.get("allow_cleartext"):
        raise HTTPException(
            status_code=400,
            detail=(
                "LDAP without TLS sends the bind password and every user's password in clear text: turn on "
                "'Use SSL' or 'Use STARTTLS', or tick 'Allow clear text' to accept that"
            ),
        )


async def _refuse_guarded_host(label: str, host: str) -> None:
    """400 when ``host`` fails the outbound address guard (``net_guard``)."""
    try:
        await guard_host(host)
    except OutboundRequestError as exc:
        raise HTTPException(status_code=400, detail=f"{label} refused by the outbound address guard: {exc}") from None


async def _refuse_guarded_auth_servers(old: dict, new: dict) -> None:
    """Run the outbound address guard on each enabled RADIUS, TACACS+ and
    LDAP server that this save turns on or points somewhere new. An
    unchanged server is not checked again here (the login checks it before
    each connection), so a resolver hiccup does not block unrelated saves."""
    for block, label, _field, _where in _AUTH_SECRET_DESTINATIONS:
        cfg = new.get(block) or {}
        server = str(cfg.get("server") or "").strip()
        if not cfg.get("enabled") or not server:
            continue
        before = old.get(block) or {}
        if before.get("enabled") and str(before.get("server") or "").strip() == server:
            continue
        await _refuse_guarded_host(f"{label} server", server)


def _redact_auth_config(cfg: dict) -> dict:
    """Return a copy of auth config with secrets masked for API responses."""
    import copy

    redacted = copy.deepcopy(cfg)
    if redacted.get("radius", {}).get("secret"):
        redacted["radius"]["secret"] = _SECRET_MASK
    if redacted.get("tacacs", {}).get("secret"):
        redacted["tacacs"]["secret"] = _SECRET_MASK
    if redacted.get("ldap", {}).get("bind_password"):
        redacted["ldap"]["bind_password"] = _SECRET_MASK
    oidc_cfg = redacted.get("oidc")
    if isinstance(oidc_cfg, dict):
        # The ciphertext never leaves the server; the API shows the mask.
        stored = oidc_cfg.pop("client_secret_enc", "")
        oidc_cfg["client_secret"] = _SECRET_MASK if stored else ""
    return redacted


def _check_sso_common(submitted: dict, protocol: str) -> None:
    """The limits every single sign-on block shares (group mappings, label)."""
    if len(submitted.get("group_mappings") or []) > state.OIDC_MAX_GROUP_MAPPINGS:
        raise HTTPException(
            status_code=400, detail=f"At most {state.OIDC_MAX_GROUP_MAPPINGS} {protocol} group mappings are allowed"
        )
    if len(str(submitted.get("button_label") or "").strip()) > state.OIDC_BUTTON_LABEL_MAX:
        raise HTTPException(
            status_code=400, detail=f"The SSO button label is limited to {state.OIDC_BUTTON_LABEL_MAX} characters"
        )


def _oidc_config_to_store(submitted: dict, request: Request | None = None) -> dict:
    """Validate a submitted OIDC block and turn its client secret into the
    stored ciphertext (mask = keep the saved one, empty = public client).

    A blank redirect URI is filled from the address the admin reached Plexus
    on (``request``, an authenticated admin request) and stored: sign-in uses
    only the stored value, never the Host header of the sign-in request."""
    current = state.AUTH_CONFIG.get("oidc") or {}
    issuer = str(submitted.get("issuer") or "").strip()
    if submitted.get("enabled"):
        if not issuer or not oidc.is_allowed_url(issuer):
            raise HTTPException(status_code=400, detail="OIDC issuer must be an https URL")
        if not str(submitted.get("client_id") or "").strip():
            raise HTTPException(status_code=400, detail="OIDC client id is required")
    default_redirect = oidc_default_redirect_uri(request) if request is not None else ""
    redirect_uri = str(submitted.get("redirect_uri") or "").strip()
    # The value a blank field stores (this admin's own address, which may be
    # plain http) passes when it comes back on the next save.
    if redirect_uri and redirect_uri != default_redirect and not oidc.is_allowed_url(redirect_uri):
        raise HTTPException(status_code=400, detail="OIDC redirect URI must be an https URL")
    _check_sso_common(submitted, "OIDC")
    out = dict(submitted)
    secret = str(out.pop("client_secret", "") or "")
    if secret == _SECRET_MASK:
        if current.get("client_secret_enc"):
            # The secret goes to the token endpoint the issuer names.
            try:
                refuse_secret_reuse(
                    {"issuer": url_origin(current.get("issuer")), "ca_cert_file": current.get("ca_cert_file") or ""},
                    {"issuer": url_origin(issuer), "ca_cert_file": str(submitted.get("ca_cert_file") or "").strip()},
                    ("issuer", "ca_cert_file"),
                    stored=["client secret"],
                    resent=[],
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"OIDC: {exc}") from exc
        out["client_secret_enc"] = current.get("client_secret_enc", "")
    elif secret:
        from routes.crypto import encrypt

        out["client_secret_enc"] = encrypt(secret)
    else:
        out["client_secret_enc"] = ""
    if request is not None:
        out["redirect_uri"] = redirect_uri or default_redirect
    return out


def _saml_config_to_store(submitted: dict, request: Request | None = None) -> dict:
    """Validate a submitted SAML block; certificates are stored as PEM.

    A blank SP entity ID or ACS URL is filled from the address the admin
    reached Plexus on (``request``, an authenticated admin request) and
    stored: sign-in uses only stored values, never the Host header of the
    sign-in request itself."""
    out = dict(submitted)
    raw_certs = [str(c) for c in submitted.get("idp_certs") or [] if str(c).strip()]
    if len(raw_certs) > state.SAML_MAX_CERTS:
        raise HTTPException(status_code=400, detail=f"At most {state.SAML_MAX_CERTS} IdP certificates are allowed")
    try:
        out["idp_certs"] = list(dict.fromkeys(saml.normalize_cert(c) for c in raw_certs))
    except saml.SamlError as exc:
        raise HTTPException(status_code=400, detail=exc.step) from exc
    default_entity_id, default_acs = saml_default_sp_urls(request) if request is not None else ("", "")
    for key, label in (
        ("idp_sso_url", "SAML IdP SSO URL"),
        ("idp_metadata_url", "SAML IdP metadata URL"),
        ("acs_url", "SAML ACS URL"),
    ):
        value = str(submitted.get(key) or "").strip()
        # The ACS URL a blank field stores (this admin's own address, which
        # may be plain http) passes when it comes back on the next save.
        if key == "acs_url" and value and value == default_acs:
            continue
        if value and not saml.is_allowed_url(value):
            raise HTTPException(status_code=400, detail=f"{label} must be an https URL")
    if submitted.get("enabled"):
        if not str(submitted.get("idp_entity_id") or "").strip():
            raise HTTPException(status_code=400, detail="SAML IdP entity ID is required")
        if not str(submitted.get("idp_sso_url") or "").strip():
            raise HTTPException(status_code=400, detail="SAML IdP SSO URL is required")
        if not out["idp_certs"]:
            raise HTTPException(status_code=400, detail="At least one SAML IdP signing certificate is required")
    _check_sso_common(submitted, "SAML")
    if request is not None:
        out["sp_entity_id"] = str(submitted.get("sp_entity_id") or "").strip() or default_entity_id
        out["acs_url"] = str(submitted.get("acs_url") or "").strip() or default_acs
    return out


def _saml_cert_summary(pems: list[str]) -> list[dict]:
    return [{"fingerprint": saml.cert_fingerprint(p), "not_after": saml.cert_not_after(p)} for p in pems]


@router.get("/api/admin/auth-config")
async def admin_get_auth_config():
    return _redact_auth_config(state.AUTH_CONFIG)


@router.put("/api/admin/auth-config")
async def admin_update_auth_config(body: AuthConfigRequest, request: Request = None):  # type: ignore[assignment]
    data = body.model_dump()
    for block in ("radius", "ldap"):
        data[block] = _keep_saved_when_omitted(data[block], block)
    # Preserve existing secrets when client sends back the redaction mask
    reused: list[str] = []
    for block, _label, field, _where in _AUTH_SECRET_DESTINATIONS:
        if (data.get(block) or {}).get(field) == _SECRET_MASK:
            stored = (state.AUTH_CONFIG.get(block) or {}).get(field, "")
            data[block][field] = stored
            if stored:
                reused.append(block)
    if data.get("change_log_retention_days") is None:
        data["change_log_retention_days"] = state._effective_change_log_retention_days()
    submitted_oidc = data.pop("oidc", None)
    if submitted_oidc is None:
        data["oidc"] = dict(state.AUTH_CONFIG.get("oidc") or {})
    else:
        data["oidc"] = _oidc_config_to_store(_keep_saved_when_omitted(submitted_oidc, "oidc"), request)
    submitted_saml = data.pop("saml", None)
    if submitted_saml is None:
        data["saml"] = dict(state.AUTH_CONFIG.get("saml") or {})
    else:
        data["saml"] = _saml_config_to_store(_keep_saved_when_omitted(submitted_saml, "saml"), request)
    new_config = state._sanitize_auth_config(data)
    _refuse_moved_auth_secrets(state.AUTH_CONFIG, new_config, reused)
    _refuse_cleartext_ldap(new_config)
    await _refuse_guarded_auth_servers(state.AUTH_CONFIG, new_config)
    old_config = state.AUTH_CONFIG
    state.AUTH_CONFIG = new_config
    await db.set_auth_setting("auth_config", state.AUTH_CONFIG)
    await _audit_settings_change(request, "auth_config.update", old_config, new_config)
    await _end_sessions_of_unused_sign_ins(request, old_config, new_config)
    return _redact_auth_config(state.AUTH_CONFIG)


async def _end_sessions_of_unused_sign_ins(request: Request | None, old: dict, new: dict) -> None:
    """End the sessions of the accounts of every external sign-in that
    ``new`` stops using (another password provider chosen, or the provider
    switched off). Those accounts can no longer sign in and nothing checks
    them against their provider any more, so a session that is open would
    outlive both (a kiosk session for good); their AI access tokens are
    refused by ``mcp_auth.resolve_token`` for as long as it lasts.

    The admin who saves keeps their own session: ending it could leave
    nobody able to undo the change."""
    session = (request_session(request) or {}) if request is not None else {}
    for provider in ACCOUNT_PROVIDERS:
        if not sign_in_in_use(provider, old) or sign_in_in_use(provider, new):
            continue
        ended = await db.end_sessions_of_provider(provider, except_user_id=int(session.get("user_id") or 0))
        if ended:
            await _audit(
                "auth",
                "sign_in.sessions_ended",
                user=session.get("user", ""),
                detail=f"sign-in {provider} is no longer in use: the sessions of its {ended} account(s) ended",
                correlation_id=_corr_id(request) if request is not None else "",
            )


@router.post("/api/admin/auth-config/oidc/test")
async def admin_test_oidc(request: Request, body: OidcTestRequest | None = None):
    """Fetch the provider's discovery document and JWKS (fresh, not from
    cache) for the given or saved issuer, and show the redirect URI to
    register.

    ``configured`` is false while no redirect URI is stored; the value shown
    then is the one saving the settings would store (the address this admin
    reached Plexus on)."""
    cfg = state.AUTH_CONFIG.get("oidc") or {}
    stored_redirect = _oidc_redirect_uri(cfg)
    issuer = (body.issuer if body and body.issuer is not None else str(cfg.get("issuer") or "")).strip()
    ca = (body.ca_cert_file if body and body.ca_cert_file is not None else str(cfg.get("ca_cert_file") or "")).strip()
    result: dict = {
        "ok": False,
        "issuer": issuer,
        "authorization_endpoint": "",
        "token_endpoint": "",
        "userinfo_endpoint": "",
        "algorithms": [],
        "key_count": 0,
        "redirect_uri": stored_redirect or oidc_default_redirect_uri(request),
        "configured": bool(stored_redirect),
        "error": "",
    }
    try:
        meta, key_count = await oidc.CLIENT.probe(issuer, ca)
    except oidc.OidcError as exc:
        result["error"] = exc.step
        return result
    result.update(
        ok=key_count > 0,
        authorization_endpoint=meta.authorization_endpoint,
        token_endpoint=meta.token_endpoint,
        userinfo_endpoint=meta.userinfo_endpoint,
        algorithms=list(meta.algorithms),
        key_count=key_count,
        error="" if key_count else "the JWKS holds no usable signing key",
    )
    return result


@router.get("/api/admin/auth-config/saml/sp")
async def admin_saml_sp_info(request: Request):
    """The SP entity ID, ACS URL and metadata URL to register at the IdP,
    and the saved IdP certificates' fingerprints and expiry dates.

    ``configured`` is false while either SP value is not stored yet; the
    values shown then are the ones saving the settings would store (the
    address this admin reached Plexus on)."""
    cfg = state.AUTH_CONFIG.get("saml") or {}
    try:
        certs = _saml_cert_summary(list(cfg.get("idp_certs") or []))
    except saml.SamlError:
        certs = []
    default_entity_id, default_acs = saml_default_sp_urls(request)
    stored_entity_id, stored_acs = saml_sp_entity_id(cfg), saml_acs_url(cfg)
    sp_entity_id = stored_entity_id or default_entity_id
    acs = stored_acs or default_acs
    metadata_url = acs[: -len(saml.ACS_PATH)] + saml.METADATA_PATH if acs.endswith(saml.ACS_PATH) else ""
    return {
        "sp_entity_id": sp_entity_id,
        "acs_url": acs,
        "metadata_url": metadata_url,
        "certs": certs,
        "configured": bool(stored_entity_id and stored_acs),
    }


# Tests replace this with an httpx.MockTransport (None = the network).
SAML_METADATA_TRANSPORT = None


@router.post("/api/admin/auth-config/saml/metadata")
async def admin_saml_import_metadata(body: SamlMetadataRequest):
    """Read IdP metadata (pasted XML, else fetched from ``url``) and answer
    the entity ID, SSO URL and signing certificates it holds. Nothing is
    saved: the settings form fills itself from the answer."""
    cfg = state.AUTH_CONFIG.get("saml") or {}
    url = body.url.strip()
    ca = (body.ca_cert_file if body.ca_cert_file is not None else str(cfg.get("ca_cert_file") or "")).strip()
    result: dict = {"ok": False, "idp_entity_id": "", "idp_sso_url": "", "idp_certs": [], "certs": [], "error": ""}
    try:
        if body.xml.strip():
            xml = body.xml
        elif url:
            xml = await saml.fetch_metadata(url, ca, transport=SAML_METADATA_TRANSPORT)
        else:
            raise saml.SamlError("provider", "paste the IdP metadata XML or give its URL")
        meta = saml.parse_idp_metadata(xml, body.entity_id.strip())
    except saml.SamlError as exc:
        result["error"] = exc.step
        return result
    result.update(
        ok=True,
        idp_entity_id=meta.entity_id,
        idp_sso_url=meta.sso_url,
        idp_certs=list(meta.certs),
        certs=_saml_cert_summary(list(meta.certs)),
    )
    return result


def _syslog_config_payload() -> dict:
    payload = dict(state.SYSLOG_CONFIG)
    payload["active"] = syslog_logging_enabled()
    return payload


@router.get("/api/admin/syslog-config")
async def admin_get_syslog_config():
    return _syslog_config_payload()


@router.put("/api/admin/syslog-config")
async def admin_update_syslog_config(body: SyslogConfigRequest, request: Request):
    data = body.model_dump()
    if data.get("enabled") and not str(data.get("host", "")).strip():
        raise HTTPException(status_code=400, detail="Syslog host is required when enabled")

    sanitized = state._sanitize_syslog_config(data)
    if sanitized.get("enabled"):
        await _refuse_guarded_host("Syslog host", str(sanitized.get("host") or ""))
    if sanitized.get("enabled") and not configure_syslog_logging(sanitized):
        LOGGER.warning("syslog: failed to configure outbound logging handler")
        raise HTTPException(status_code=400, detail="Unable to configure syslog logging")

    if not sanitized.get("enabled"):
        configure_syslog_logging(sanitized)

    state.SYSLOG_CONFIG = sanitized
    await db.set_auth_setting("syslog_config", state.SYSLOG_CONFIG)
    session = _get_session(request)
    await _audit(
        "system",
        "syslog.config.updated",
        user=session["user"] if session else "",
        detail=(
            f"enabled={state.SYSLOG_CONFIG['enabled']} "
            f"target={state.SYSLOG_CONFIG['host']}:{state.SYSLOG_CONFIG['port']} "
            f"protocol={state.SYSLOG_CONFIG['protocol']}"
        ),
        correlation_id=_corr_id(request),
    )
    return _syslog_config_payload()


@router.post("/api/admin/syslog-config/test")
async def admin_test_syslog_config(request: Request):
    if not state.SYSLOG_CONFIG.get("enabled") or not syslog_logging_enabled():
        raise HTTPException(status_code=400, detail="Syslog logging is not enabled")

    session = _get_session(request)
    LOGGER.info(
        "syslog: test message requested by user=%s target=%s:%s protocol=%s",
        session["user"] if session else "",
        state.SYSLOG_CONFIG.get("host", ""),
        state.SYSLOG_CONFIG.get("port", ""),
        state.SYSLOG_CONFIG.get("protocol", ""),
    )
    await _audit(
        "system",
        "syslog.test",
        user=session["user"] if session else "",
        detail="sent syslog test message",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── SIEM audit-event forwarding ────────────────────────────────────────────

from netcontrol.routes import siem_forwarder  # noqa: E402

# Serializes read-modify-write of the shared `state.SIEM_SINKS` global across
# concurrent admin requests (same rationale as _channel_mutation_lock below).
_sink_mutation_lock = asyncio.Lock()


async def _persist_and_apply_sinks() -> list[dict]:
    """Persist `state.SIEM_SINKS` to auth_settings and reconcile the
    dispatcher. Returns the list of redacted dicts the API surfaces."""
    payload = {"sinks": [siem_forwarder.sink_config_to_dict(sc, redact_secrets=False) for sc in state.SIEM_SINKS]}
    await db.set_auth_setting("siem_sinks", payload)
    await siem_forwarder.apply_sinks(state.SIEM_SINKS)
    return [siem_forwarder.sink_config_to_dict(sc) for sc in state.SIEM_SINKS]


def _sink_index(sink_id: str) -> int:
    for i, sc in enumerate(state.SIEM_SINKS):
        if sc.id == sink_id:
            return i
    return -1


_SINK_SECRETS = SIEM_SINK_SECRET_FIELDS


def _merge_secrets(new: dict, existing) -> dict:
    """If the client posts the redaction sentinel for a secret field, keep
    the previously stored value instead of overwriting."""
    if existing is None:
        return new
    for field in _SINK_SECRETS:
        if new.get(field) == SECRET_MASK:
            new[field] = getattr(existing, field)
    return new


def _sink_destination(sc) -> dict:
    """Where a sink's secrets go: protocol, address and TLS trust."""
    return {
        "protocol": sc.protocol,
        "host": sc.host.lower(),
        "port": sc.port,
        "url": url_origin(sc.url),
        "tls_verify": sc.tls_verify,
        "tls_ca_pem": sc.tls_ca_pem.strip(),
    }


def _refuse_moved_sink_secrets(existing, sc, reused: list[str]) -> None:
    """400 when the update ``sc`` sends the stored secrets in ``reused`` to
    another destination (``secret_fields.refuse_secret_reuse``)."""
    old, new = _sink_destination(existing), _sink_destination(sc)
    new["tls_verify"] = compared_tls_verify(old["tls_verify"], new["tls_verify"])
    try:
        refuse_secret_reuse(old, new, tuple(old), stored=reused, resent=[])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/admin/siem-sinks")
async def admin_list_siem_sinks():
    """Return the configured sinks (secrets redacted) plus live runtime stats."""
    return {
        "sinks": [siem_forwarder.sink_config_to_dict(sc) for sc in state.SIEM_SINKS],
        "stats": siem_forwarder.get_stats(),
    }


@router.post("/api/admin/siem-sinks")
async def admin_create_siem_sink(body: SiemSinkRequest, request: Request):
    data = body.model_dump()
    if not data.get("id"):
        data["id"] = secrets.token_hex(8)
    sc = siem_forwarder.sanitize_sink(data)
    if sc is None:
        raise HTTPException(status_code=400, detail="Invalid sink configuration")
    async with _sink_mutation_lock:
        if _sink_index(sc.id) >= 0:
            raise HTTPException(status_code=409, detail="Sink id already exists")
        state.SIEM_SINKS.append(sc)
        redacted = await _persist_and_apply_sinks()
    session = _get_session(request)
    await _audit(
        "system",
        "siem.sink.create",
        user=session["user"] if session else "",
        detail=f"sink={sc.id} protocol={sc.protocol} format={sc.format}",
        correlation_id=_corr_id(request),
    )
    return next((s for s in redacted if s["id"] == sc.id), None)


@router.put("/api/admin/siem-sinks/{sink_id}")
async def admin_update_siem_sink(sink_id: str, body: SiemSinkRequest, request: Request):
    async with _sink_mutation_lock:
        idx = _sink_index(sink_id)
        if idx < 0:
            raise HTTPException(status_code=404, detail="Sink not found")
        data = body.model_dump()
        data["id"] = sink_id
        existing = state.SIEM_SINKS[idx]
        reused = [f for f in _SINK_SECRETS if data.get(f) == SECRET_MASK and getattr(existing, f)]
        data = _merge_secrets(data, existing)
        sc = siem_forwarder.sanitize_sink(data)
        if sc is None:
            raise HTTPException(status_code=400, detail="Invalid sink configuration")
        _refuse_moved_sink_secrets(existing, sc, reused)
        state.SIEM_SINKS[idx] = sc
        redacted = await _persist_and_apply_sinks()
    session = _get_session(request)
    await _audit(
        "system",
        "siem.sink.update",
        user=session["user"] if session else "",
        detail=f"sink={sc.id} protocol={sc.protocol} enabled={sc.enabled}",
        correlation_id=_corr_id(request),
    )
    return next((s for s in redacted if s["id"] == sc.id), None)


@router.delete("/api/admin/siem-sinks/{sink_id}")
async def admin_delete_siem_sink(sink_id: str, request: Request):
    async with _sink_mutation_lock:
        idx = _sink_index(sink_id)
        if idx < 0:
            raise HTTPException(status_code=404, detail="Sink not found")
        state.SIEM_SINKS.pop(idx)
        await _persist_and_apply_sinks()
    session = _get_session(request)
    await _audit(
        "system",
        "siem.sink.delete",
        user=session["user"] if session else "",
        detail=f"sink={sink_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.post("/api/admin/siem-sinks/{sink_id}/test")
async def admin_test_siem_sink(sink_id: str, request: Request):
    """Synthesize a probe event and deliver it through the configured sink.
    Useful for verifying credentials/connectivity from the Settings UI."""
    idx = _sink_index(sink_id)
    if idx < 0:
        raise HTTPException(status_code=404, detail="Sink not found")
    result = await siem_forwarder.send_test_event(sink_id)
    session = _get_session(request)
    await _audit(
        "system",
        "siem.sink.test",
        user=session["user"] if session else "",
        detail=f"sink={sink_id} ok={result['ok']} error={result['error']}",
        correlation_id=_corr_id(request),
    )
    return result


# ── Alert notification channels ────────────────────────────────────────────

from netcontrol.routes import notification_channels  # noqa: E402

# Serializes read-modify-write of the shared `state.NOTIFICATION_CHANNELS` /
# NOTIFICATION_DEFAULT_CHANNEL_IDS globals across concurrent admin requests.
# Without it, two interleaved create/update/delete calls each rebuild the DB
# payload from the shared list at different points, so the last set_auth_setting
# to land can clobber a concurrent change (lost update) or the id-uniqueness
# check can race the append.
_channel_mutation_lock = asyncio.Lock()


async def _persist_and_apply_channels() -> list[dict]:
    """Persist `state.NOTIFICATION_CHANNELS` + defaults to auth_settings and
    reconcile the dispatcher. Returns the list of redacted dicts for the API."""
    payload = {
        "channels": [
            notification_channels.channel_config_to_dict(c, redact_secrets=False) for c in state.NOTIFICATION_CHANNELS
        ],
        "default_channel_ids": list(state.NOTIFICATION_DEFAULT_CHANNEL_IDS),
        "routes": [notification_channels.route_to_dict(r) for r in state.NOTIFICATION_ROUTES],
        "down_summary_limit": state.NOTIFICATION_DOWN_SUMMARY_LIMIT,
    }
    await db.set_auth_setting("notification_channels", payload)
    await notification_channels.apply_channels(
        state.NOTIFICATION_CHANNELS,
        state.NOTIFICATION_DEFAULT_CHANNEL_IDS,
        state.NOTIFICATION_ROUTES,
        state.NOTIFICATION_DOWN_SUMMARY_LIMIT,
    )
    return [notification_channels.channel_config_to_dict(c) for c in state.NOTIFICATION_CHANNELS]


def _channel_index(channel_id: str) -> int:
    for i, c in enumerate(state.NOTIFICATION_CHANNELS):
        if c.id == channel_id:
            return i
    return -1


async def _refuse_guarded_smtp_host(
    cfg: notification_channels.ChannelConfig, existing: notification_channels.ChannelConfig | None = None
) -> None:
    """400 when an email channel's SMTP server, new or changed, fails the
    outbound address guard (``notification_channels.check_smtp_host``)."""
    if existing is not None and (existing.type, existing.smtp_host) == (cfg.type, cfg.smtp_host):
        return
    try:
        await notification_channels.check_smtp_host(cfg)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _refuse_bad_templates(cfg: notification_channels.ChannelConfig) -> None:
    """400 naming an unknown variable in the channel's notice templates."""
    for text in (cfg.title_template, cfg.body_template):
        problem = notification_channels.template_problem(text)
        if problem:
            raise HTTPException(status_code=400, detail=problem)


@router.get("/api/admin/notification-channels")
async def admin_list_notification_channels():
    """Return configured channels (secrets redacted), default channel ids, and
    live runtime stats."""
    return {
        "channels": [notification_channels.channel_config_to_dict(c) for c in state.NOTIFICATION_CHANNELS],
        "default_channel_ids": list(state.NOTIFICATION_DEFAULT_CHANNEL_IDS),
        "routes": [notification_channels.route_to_dict(r) for r in state.NOTIFICATION_ROUTES],
        "down_summary_limit": state.NOTIFICATION_DOWN_SUMMARY_LIMIT,
        "template_variables": list(notification_channels.TEMPLATE_VARIABLES),
        "stats": notification_channels.get_stats(),
    }


@router.post("/api/admin/notification-channels")
async def admin_create_notification_channel(body: NotificationChannelRequest, request: Request):
    data = body.model_dump()
    if not data.get("id"):
        data["id"] = secrets.token_hex(8)
    cfg = notification_channels.sanitize_channel(data)
    if cfg is None:
        raise HTTPException(status_code=400, detail="Invalid channel configuration")
    _refuse_bad_templates(cfg)
    await _refuse_guarded_smtp_host(cfg)
    async with _channel_mutation_lock:
        if _channel_index(cfg.id) >= 0:
            raise HTTPException(status_code=409, detail="Channel id already exists")
        state.NOTIFICATION_CHANNELS.append(cfg)
        redacted = await _persist_and_apply_channels()
    session = _get_session(request)
    await _audit(
        "system",
        "notification.channel.create",
        user=session["user"] if session else "",
        detail=f"channel={cfg.id} type={cfg.type}",
        correlation_id=_corr_id(request),
    )
    return next((c for c in redacted if c["id"] == cfg.id), None)


@router.put("/api/admin/notification-channels/{channel_id}")
async def admin_update_notification_channel(
    channel_id: str,
    body: NotificationChannelRequest,
    request: Request,
):
    async with _channel_mutation_lock:
        idx = _channel_index(channel_id)
        if idx < 0:
            raise HTTPException(status_code=404, detail="Channel not found")
        data = body.model_dump()
        data["id"] = channel_id
        existing = state.NOTIFICATION_CHANNELS[idx]
        reused = notification_channels.reused_secrets(data, existing)
        data = notification_channels.merge_secrets(data, existing)
        cfg = notification_channels.sanitize_channel(data)
        if cfg is None:
            raise HTTPException(status_code=400, detail="Invalid channel configuration")
        try:
            notification_channels.refuse_moved_secrets(existing, cfg, reused)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _refuse_bad_templates(cfg)
        await _refuse_guarded_smtp_host(cfg, existing)
        state.NOTIFICATION_CHANNELS[idx] = cfg
        redacted = await _persist_and_apply_channels()
    session = _get_session(request)
    await _audit(
        "system",
        "notification.channel.update",
        user=session["user"] if session else "",
        detail=f"channel={cfg.id} type={cfg.type} enabled={cfg.enabled}",
        correlation_id=_corr_id(request),
    )
    return next((c for c in redacted if c["id"] == cfg.id), None)


@router.delete("/api/admin/notification-channels/{channel_id}")
async def admin_delete_notification_channel(channel_id: str, request: Request):
    async with _channel_mutation_lock:
        idx = _channel_index(channel_id)
        if idx < 0:
            raise HTTPException(status_code=404, detail="Channel not found")
        state.NOTIFICATION_CHANNELS.pop(idx)
        # Drop the deleted channel from the default set too.
        state.NOTIFICATION_DEFAULT_CHANNEL_IDS = [c for c in state.NOTIFICATION_DEFAULT_CHANNEL_IDS if c != channel_id]
        # And from the routing rules (a rule left with no channel goes).
        state.NOTIFICATION_ROUTES = notification_channels.sanitize_routes(
            [notification_channels.route_to_dict(r) for r in state.NOTIFICATION_ROUTES],
            {c.id for c in state.NOTIFICATION_CHANNELS},
        )
        await _persist_and_apply_channels()
    session = _get_session(request)
    await _audit(
        "system",
        "notification.channel.delete",
        user=session["user"] if session else "",
        detail=f"channel={channel_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.put("/api/admin/notification-channels-defaults")
async def admin_set_notification_defaults(body: NotificationDefaultsRequest, request: Request):
    """Set the default channel set used for alerts not tied to a user rule."""
    async with _channel_mutation_lock:
        valid_ids = {c.id for c in state.NOTIFICATION_CHANNELS}
        state.NOTIFICATION_DEFAULT_CHANNEL_IDS = [cid for cid in body.default_channel_ids if cid in valid_ids]
        await _persist_and_apply_channels()
    session = _get_session(request)
    await _audit(
        "system",
        "notification.defaults.update",
        user=session["user"] if session else "",
        detail=f"defaults={state.NOTIFICATION_DEFAULT_CHANNEL_IDS}",
        correlation_id=_corr_id(request),
    )
    return {"default_channel_ids": list(state.NOTIFICATION_DEFAULT_CHANNEL_IDS)}


class DownSummaryRequest(BaseModel):
    limit: int = Field(ge=0, le=notification_channels.MAX_DOWN_SUMMARY_LIMIT)


@router.put("/api/admin/notification-down-summary")
async def admin_set_down_summary_limit(body: DownSummaryRequest, request: Request):
    """Set from how many new down alerts of one source in one collection the
    channels get one summary (0: always one notice each)."""
    async with _channel_mutation_lock:
        state.NOTIFICATION_DOWN_SUMMARY_LIMIT = body.limit
        await _persist_and_apply_channels()
    session = _get_session(request)
    await _audit(
        "system",
        "notification.down_summary.update",
        user=session["user"] if session else "",
        detail=f"limit={body.limit}",
        correlation_id=_corr_id(request),
    )
    return {"down_summary_limit": body.limit}


@router.put("/api/admin/notification-routes")
async def admin_set_notification_routes(body: NotificationRoutesRequest, request: Request):
    """Replace the ordered routing rules: an alert matching a rule's groups,
    sites, severities and sources (each when set) also goes to its channels."""
    async with _channel_mutation_lock:
        valid_ids = {c.id for c in state.NOTIFICATION_CHANNELS}
        raw = []
        for item in body.routes:
            data = item.model_dump()
            data["id"] = data["id"] or secrets.token_hex(8)
            problem = notification_channels.route_problem(data, valid_ids)
            if problem:
                raise HTTPException(status_code=400, detail=f"Routing rule {data['name'] or data['id']}: {problem}")
            raw.append(data)
        if len({r["id"] for r in raw}) != len(raw):
            raise HTTPException(status_code=400, detail="Two routing rules have the same id")
        state.NOTIFICATION_ROUTES = notification_channels.sanitize_routes(raw, valid_ids)
        await _persist_and_apply_channels()
    session = _get_session(request)
    await _audit(
        "system",
        "notification.routes.update",
        user=session["user"] if session else "",
        detail=f"routes={len(state.NOTIFICATION_ROUTES)}",
        correlation_id=_corr_id(request),
    )
    return {"routes": [notification_channels.route_to_dict(r) for r in state.NOTIFICATION_ROUTES]}


@router.post("/api/admin/notification-channels/{channel_id}/test")
async def admin_test_notification_channel(channel_id: str, request: Request):
    """Deliver a synthetic probe alert through the channel so the operator can
    verify credentials/connectivity from the Settings UI."""
    if _channel_index(channel_id) < 0:
        raise HTTPException(status_code=404, detail="Channel not found")
    result = await notification_channels.send_test_event(channel_id)
    session = _get_session(request)
    await _audit(
        "system",
        "notification.channel.test",
        user=session["user"] if session else "",
        detail=f"channel={channel_id} ok={result['ok']} error={result['error']}",
        correlation_id=_corr_id(request),
    )
    return result


# ── Public base URL (links in alert messages) ──────────────────────────────


@router.get("/api/admin/public-url")
async def admin_get_public_url():
    """The address people open Plexus at, which alert emails and chat
    messages build their links on (``netcontrol/public_url.py``); empty
    when unset."""
    return {"base_url": await public_url.load_base_url()}


@router.put("/api/admin/public-url")
async def admin_set_public_url(body: PublicUrlRequest, request: Request):
    """Set the public base URL, or clear it with an empty value. 400 with
    the reason when it is not a usable site address."""
    try:
        saved = await public_url.save_base_url(body.base_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    session = _get_session(request)
    await _audit(
        "system",
        "public_url.update",
        user=session["user"] if session else "",
        detail=f"base_url={saved or '(unset)'}",
        correlation_id=_corr_id(request),
    )
    return {"base_url": saved}


@router.post("/api/admin/retention/cleanup-now")
async def admin_run_retention_cleanup_now():
    """Run retention cleanup immediately for jobs.

    Looks up cleanup functions and retention helpers through the app module
    so that tests can monkeypatch them on ``app_module``.
    """
    _app = _app_module()
    _cleanup_jobs = getattr(_app, "_cleanup_expired_jobs", _cleanup_expired_jobs_fn)
    _eff_job_ret = getattr(_app, "_effective_job_retention_days", state._effective_job_retention_days)

    jobs_deleted = await _cleanup_jobs()
    return {
        "ok": True,
        "jobs_deleted": jobs_deleted,
        "effective_retention_days": {
            "jobs": _eff_job_ret(),
        },
    }

"""``orin user``, ``orin invite``, and ``orin token`` — terminal management of server profiles, invites, and API keys."""
from __future__ import annotations

import argparse
from decimal import Decimal
import getpass
import json
import os
import sys
from uuid import uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Engine

from agentos.accounts.clock import utcnow
from agentos.accounts.devices import DeviceSessionStore
from agentos.accounts.errors import AccountError, UserNotFound
from agentos.accounts.invites import InviteCreated, InviteRecord, InviteStore
from agentos.accounts.passwords import generate_temporary_password
from agentos.accounts.pats import PatCreated, PatManagementService, PatRecord
from agentos.accounts.session_security import revoke_user_sessions
from agentos.accounts.store import (
    DEFAULT_PREFERRED_LANGUAGE,
    DEFAULT_UI_LOCALE,
    FIRST_USER_ID,
    UserRecord,
    UserStore,
)
from agentos.api.security import AdminRequiredError
from agentos.installation import OrinPaths
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import security_invite_acceptances
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.shared_pool.budget import SharedPoolBudgetService

from .environment import ConfigurationError, parse_env_file
from .server_ops import render_qr_ascii
from .ui import Console


def create_user(
    engine: Engine,
    *,
    username: str,
    password: str,
    admin: bool,
    display_name: str | None = None,
) -> UserRecord:
    return UserStore(engine).create(
        username=username,
        password=password,
        role="admin" if admin else "member",
        display_name=display_name,
    )


def reset_password(engine: Engine, *, username: str) -> str:
    users = UserStore(engine)
    found = users.find_for_login(username)
    if found is None:
        raise UserNotFound(username)
    temporary = generate_temporary_password()
    users.set_password(found[0].user_id, temporary, temporary=True)
    revoke_user_sessions(engine, found[0].user_id)
    DeviceSessionStore(engine).revoke_user_devices(found[0].user_id)
    return temporary


def list_users(engine: Engine) -> list[UserRecord]:
    return UserStore(engine).list()


def _require_user(engine: Engine, username: str) -> UserRecord:
    found = UserStore(engine).find_for_login(username)
    if found is None:
        raise UserNotFound(username)
    return found[0]


def set_user_active(engine: Engine, *, username: str, active: bool) -> tuple[UserRecord, int]:
    user = _require_user(engine, username)
    updated = UserStore(engine).update(user.user_id, active=active)
    revoked_devices = 0
    if not active:
        revoke_user_sessions(engine, user.user_id)
        revoked_devices = DeviceSessionStore(engine).revoke_user_devices(user.user_id)
    return updated, revoked_devices


def _set_user_daily_budget(engine: Engine, user: UserRecord, daily_usd: float) -> None:
    if daily_usd < 0:
        raise AccountError("daily-usd must be non-negative")
    budget_value = Decimal(f"{float(daily_usd):.4f}")
    now = utcnow()
    with engine.begin() as conn:
        existing_id = conn.execute(
            select(security_invite_acceptances.c.id).where(
                security_invite_acceptances.c.user_id == user.user_id
            )
        ).scalar_one_or_none()
        if existing_id is not None:
            conn.execute(
                update(security_invite_acceptances)
                .where(security_invite_acceptances.c.id == existing_id)
                .values(daily_budget_usd=budget_value, use_shared_ai_pool=True)
            )
        else:
            conn.execute(
                insert(security_invite_acceptances).values(
                    invite_id=f"quota_{uuid4().hex[:16]}",
                    user_id=user.user_id,
                    use_shared_ai_pool=True,
                    daily_budget_usd=budget_value,
                    accepted_at=now,
                )
            )


def inspect_user_quota(
    engine: Engine,
    *,
    username: str,
    daily_usd: float | None = None,
) -> dict[str, object]:
    user = _require_user(engine, username)
    if daily_usd is not None:
        _set_user_daily_budget(engine, user, float(daily_usd))
    budget = SharedPoolBudgetService(engine)
    allowance = budget.check_allowance(user.user_id, raise_on_exceeded=False)
    status = budget.member_status(user.user_id)
    return {
        "user_id": user.user_id,
        "username": user.username,
        "role": user.role,
        "usage_date": allowance.usage_date,
        "allowed": allowance.allowed,
        "is_unlimited": allowance.is_unlimited,
        "tokens_used": allowance.tokens_used,
        "token_limit": allowance.token_limit,
        "cost_used_usd": round(allowance.cost_used_usd, 6),
        "cost_limit_usd": round(allowance.cost_limit_usd, 6),
        "remaining_percent": allowance.remaining_percent,
        "pool_ready": status["ready"],
        "providers_count": status["providers_count"],
    }


def _resolve_public_url(paths: OrinPaths) -> str | None:
    env_url = str(os.getenv("ORIN_PUBLIC_URL") or "").strip()
    if env_url:
        return env_url.rstrip("/")
    env_file = paths.config / "orin.env"
    if env_file.is_file():
        try:
            parsed = parse_env_file(env_file)
            file_url = str(parsed.get("ORIN_PUBLIC_URL") or "").strip()
            if file_url:
                return file_url.rstrip("/")
        except ConfigurationError:
            pass
    return None


def _resolve_admin_actor_id(engine: Engine) -> str:
    for user in UserStore(engine).list():
        if user.active and user.is_admin:
            return user.user_id
    return FIRST_USER_ID


def create_invite(
    engine: Engine,
    *,
    name: str | None = None,
    role: str = "member",
    locale: str = DEFAULT_UI_LOCALE,
    lang: str = DEFAULT_PREFERRED_LANGUAGE,
    max_uses: int = 1,
    expires_days: int = 7,
    daily_budget_usd: float | None = None,
    server_url: str | None = None,
) -> InviteCreated:
    if expires_days < 1 or expires_days > 365:
        raise AccountError("expires-days must be between 1 and 365")
    return InviteStore(engine).create(
        created_by_user_id=_resolve_admin_actor_id(engine),
        suggested_display_name=name,
        role=role,
        default_ui_locale=locale,
        default_preferred_language=lang,
        use_shared_ai_pool=True,
        daily_budget_usd=daily_budget_usd,
        max_uses=int(max_uses),
        expires_in_hours=int(expires_days) * 24,
        server_url=server_url,
    )


def list_invites(engine: Engine) -> list[InviteRecord]:
    return InviteStore(engine).list_all()


def revoke_invite(engine: Engine, invite_id: str) -> bool:
    return InviteStore(engine).revoke(invite_id)


def _parse_scopes(raw_scopes: list[str] | str | None) -> list[str]:
    if raw_scopes is None:
        return ["api"]
    items = [raw_scopes] if isinstance(raw_scopes, str) else list(raw_scopes)
    parsed: list[str] = []
    for item in items:
        for part in str(item).split(","):
            clean = part.strip()
            if clean:
                parsed.append(clean)
    return parsed or ["api"]


def create_pat(
    engine: Engine,
    *,
    username: str,
    name: str,
    scopes: list[str] | str | None = None,
    expires_days: int | None = None,
) -> PatCreated:
    user = _require_user(engine, username)
    return PatManagementService(engine).create(
        user.user_id,
        name=name,
        scopes=_parse_scopes(scopes),
        expires_in_days=expires_days,
        is_admin=user.is_admin,
    )


def list_pats(engine: Engine, *, username: str, include_revoked: bool = False) -> list[PatRecord]:
    user = _require_user(engine, username)
    return PatManagementService(engine).list_for_user(user.user_id, include_revoked=include_revoked)


def revoke_pat(engine: Engine, *, username: str, credential_ref: str) -> bool:
    user = _require_user(engine, username)
    return PatManagementService(engine).revoke(user.user_id, credential_ref)


def _open_engine(paths: OrinPaths) -> Engine:
    url = os.getenv("DATABASE_URL", "").strip() or sqlite_url(paths.data / "orin.db")
    paths.ensure()
    engine = create_local_engine(url)
    upgrade(engine)
    return engine


def _emit_json(payload: object) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Argparse registration
# ---------------------------------------------------------------------------

def add_user_parser(commands: argparse._SubParsersAction) -> None:
    user = commands.add_parser("user", help="manage server profiles from the terminal")
    user_commands = user.add_subparsers(dest="user_command", metavar="action", required=True)

    create = user_commands.add_parser("create", help="create a profile (asks for the password)")
    create.add_argument("username")
    create.add_argument("--admin", action="store_true", help="give the profile admin rights")
    create.add_argument("--display-name", default=None)

    reset = user_commands.add_parser("reset-password", help="issue a temporary password and end the profile's sessions")
    reset.add_argument("username")

    list_p = user_commands.add_parser("list", help="list all server profiles")
    list_p.add_argument("--json", action="store_true", help="print structured JSON")

    disable_p = user_commands.add_parser("disable", help="disable a profile and revoke its sessions and devices")
    disable_p.add_argument("username")

    enable_p = user_commands.add_parser("enable", help="re-enable a disabled profile")
    enable_p.add_argument("username")

    quota_p = user_commands.add_parser("quota", help="inspect or update daily Shared AI Pool quota for a profile")
    quota_p.add_argument("username")
    quota_p.add_argument("--daily-usd", type=float, default=None, help="override daily fair-use budget in USD")
    quota_p.add_argument("--json", action="store_true", help="print structured JSON")


def add_invite_parser(commands: argparse._SubParsersAction) -> None:
    invite = commands.add_parser("invite", help="create, list, and revoke magic onboarding invites")
    sub = invite.add_subparsers(dest="invite_command", metavar="action", required=True)

    create_p = sub.add_parser("create", help="create a magic invite link and terminal QR code")
    create_p.add_argument("--name", default=None, help="suggested display name for the invitee")
    create_p.add_argument("--role", choices=("member", "admin"), default="member", help="profile role (default member)")
    create_p.add_argument("--locale", default=DEFAULT_UI_LOCALE, help="default UI locale (e.g. en, pt-BR)")
    create_p.add_argument("--lang", default=DEFAULT_PREFERRED_LANGUAGE, help="default preferred assistant language")
    create_p.add_argument("--max-uses", type=int, default=1, help="maximum times this invite can be accepted (default 1)")
    create_p.add_argument("--expires-days", type=int, default=7, help="days until expiration (default 7)")
    create_p.add_argument("--daily-budget-usd", type=float, default=None, help="optional daily Shared AI Pool budget in USD")
    create_p.add_argument("--json", action="store_true", help="print structured JSON")

    list_p = sub.add_parser("list", help="list all invites")
    list_p.add_argument("--json", action="store_true", help="print structured JSON")

    revoke_p = sub.add_parser("revoke", help="revoke an existing invite")
    revoke_p.add_argument("invite_id")


def add_token_parser(commands: argparse._SubParsersAction) -> None:
    token = commands.add_parser("token", help="create, list, and revoke Personal Access Tokens (API Keys)")
    sub = token.add_subparsers(dest="token_command", metavar="action", required=True)

    create_p = sub.add_parser("create", help="create a new Personal Access Token (shown once)")
    create_p.add_argument("username")
    create_p.add_argument("--name", required=True, help="descriptive label for this API key")
    create_p.add_argument(
        "--scopes",
        action="append",
        default=None,
        help="comma-separated or repeated scopes (default: api)",
    )
    create_p.add_argument("--expires-days", type=int, default=None, help="optional expiration in days")
    create_p.add_argument("--json", action="store_true", help="print structured JSON")

    list_p = sub.add_parser("list", help="list Personal Access Tokens for a profile")
    list_p.add_argument("username")
    list_p.add_argument("--include-revoked", action="store_true", help="also include revoked tokens")
    list_p.add_argument("--json", action="store_true", help="print structured JSON")

    revoke_p = sub.add_parser("revoke", help="revoke a Personal Access Token")
    revoke_p.add_argument("username")
    revoke_p.add_argument("credential_ref")


# ---------------------------------------------------------------------------
# Command dispatchers
# ---------------------------------------------------------------------------

def command_user(arguments: argparse.Namespace, paths: OrinPaths, console: Console) -> int:
    engine = _open_engine(paths)
    action = getattr(arguments, "user_command", None)
    as_json = bool(getattr(arguments, "json", False))
    try:
        if action == "create":
            password = getpass.getpass("Senha: ")
            if password != getpass.getpass("Repita a senha: "):
                console.error("As senhas não conferem.")
                return 1
            user = create_user(
                engine,
                username=arguments.username,
                password=password,
                admin=arguments.admin,
                display_name=arguments.display_name,
            )
            console.line(f"Perfil {user.username} criado ({user.role}).")
            return 0

        if action == "reset-password":
            temporary = reset_password(engine, username=arguments.username)
            console.line(f"Senha provisória de {arguments.username}: {temporary}")
            console.line("Ela precisa ser trocada no primeiro login.")
            return 0

        if action == "list":
            records = list_users(engine)
            if as_json:
                _emit_json([record.public() for record in records])
                return 0
            if not records:
                console.line("No profiles found.")
                return 0
            console.line(
                f"{'USERNAME':<20} {'DISPLAY NAME':<22} {'ROLE':<8} {'ACTIVE':<8} {'LOCALE':<8} {'LANGUAGE'}"
            )
            for rec in records:
                console.line(
                    f"{rec.username:<20} {rec.display_name[:21]:<22} {rec.role:<8} "
                    f"{('yes' if rec.active else 'no'):<8} {rec.ui_locale:<8} {rec.preferred_language}"
                )
            return 0

        if action == "disable":
            updated, revoked_devices = set_user_active(engine, username=arguments.username, active=False)
            console.line(
                f"Profile {updated.username} disabled (web sessions revoked, {revoked_devices} device(s) revoked)."
            )
            return 0

        if action == "enable":
            updated, _ = set_user_active(engine, username=arguments.username, active=True)
            console.line(f"Profile {updated.username} enabled.")
            return 0

        if action == "quota":
            summary = inspect_user_quota(
                engine,
                username=arguments.username,
                daily_usd=getattr(arguments, "daily_usd", None),
            )
            if as_json:
                _emit_json(summary)
                return 0
            limit_label = "unlimited (admin)" if summary["is_unlimited"] else f"${summary['cost_limit_usd']:.2f}/day"
            console.line(f"Profile:   {summary['username']} ({summary['role']})")
            console.line(f"Date:      {summary['usage_date']}")
            console.line(f"Tokens:    {summary['tokens_used']} / {summary['token_limit']}")
            console.line(f"Cost:      ${summary['cost_used_usd']:.4f} / {limit_label}")
            console.line(f"Remaining: {summary['remaining_percent']}% (allowed={summary['allowed']})")
            return 0

        console.error(f"Unknown user action: {action}")
        return 2
    except AccountError as error:
        console.error(f"{error.code}: {error}")
        return 1
    finally:
        engine.dispose()


def command_invite(arguments: argparse.Namespace, paths: OrinPaths, console: Console) -> int:
    engine = _open_engine(paths)
    action = getattr(arguments, "invite_command", None)
    as_json = bool(getattr(arguments, "json", False))
    try:
        if action == "create":
            public_url = _resolve_public_url(paths)
            created = create_invite(
                engine,
                name=getattr(arguments, "name", None),
                role=str(getattr(arguments, "role", "member")),
                locale=str(getattr(arguments, "locale", DEFAULT_UI_LOCALE)),
                lang=str(getattr(arguments, "lang", DEFAULT_PREFERRED_LANGUAGE)),
                max_uses=int(getattr(arguments, "max_uses", 1)),
                expires_days=int(getattr(arguments, "expires_days", 7)),
                daily_budget_usd=getattr(arguments, "daily_budget_usd", None),
                server_url=public_url,
            )
            if as_json:
                payload = created.public()
                payload["qr_ascii"] = render_qr_ascii(created.invite_url or f"/invite/{created.token}")
                _emit_json(payload)
                return 0
            display_url = created.invite_url or f"/invite/{created.token}"
            console.line(f"Invite created: {created.invite.invite_id}")
            console.line(f"  Role:      {created.invite.role}")
            console.line(f"  Max uses:  {created.invite.max_uses}")
            console.line(f"  Expires:   {created.invite.expires_at.isoformat()}")
            console.line(f"  Link:      {display_url}")
            qr = render_qr_ascii(display_url)
            if qr:
                console.line("")
                console.line(qr)
            return 0

        if action == "list":
            invites = list_invites(engine)
            if as_json:
                _emit_json([inv.admin_public() for inv in invites])
                return 0
            if not invites:
                console.line("No invites found.")
                return 0
            now = utcnow()
            console.line(f"{'INVITE ID':<38} {'ROLE':<8} {'USES':<7} {'STATUS':<10} {'NAME'}")
            for inv in invites:
                if inv.revoked:
                    status = "revoked"
                elif inv.uses_count >= inv.max_uses:
                    status = "used"
                elif inv.expires_at <= now:
                    status = "expired"
                else:
                    status = "active"
                console.line(
                    f"{inv.invite_id:<38} {inv.role:<8} {f'{inv.uses_count}/{inv.max_uses}':<7} "
                    f"{status:<10} {inv.suggested_display_name or '-'}"
                )
            return 0

        if action == "revoke":
            ok = revoke_invite(engine, arguments.invite_id)
            if not ok:
                console.error(f"Invite not found or already revoked: {arguments.invite_id}")
                return 1
            console.line(f"Invite revoked: {arguments.invite_id}")
            return 0

        console.error(f"Unknown invite action: {action}")
        return 2
    except AccountError as error:
        console.error(f"{error.code}: {error}")
        return 1
    finally:
        engine.dispose()


def command_token(arguments: argparse.Namespace, paths: OrinPaths, console: Console) -> int:
    engine = _open_engine(paths)
    action = getattr(arguments, "token_command", None)
    as_json = bool(getattr(arguments, "json", False))
    try:
        if action == "create":
            created = create_pat(
                engine,
                username=arguments.username,
                name=arguments.name,
                scopes=getattr(arguments, "scopes", None),
                expires_days=getattr(arguments, "expires_days", None),
            )
            if as_json:
                _emit_json(created.public())
                return 0
            console.line(f"API Key created for {arguments.username}:")
            console.line(f"  Ref:     {created.pat.credential_ref}")
            console.line(f"  Name:    {created.pat.name}")
            console.line(f"  Scopes:  {', '.join(created.pat.scopes)}")
            if created.pat.expires_at is not None:
                console.line(f"  Expires: {created.pat.expires_at.isoformat()}")
            console.line(f"  Token:   {created.token}")
            console.line("Store this token safely now; it will not be shown again.")
            return 0

        if action == "list":
            records = list_pats(
                engine,
                username=arguments.username,
                include_revoked=bool(getattr(arguments, "include_revoked", False)),
            )
            if as_json:
                _emit_json([rec.public() for rec in records])
                return 0
            if not records:
                console.line(f"No API keys found for {arguments.username}.")
                return 0
            console.line(f"{'CREDENTIAL REF':<38} {'NAME':<20} {'SCOPES':<28} {'STATUS'}")
            for rec in records:
                status = "revoked" if rec.revoked else "active"
                console.line(
                    f"{rec.credential_ref:<38} {rec.name[:19]:<20} {','.join(rec.scopes)[:27]:<28} {status}"
                )
            return 0

        if action == "revoke":
            ok = revoke_pat(engine, username=arguments.username, credential_ref=arguments.credential_ref)
            if not ok:
                console.error(f"Token not found or already revoked: {arguments.credential_ref}")
                return 1
            console.line(f"Token revoked: {arguments.credential_ref}")
            return 0

        console.error(f"Unknown token action: {action}")
        return 2
    except (AccountError, AdminRequiredError) as error:
        code = getattr(error, "code", "error")
        console.error(f"{code}: {error}")
        return 1
    finally:
        engine.dispose()


__all__ = [
    "add_invite_parser",
    "add_token_parser",
    "add_user_parser",
    "command_invite",
    "command_token",
    "command_user",
    "create_invite",
    "create_pat",
    "create_user",
    "inspect_user_quota",
    "list_invites",
    "list_pats",
    "list_users",
    "reset_password",
    "revoke_invite",
    "revoke_pat",
    "set_user_active",
]

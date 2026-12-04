"""Daily fair-use budget accounting and metered streaming transport for Shared AI Pool."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
import logging
from typing import Any

from sqlalchemy import desc, insert, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from agentos.agentic.provider_stream import NormalizedStreamItem
from agentos.persistence.postgres.schema import (
    instance_shared_providers,
    instance_shared_usage_daily,
    security_invite_acceptances,
    security_invites,
    users,
)
from agentos.provider_catalog.pricing import estimate_cost_usd

from .store import (
    DEFAULT_MEMBER_DAILY_COST_LIMIT_USD,
    DEFAULT_MEMBER_DAILY_TOKEN_LIMIT,
    SHARED_CHAT_PROVIDERS,
    SHARED_SEARCH_PROVIDERS,
    SHARED_VOICE_PROVIDERS,
    SharedPoolStore,
    SharedUsageSummary,
    _usage_from_row,
)

_LOGGER = logging.getLogger("agentos.shared_pool.budget")


class SharedPoolDailyLimitReached(RuntimeError):
    """Raised when a member reaches 100% of their daily fair-use budget on the Shared Pool."""

    code: str = "shared_pool_daily_limit_reached"

    def __init__(
        self,
        *,
        user_id: str,
        usage_date: str,
        tokens_used: int,
        token_limit: int,
        cost_used_usd: float,
        cost_limit_usd: float,
        reason: str = "daily_limit_reached",
        message: str | None = None,
    ) -> None:
        self.user_id = str(user_id)
        self.usage_date = str(usage_date)
        self.tokens_used = int(tokens_used)
        self.token_limit = int(token_limit)
        self.cost_used_usd = float(cost_used_usd)
        self.cost_limit_usd = float(cost_limit_usd)
        self.reason = str(reason)
        friendly = (
            message
            or "Daily shared AI fair-use limit reached. You can continue tomorrow or connect your own provider key in Settings."
        )
        super().__init__(friendly)

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "reason": self.reason,
            "message": str(self),
            "usage_date": self.usage_date,
            "remaining_percent": 0,
        }


@dataclass(frozen=True, slots=True)
class BudgetAllowance:
    allowed: bool
    remaining_percent: int
    tokens_used: int
    token_limit: int
    cost_used_usd: float
    cost_limit_usd: float
    is_unlimited: bool = False
    usage_date: str = ""


def _utc_usage_date(usage_date: str | None = None) -> str:
    if usage_date and str(usage_date).strip():
        return str(usage_date).strip()
    return datetime.now(UTC).strftime("%Y-%m-%d")


class SharedPoolBudgetService:
    """Enforces and records daily ``fair_use_budget`` limits for the Instance Shared AI Pool."""

    def __init__(
        self,
        engine: Engine,
        *,
        store: SharedPoolStore | None = None,
    ) -> None:
        self._engine = engine
        self._store = store or SharedPoolStore(engine, cipher_required=False)

    @staticmethod
    def _user_role(conn: Connection, user_id: str) -> str | None:
        row = conn.execute(
            select(users.c.role).where(users.c.user_id == str(user_id))
        ).first()
        if row is None or not row[0]:
            return None
        return str(row[0]).strip().lower()

    @staticmethod
    def _invite_policy(conn: Connection, user_id: str) -> tuple[bool, float | None]:
        acceptance = conn.execute(
            select(
                security_invite_acceptances.c.use_shared_ai_pool,
                security_invite_acceptances.c.daily_budget_usd,
            ).where(security_invite_acceptances.c.user_id == str(user_id))
        ).mappings().first()
        if acceptance is not None:
            use_pool = bool(acceptance["use_shared_ai_pool"])
            raw_budget = acceptance.get("daily_budget_usd")
            override_usd = float(raw_budget) if raw_budget is not None else None
            return (use_pool, override_usd)

        row = conn.execute(
            select(
                security_invites.c.use_shared_ai_pool,
                security_invites.c.daily_budget_usd,
            )
            .where(security_invites.c.accepted_user_id == str(user_id))
            .order_by(desc(security_invites.c.created_at))
        ).mappings().first()
        if row is None:
            return (True, None)
        use_pool = bool(row["use_shared_ai_pool"])
        raw_budget = row.get("daily_budget_usd")
        override_usd = float(raw_budget) if raw_budget is not None else None
        return (use_pool, override_usd)

    @staticmethod
    def _provider_limits(conn: Connection, provider: str | None) -> tuple[int, float]:
        if provider:
            clean = str(provider).strip().lower()
            row = conn.execute(
                select(
                    instance_shared_providers.c.member_daily_token_limit,
                    instance_shared_providers.c.member_daily_cost_limit_usd,
                ).where(instance_shared_providers.c.provider == clean)
            ).mappings().first()
            if row is not None:
                return (int(row["member_daily_token_limit"]), float(row["member_daily_cost_limit_usd"]))

        rows = conn.execute(
            select(
                instance_shared_providers.c.member_daily_token_limit,
                instance_shared_providers.c.member_daily_cost_limit_usd,
            ).where(instance_shared_providers.c.enabled.is_(True))
        ).mappings().all()
        if not rows:
            return (DEFAULT_MEMBER_DAILY_TOKEN_LIMIT, DEFAULT_MEMBER_DAILY_COST_LIMIT_USD)
        token_limit = max(int(r["member_daily_token_limit"]) for r in rows)
        cost_limit = max(float(r["member_daily_cost_limit_usd"]) for r in rows)
        return (token_limit, cost_limit)

    def check_allowance(
        self,
        user_id: str,
        *,
        provider: str | None = None,
        usage_date: str | None = None,
        raise_on_exceeded: bool = True,
    ) -> BudgetAllowance:
        clean_user = str(user_id or "").strip()
        target_date = _utc_usage_date(usage_date)

        with self._engine.connect() as conn:
            role = self._user_role(conn, clean_user)
            use_pool_allowed, invite_budget_usd = self._invite_policy(conn, clean_user)
            token_limit, cost_limit_usd = self._provider_limits(conn, provider)
            if invite_budget_usd is not None:
                cost_limit_usd = max(0.0, float(invite_budget_usd))

            usage_row = conn.execute(
                select(
                    instance_shared_usage_daily.c.input_tokens,
                    instance_shared_usage_daily.c.output_tokens,
                    instance_shared_usage_daily.c.estimated_cost_usd,
                ).where(
                    instance_shared_usage_daily.c.user_id == clean_user,
                    instance_shared_usage_daily.c.usage_date == target_date,
                )
            ).mappings().first()

        tokens_used = (
            int(usage_row["input_tokens"]) + int(usage_row["output_tokens"])
            if usage_row is not None
            else 0
        )
        cost_used_usd = float(usage_row["estimated_cost_usd"]) if usage_row is not None else 0.0

        # Instance admins are never blocked by member fair-use caps.
        if role == "admin":
            return BudgetAllowance(
                allowed=True,
                remaining_percent=100,
                tokens_used=tokens_used,
                token_limit=token_limit,
                cost_used_usd=cost_used_usd,
                cost_limit_usd=cost_limit_usd,
                is_unlimited=True,
                usage_date=target_date,
            )

        if not use_pool_allowed:
            if raise_on_exceeded:
                raise SharedPoolDailyLimitReached(
                    user_id=clean_user,
                    usage_date=target_date,
                    tokens_used=tokens_used,
                    token_limit=token_limit,
                    cost_used_usd=cost_used_usd,
                    cost_limit_usd=cost_limit_usd,
                    reason="pool_disabled",
                    message="Shared AI pool access is not enabled for this profile. Connect your own provider key in Settings.",
                )
            return BudgetAllowance(
                allowed=False,
                remaining_percent=0,
                tokens_used=tokens_used,
                token_limit=token_limit,
                cost_used_usd=cost_used_usd,
                cost_limit_usd=cost_limit_usd,
                is_unlimited=False,
                usage_date=target_date,
            )

        token_exceeded = token_limit <= 0 or tokens_used >= token_limit
        cost_exceeded = cost_limit_usd <= 0.0 or cost_used_usd >= cost_limit_usd - 1e-9

        if token_exceeded or cost_exceeded:
            reason = "cost_limit" if cost_exceeded and not token_exceeded else "token_limit"
            if raise_on_exceeded:
                raise SharedPoolDailyLimitReached(
                    user_id=clean_user,
                    usage_date=target_date,
                    tokens_used=tokens_used,
                    token_limit=token_limit,
                    cost_used_usd=cost_used_usd,
                    cost_limit_usd=cost_limit_usd,
                    reason=reason,
                )
            return BudgetAllowance(
                allowed=False,
                remaining_percent=0,
                tokens_used=tokens_used,
                token_limit=token_limit,
                cost_used_usd=cost_used_usd,
                cost_limit_usd=cost_limit_usd,
                is_unlimited=False,
                usage_date=target_date,
            )

        token_ratio = tokens_used / token_limit
        cost_ratio = cost_used_usd / cost_limit_usd
        used_ratio = max(token_ratio, cost_ratio)
        remaining_percent = max(0, min(100, int(round((1.0 - used_ratio) * 100))))

        return BudgetAllowance(
            allowed=True,
            remaining_percent=remaining_percent,
            tokens_used=tokens_used,
            token_limit=token_limit,
            cost_used_usd=cost_used_usd,
            cost_limit_usd=cost_limit_usd,
            is_unlimited=False,
            usage_date=target_date,
        )

    def record_usage(
        self,
        user_id: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float = 0.0,
        requests: int = 1,
        usage_date: str | None = None,
    ) -> SharedUsageSummary:
        clean_user = str(user_id or "").strip()
        if not clean_user:
            raise ValueError("user_id is required")
        target_date = _utc_usage_date(usage_date)
        delta_in = max(0, int(input_tokens or 0))
        delta_out = max(0, int(output_tokens or 0))
        delta_req = max(0, int(requests or 0))
        delta_cost = Decimal(f"{max(0.0, float(cost_usd or 0.0)):.6f}")
        now = datetime.now(UTC)

        for _attempt in range(2):
            try:
                with self._engine.begin() as conn:
                    res = conn.execute(
                        update(instance_shared_usage_daily)
                        .where(
                            instance_shared_usage_daily.c.user_id == clean_user,
                            instance_shared_usage_daily.c.usage_date == target_date,
                        )
                        .values(
                            input_tokens=instance_shared_usage_daily.c.input_tokens + delta_in,
                            output_tokens=instance_shared_usage_daily.c.output_tokens + delta_out,
                            estimated_cost_usd=instance_shared_usage_daily.c.estimated_cost_usd + delta_cost,
                            request_count=instance_shared_usage_daily.c.request_count + delta_req,
                            updated_at=now,
                        )
                    )
                    if (res.rowcount or 0) == 0:
                        conn.execute(
                            insert(instance_shared_usage_daily).values(
                                user_id=clean_user,
                                usage_date=target_date,
                                input_tokens=delta_in,
                                output_tokens=delta_out,
                                estimated_cost_usd=delta_cost,
                                request_count=delta_req,
                                updated_at=now,
                            )
                        )
                    row = conn.execute(
                        select(instance_shared_usage_daily).where(
                            instance_shared_usage_daily.c.user_id == clean_user,
                            instance_shared_usage_daily.c.usage_date == target_date,
                        )
                    ).mappings().one()
                return _usage_from_row(row)
            except IntegrityError:
                continue
        raise RuntimeError("failed to record shared pool daily usage")

    def member_status(
        self,
        user_id: str,
        *,
        usage_date: str | None = None,
    ) -> dict[str, object]:
        active = [rec for rec in self._store.list_providers(enabled_only=True) if rec.is_usable()]
        chat_ready_pool = any(rec.provider in SHARED_CHAT_PROVIDERS for rec in active)
        voice_ready_pool = any(
            rec.provider in SHARED_VOICE_PROVIDERS
            or bool(rec.default_stt_model)
            or bool(rec.default_tts_model)
            for rec in active
        )
        search_ready_pool = any(rec.provider in SHARED_SEARCH_PROVIDERS for rec in active)

        allowance = self.check_allowance(
            user_id,
            usage_date=usage_date,
            raise_on_exceeded=False,
        )
        has_any = bool(active)
        return {
            "ready": bool(chat_ready_pool and allowance.allowed),
            "voice_ready": bool(voice_ready_pool and allowance.allowed),
            "search_ready": bool(search_ready_pool and allowance.allowed),
            "remaining_percent": allowance.remaining_percent if has_any else 0,
            "providers_count": len(active),
        }


class SharedPoolMeteredTransport:
    """Transparent streaming wrapper that enforces and meters ``fair_use_budget`` per call."""

    def __init__(
        self,
        *,
        inner: Any,
        budget_service: SharedPoolBudgetService,
        user_id: str,
        provider: str,
        model: str,
        base_url: str = "",
    ) -> None:
        self._inner = inner
        self._budget_service = budget_service
        self._user_id = str(user_id)
        self.provider = str(provider)
        self.model = str(model)
        self.base_url = str(base_url or getattr(inner, "base_url", "") or "")
        self.source = "shared_pool"
        self._closed = False

    def close(self) -> None:
        self._closed = True
        closer = getattr(self._inner, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass

    def stream(
        self,
        request: Mapping[str, object],
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[NormalizedStreamItem]:
        if self._closed:
            return
        # Re-verify daily allowance before every upstream call.
        self._budget_service.check_allowance(self._user_id, provider=self.provider)

        forwarded_request: Mapping[str, object] = request
        if isinstance(request, Mapping):
            raw_model = str(request.get("model") or "").strip().lower()
            if not raw_model or raw_model == "auto":
                copied = dict(request)
                copied["model"] = self.model
                forwarded_request = copied

        input_tokens = 0
        output_tokens = 0
        reported_cost_usd: float | None = None
        started = False

        try:
            stream_fn = self._inner.stream
            if cancel_check is not None:
                try:
                    items = stream_fn(forwarded_request, cancel_check=cancel_check)
                except TypeError:
                    items = stream_fn(forwarded_request)
            else:
                items = stream_fn(forwarded_request)
            started = True
            for item in items:
                if self._closed:
                    return
                if item.usage is not None:
                    if item.usage.input_tokens is not None:
                        input_tokens = max(input_tokens, int(item.usage.input_tokens))
                    if item.usage.output_tokens is not None:
                        output_tokens = max(output_tokens, int(item.usage.output_tokens))
                if item.cost is not None:
                    raw_cost = getattr(item.cost, "total_usd", item.cost)
                    if raw_cost is not None:
                        reported_cost_usd = max(
                            reported_cost_usd or 0.0,
                            float(raw_cost),
                        )
                yield item
        finally:
            if started:
                cost_usd = (
                    reported_cost_usd
                    if reported_cost_usd is not None
                    else (
                        estimate_cost_usd(
                            provider=self.provider,
                            model_id=self.model,
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                        )
                        or 0.0
                    )
                )
                try:
                    self._budget_service.record_usage(
                        self._user_id,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        cost_usd=cost_usd,
                        requests=1,
                    )
                except Exception:
                    _LOGGER.warning("failed to record shared pool usage for user=%s", self._user_id, exc_info=True)


__all__ = [
    "BudgetAllowance",
    "SharedPoolBudgetService",
    "SharedPoolDailyLimitReached",
    "SharedPoolMeteredTransport",
]

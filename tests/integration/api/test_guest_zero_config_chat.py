"""End-to-end integration test: guest zero-config onboarding via Magic Invite + Shared AI Pool + Orin Auto."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from decimal import Decimal
from uuid import uuid4

import pytest

from agentos.agentic.provider_stream import (
    NormalizedStreamItem,
    ProviderUsage,
    StreamKind,
)
from agentos.agentic.transport_factory import build_provider_transport
from agentos.agentic.web_search import create_search_client_for_user
from agentos.conversations.btw import build_btw_context, resolve_btw_transport
from agentos.installation import reset_cached_paths
from agentos.live_voice.credentials import clear_credential_cache, resolve_cloud_credential
from agentos.shared_pool import SharedPoolDailyLimitReached, SharedPoolMeteredTransport
from tests.integration.server_world import ORIGIN, PASSWORD, build_server_world


def _make_fake_transport_cls(captured: list[dict[str, object]], *, usage_tokens: tuple[int, int], cost_usd: float):
    class FakeHttpTransport:
        def __init__(self, *, provider: str, base_url: str, api_key: str, model: str, num_ctx=None) -> None:
            self.provider = provider
            self.base_url = base_url
            self.api_key = api_key
            self.model = model
            self.num_ctx = num_ctx
            captured.append(
                {
                    "provider": provider,
                    "base_url": base_url,
                    "api_key": api_key,
                    "model": model,
                }
            )

        def stream(self, request: Mapping[str, object], *, cancel_check=None) -> Iterator[NormalizedStreamItem]:
            captured[-1]["request_model"] = request.get("model")
            in_tok, out_tok = usage_tokens
            yield NormalizedStreamItem(StreamKind.TEXT_DELTA, 1, text="Hello from Shared Pool!")
            yield NormalizedStreamItem(
                StreamKind.USAGE,
                2,
                usage=ProviderUsage(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=in_tok + out_tok,
                    measurement="CONFIRMED",
                ),
                cost=Decimal(str(cost_usd)),
            )
            yield NormalizedStreamItem(StreamKind.FINISH, 3, finish_reason="stop")

        def close(self) -> None:
            pass

    return FakeHttpTransport


def test_guest_zero_config_chat_end_to_end_shared_pool_and_budget(tmp_path, monkeypatch) -> None:
    clear_credential_cache()
    world = build_server_world(tmp_path, monkeypatch)
    try:
        admin = world.admin("carla")
        shared_openai_secret = "sk-shared-openai-top-secret-4242"
        shared_brave_secret = "BSA-shared-brave-secret-7777"

        # 1. Admin configures OpenAI and Brave Search in Instance Shared AI Pool.
        put_openai = admin.api.put(
            "/v1/admin/shared-pool/openai",
            json={
                "enabled": True,
                "api_key": shared_openai_secret,
                "default_fast_model": "gpt-4o-mini",
                "default_smart_model": "gpt-4o",
                "default_vision_model": "gpt-4o",
                "member_daily_token_limit": 20_000,
                "member_daily_cost_limit_usd": 2.0,
            },
            headers=admin.headers(),
        )
        assert put_openai.status_code == 200, put_openai.text
        assert shared_openai_secret not in put_openai.text
        assert put_openai.json()["has_key"] is True
        assert put_openai.json()["enabled"] is True

        # Partial update without api_key preserves stored encrypted key.
        patch_models = admin.api.put(
            "/v1/admin/shared-pool/openai",
            json={"default_fast_model": "gpt-4.1-mini"},
            headers=admin.headers(),
        )
        assert patch_models.status_code == 200, patch_models.text
        assert patch_models.json()["has_key"] is True
        assert patch_models.json()["default_fast_model"] == "gpt-4.1-mini"
        assert patch_models.json()["default_smart_model"] == "gpt-4o"
        assert shared_openai_secret not in patch_models.text

        put_brave = admin.api.put(
            "/v1/admin/shared-pool/brave_search",
            json={
                "enabled": True,
                "api_key": shared_brave_secret,
            },
            headers=admin.headers(),
        )
        assert put_brave.status_code == 200, put_brave.text
        assert shared_brave_secret not in put_brave.text

        # Admin GET lists both providers without leaking keys.
        admin_list = admin.api.get("/v1/admin/shared-pool")
        assert admin_list.status_code == 200, admin_list.text
        assert shared_openai_secret not in admin_list.text
        assert shared_brave_secret not in admin_list.text
        assert len(admin_list.json()["providers"]) == 2

        # 2. Admin generates a Magic Invite with a custom daily_budget_usd override ($0.50).
        invite_resp = admin.api.post(
            "/v1/admin/invites",
            json={
                "suggested_display_name": "Guest Maria",
                "role": "member",
                "default_ui_locale": "pt-BR",
                "default_preferred_language": "pt-BR",
                "use_shared_ai_pool": True,
                "daily_budget_usd": 0.50,
            },
            headers=admin.headers(),
        )
        assert invite_resp.status_code == 201, invite_resp.text
        invite_token = invite_resp.json()["token"]

        # 3. Guest accepts the Magic Invite with zero personal API keys configured.
        guest_api = world.client()
        accept_resp = guest_api.post(
            f"/v1/auth/invites/{invite_token}/accept",
            json={
                "username": "maria",
                "password": PASSWORD,
                "display_name": "Maria",
                "ui_locale": "pt-BR",
                "preferred_language": "pt-BR",
            },
            headers={"Origin": ORIGIN},
        )
        assert accept_resp.status_code == 201, accept_resp.text
        guest_csrf = accept_resp.json()["csrf_token"]
        guest_user_id = accept_resp.json()["user"]["user_id"]

        def guest_headers() -> dict[str, str]:
            return {"Origin": ORIGIN, "X-CSRF-Token": guest_csrf, "Idempotency-Key": uuid4().hex}

        # Guest cannot access admin shared-pool endpoints.
        assert guest_api.get("/v1/admin/shared-pool").status_code == 403
        assert guest_api.put("/v1/admin/shared-pool/openai", json={"enabled": False}, headers=guest_headers()).status_code == 403

        # 4. Guest checks /v1/shared-pool/status -> ready out of the box, zero keys exposed.
        status_resp = guest_api.get("/v1/shared-pool/status")
        assert status_resp.status_code == 200, status_resp.text
        assert shared_openai_secret not in status_resp.text
        assert shared_brave_secret not in status_resp.text
        status_body = status_resp.json()
        assert status_body["ready"] is True
        assert status_body["voice_ready"] is True
        assert status_body["search_ready"] is True
        assert status_body["remaining_percent"] == 100
        assert status_body["providers_count"] == 2

        # 5. Guest creates a conversation and sends a follow-up with provider="auto", model_id="auto".
        conv_resp = guest_api.post(
            "/v1/conversations",
            json={
                "message": "Oi Orin, me ajuda a organizar meu dia!",
                "selection": {"provider": "auto", "model_id": "auto"},
            },
            headers=guest_headers(),
        )
        assert conv_resp.status_code == 201, conv_resp.text
        conversation_id = conv_resp.json()["conversation_id"]

        follow_resp = guest_api.post(
            f"/v1/conversations/{conversation_id}/messages",
            json={
                "message": "Quais prioridades voce sugere?",
                "selection": {"provider": "auto", "model_id": "auto"},
            },
            headers=guest_headers(),
        )
        assert follow_resp.status_code == 201, follow_resp.text

        # 6. Runtime resolves transport for provider="auto" -> SharedPoolMeteredTransport using shared key.
        captured: list[dict[str, object]] = []
        fake_cls = _make_fake_transport_cls(captured, usage_tokens=(1_500, 500), cost_usd=0.25)
        transport = build_provider_transport(
            world.engine,
            user_id=guest_user_id,
            provider="auto",
            model_id="auto",
            http_transport_cls=fake_cls,
        )
        assert isinstance(transport, SharedPoolMeteredTransport)
        assert transport.provider == "openai"
        assert transport.model == "gpt-4o"
        assert captured[-1]["api_key"] == shared_openai_secret

        items = list(transport.stream({"model": "auto", "messages": [{"role": "user", "content": "hi"}]}))
        assert any(item.kind == StreamKind.TEXT_DELTA and "Shared Pool" in item.text for item in items)
        assert captured[-1]["request_model"] == "gpt-4o"

        # 7. Verify /btw resolves provider="auto" using fast tier ("gpt-4.1-mini").
        btw_snapshot = build_btw_context(
            world.engine,
            user_id=guest_user_id,
            conversation_id=conversation_id,
            question="Resumo rapido?",
        )
        assert btw_snapshot.provider == "openai"
        assert btw_snapshot.model_id == "gpt-4.1-mini"
        btw_transport = resolve_btw_transport(world.engine, user_id=guest_user_id, snapshot=btw_snapshot)
        assert isinstance(btw_transport, SharedPoolMeteredTransport)
        assert btw_transport.model == "gpt-4.1-mini"

        # 8. Verify live voice credential and web search client transparently fall back to Shared Pool.
        voice_cred = resolve_cloud_credential(world.services, guest_user_id, "openai")
        assert voice_cred is not None
        assert voice_cred.api_key == shared_openai_secret

        search_client = create_search_client_for_user(world.engine, guest_user_id, env={})
        assert search_client is not None

        # 9. Verify budget accounting after first stream ($0.25 of $0.50 invite cap -> 50% remaining).
        mid_status = guest_api.get("/v1/shared-pool/status").json()
        assert mid_status["ready"] is True
        assert mid_status["remaining_percent"] == 50

        admin_usage = admin.api.get("/v1/admin/shared-pool").json()["usage_summary"]
        assert len(admin_usage) == 1
        assert admin_usage[0]["user_id"] == guest_user_id
        assert admin_usage[0]["tokens_used"] == 2_000
        assert admin_usage[0]["request_count"] == 1
        assert admin_usage[0]["estimated_cost_usd"] == pytest.approx(0.25)

        # 10. Second stream consumes the remaining $0.25 -> hits 100% of $0.50 daily cap.
        list(transport.stream({"model": "auto", "messages": [{"role": "user", "content": "more"}]}))

        # Subsequent call is blocked with structured code shared_pool_daily_limit_reached.
        with pytest.raises(SharedPoolDailyLimitReached) as exc_info:
            build_provider_transport(
                world.engine,
                user_id=guest_user_id,
                provider="auto",
                model_id="auto",
                http_transport_cls=fake_cls,
            )
        assert exc_info.value.code == "shared_pool_daily_limit_reached"
        assert shared_openai_secret not in str(exc_info.value)

        # Status now reflects 0% remaining and not ready; live voice cache is invalidated immediately!
        exhausted_status = guest_api.get("/v1/shared-pool/status").json()
        assert exhausted_status["ready"] is False
        assert exhausted_status["voice_ready"] is False
        assert exhausted_status["search_ready"] is False
        assert exhausted_status["remaining_percent"] == 0

        assert resolve_cloud_credential(world.services, guest_user_id, "openai") is None
        assert create_search_client_for_user(world.engine, guest_user_id, env={}) is None

        # 11. Admin removes shared provider cleanly.
        del_resp = admin.api.delete("/v1/admin/shared-pool/openai", headers=admin.headers())
        assert del_resp.status_code == 204
        assert admin.api.delete("/v1/admin/shared-pool/openai", headers=admin.headers()).status_code == 404
    finally:
        clear_credential_cache()
        reset_cached_paths()

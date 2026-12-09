"""Red team, round 1: the cache is subtracted only when the provider counted it inside ``input_tokens``.

The CLIs and the OpenAI shape report the cache reads inside the input (``prompt_tokens`` includes ``cached_tokens``;
``CliUsage.context_tokens`` adds ``cache_read``). The Anthropic Messages API reports ``input_tokens`` without them, so
subtracting there would undercount the goal's spending.
"""

from __future__ import annotations

from agentos.agentic.provider_stream import FinishReason, NormalizedStreamItem, StreamKind, _usage
from agentos.providers.models import ProviderUsage


def test_the_anthropic_shape_counts_the_cache_outside_the_input() -> None:
    parsed = _usage({"input_tokens": 200, "output_tokens": 50, "cache_read_input_tokens": 800})
    assert (parsed.input_tokens, parsed.cached_input_tokens, parsed.cache_in_input) == (200, 800, False)


def test_the_openai_shape_counts_the_cache_inside_the_input() -> None:
    parsed = _usage({"prompt_tokens": 1000, "completion_tokens": 50, "prompt_tokens_details": {"cached_tokens": 800}})
    assert (parsed.input_tokens, parsed.cached_input_tokens, parsed.cache_in_input) == (1000, 800, True)


def test_the_cli_usage_counts_the_cache_inside_the_input() -> None:
    from agentos.providers.cli_adapter import CliUsage

    usage = CliUsage(input_tokens=200, output_tokens=50, cache_read_input_tokens=800).to_stream_usage()
    assert (usage.input_tokens, usage.cached_input_tokens, usage.cache_in_input) == (1000, 800, True)


class _Store:
    def __init__(self) -> None:
        self.turn = {
            "turn_id": "turn-1", "conversation_id": "conversation-1", "user_id": "user-1", "provider": "anthropic",
            "model_id": "m", "user_message_id": "um-1", "assistant_message_id": "am-1",
        }
        self.usage: list[dict[str, object]] = []

    def load(self, turn_id: str) -> dict[str, object]:
        return self.turn

    def history_for_turn(self, turn):  # noqa: ANN001, ANN201
        return [{"role": "user", "content": "lorem ipsum " * 100}]  # long enough for 1000 input tokens to be plausible

    def lifecycle(self, turn, state, **payload) -> None: ...  # noqa: ANN001, ANN003
    def delta(self, turn, text) -> None: ...  # noqa: ANN001
    def finish(self, turn, *, failed: bool = False, code: str | None = None) -> None: ...  # noqa: ANN001

    def record_usage(self, turn, **kwargs) -> None:  # noqa: ANN001, ANN003
        self.usage.append(kwargs)


class _Provider:
    def __init__(self, usage: ProviderUsage) -> None:
        self._usage = usage

    def stream(self, request):  # noqa: ANN001, ANN201
        return iter([
            NormalizedStreamItem(kind=StreamKind.TEXT, sequence=1, text="ok"),
            NormalizedStreamItem(kind=StreamKind.USAGE, sequence=2, usage=self._usage),
            NormalizedStreamItem(kind=StreamKind.FINISH, sequence=3, finish_reason=FinishReason.STOP),
        ])


class _Toolset:
    def schemas(self):  # noqa: ANN201
        return []

    def is_read_only(self, name):  # noqa: ANN001, ANN201
        return True

    def argument_names(self, name):  # noqa: ANN001, ANN201
        return frozenset()


def _recorded(usage: ProviderUsage) -> dict[str, object]:
    from agentos.agentic.runtime import AgenticTurnRuntime

    store = _Store()
    result = AgenticTurnRuntime(store=store, provider=_Provider(usage), toolset=_Toolset()).run("turn-1")
    assert result.state == "completed"
    assert len(store.usage) == 1
    return store.usage[0]


def test_the_runtime_records_the_cache_part_of_the_input_for_the_openai_shape() -> None:
    recorded = _recorded(ProviderUsage(1000, 50, 1050, 800, measurement="CONFIRMED"))
    assert recorded["input_tokens"] == 1000
    assert recorded["cached_input_tokens"] == 800  # /goal counts 1000 - 800 = 200


def test_the_runtime_does_not_record_a_cache_to_subtract_for_the_anthropic_api() -> None:
    recorded = _recorded(ProviderUsage(200, 50, 250, 800, measurement="CONFIRMED", cache_in_input=False))
    assert recorded["input_tokens"] == 200
    assert "cached_input_tokens" not in recorded  # /goal counts the 200 as they are

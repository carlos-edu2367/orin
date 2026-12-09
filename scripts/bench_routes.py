"""Mede, ponta a ponta (FastAPI real + SQLite), as rotas GET que a UI chama ao abrir o app e uma conversa.

ATENÇÃO: este script sobe a aplicação completa, e a aplicação escreve (heartbeats, ``ensure_*``, contadores).
Por isso ele só aceita uma CÓPIA do banco (``VACUUM INTO``) e se recusa a abrir o banco vivo do usuário.

    .venv/Scripts/python.exe -c "import sqlite3; c=sqlite3.connect('file:C:/Users/User/AppData/Local/Orin/data/orin.db?mode=ro', uri=True); c.execute(\"VACUUM INTO 'C:/tmp/orin-perf/orin-copy.db'\")"
    .venv/Scripts/python.exe scripts/bench_routes.py --db C:/tmp/orin-perf/orin-copy.db

Saída: uma linha por rota (melhor de ``--repeat`` chamadas, pior caso entre as conversas amostradas), marcando as acima de
``--budget-ms`` (200 por padrão). Código de saída 1 se alguma rota passar do limite.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get("ORIN_BENCH_SRC") or str(ROOT / "src"))

LIVE_DB = (Path.home() / "AppData" / "Local" / "Orin" / "data" / "orin.db").resolve()
TEST_KEY = "wYIYy1yzr2r_LRw2P0FE8zpO6zRQmYtP6cn0FdOtBOA="

# Rotas sem parâmetro que a UI chama ao abrir o app (menu lateral, projetos, configurações, status).
STARTUP_ROUTES = (
    "/v1/instance",
    "/v1/capabilities",
    "/v1/auth/me",
    "/v1/auth/preferences",
    "/v1/onboarding/status",
    "/v1/conversations?limit=200",
    "/v1/projects",
    "/v1/projects/sidebar",
    "/v1/quota",
    "/v1/settings/effective",
    "/v1/settings/agents",
    "/v1/settings/keybindings",
    "/v1/settings/hooks",
    "/v1/settings/output-styles",
    "/v1/runtime/settings",
    "/v1/code-mode/settings",
    "/v1/installation/status",
    "/v1/installation/update/status",
    "/v1/skills",
    "/v1/skill-proposals",
    "/v1/custom-agents",
    "/v1/plugins",
    "/v1/plugins/commands",
    "/v1/mcp/servers",
    "/v1/schedules",
    "/v1/schedules/health",
    "/v1/pulses",
    "/v1/pulses/feed",
    "/v1/pulses/objectives",
    "/v1/memories",
    "/v1/memory/review",
    "/v1/memory/consolidate/status",
    "/v1/friend/persona",
    "/v1/friend/memories",
    "/v1/context/windows",
    "/v1/scene/characters",
    "/v1/providers/claude-cli/status",
    "/v1/providers/openai-codex/status",
    "/v1/providers/google-antigravity/status",
    "/v1/pipelines",
    "/v1/pipeline-runs",
    "/v1/integrations/discord",
    "/v1/activity",
)

# Rotas de uma conversa aberta (``{id}`` é trocado por conversas amostradas).
CONVERSATION_ROUTES = (
    "/v1/conversations/{id}?message_limit=50",
    "/v1/conversations/{id}/messages?limit=50",
    "/v1/conversations/{id}/turns?limit=20",
    "/v1/conversations/{id}/activities?limit=150",
    "/v1/conversations/{id}/goal",
    "/v1/conversations/{id}/context",
    "/v1/conversations/{id}/queue",
    "/v1/conversations/{id}/overview",
    "/v1/conversations/{id}/agent-runs",
    "/v1/conversations/{id}/tasks",
    "/v1/conversations/{id}/commands",
    "/v1/conversations/{id}/workspace-trust",
    "/v1/conversations/{id}/worktree",
    "/v1/conversations/{id}/file-history",
    "/v1/conversations/{id}/directories",
    "/v1/conversations/{id}/permission-grants",
    "/v1/conversations/{id}/workspace-files?q=main",
)


def _sample_conversations(db: Path, recent: int, biggest: int) -> list[tuple[str, str]]:
    raw = sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True)
    chosen: dict[str, str] = {}
    for cid, uid in raw.execute("select conversation_id, user_id from conversations order by updated_at desc limit ?", (recent,)):
        chosen[cid] = uid
    for cid, uid in raw.execute(
        """select e.conversation_id, c.user_id from conversation_activity_events e
           join conversations c on c.conversation_id = e.conversation_id
           group by e.conversation_id order by count(*) desc limit ?""",
        (biggest,),
    ):
        chosen.setdefault(cid, uid)
    raw.close()
    return list(chosen.items())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True, help="CÓPIA do banco (nunca o banco vivo)")
    parser.add_argument("--recent", type=int, default=4)
    parser.add_argument("--biggest", type=int, default=4)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--budget-ms", type=float, default=200.0)
    parser.add_argument("--only", default="", help="só rotas que contenham este texto")
    args = parser.parse_args()

    db = args.db.resolve()
    if db == LIVE_DB or not db.is_file():
        print(f"recusado: {db} é o banco vivo ou não existe; use uma cópia (VACUUM INTO).", file=sys.stderr)
        return 2

    home = Path(tempfile.mkdtemp(prefix="orin-bench-home-"))
    os.environ["ORIN_HOME"] = str(home)
    os.environ.setdefault("AGENTOS_PROVIDER_ENCRYPTION_KEY", TEST_KEY)
    os.environ["ORIN_MODE"] = "local"
    os.environ["DATABASE_URL"] = f"sqlite+pysqlite:///{db.as_posix()}"

    from fastapi.testclient import TestClient

    from agentos.api import create_app
    from agentos.bootstrap.production import compose_production_services
    from agentos.configuration.mode import RuntimeMode
    from agentos.installation import reset_cached_paths
    from agentos.persistence.sqlite import create_local_engine, sqlite_url

    reset_cached_paths()
    engine = create_local_engine(sqlite_url(db))
    services = compose_production_services(
        engine,
        localhost_trust_enabled=True,
        activity_cursor_secret="bench-cursor-secret-not-real-0123456789",
        mode=RuntimeMode.LOCAL,
    )
    app = create_app(services)
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), raise_server_exceptions=False)

    samples = _sample_conversations(db, args.recent, args.biggest)
    rows: list[tuple[float, str, str, int]] = []

    def measure(path: str) -> tuple[float, int]:
        best = 1e9
        status = 0
        for _ in range(max(1, args.repeat)):
            started = time.perf_counter()
            response = client.get(path)
            best = min(best, (time.perf_counter() - started) * 1000)
            status = response.status_code
        return best, status

    for path in STARTUP_ROUTES:
        if args.only and args.only not in path:
            continue
        ms, status = measure(path)
        rows.append((ms, "abertura do app", path, status))
    for template in CONVERSATION_ROUTES:
        if args.only and args.only not in template:
            continue
        timings: list[float] = []
        statuses: set[int] = set()
        for cid, _uid in samples:
            ms, status = measure(template.replace("{id}", cid))
            timings.append(ms)
            statuses.add(status)
        rows.append((max(timings), f"conversa (pior de {len(samples)}; mediana {statistics.median(timings):.0f} ms)", template, max(statuses)))

    rows.sort(reverse=True)
    over = 0
    for ms, kind, path, status in rows:
        flag = "ACIMA" if ms > args.budget_ms else "ok   "
        over += ms > args.budget_ms
        print(f"{ms:8.0f} ms  {flag}  [{status}]  {path}   ({kind})")
    print(f"\n{len(rows)} rotas, {over} acima de {args.budget_ms:.0f} ms")
    engine.dispose()
    return 1 if over else 0


if __name__ == "__main__":
    raise SystemExit(main())

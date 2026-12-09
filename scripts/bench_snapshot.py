"""Benchmark reproduzível do snapshot de conversas e da busca de arquivos do ``@``.

O banco é aberto SOMENTE LEITURA (URI ``mode=ro``): nenhuma escrita é possível, nem ANALYZE.
Para medir o efeito de ``ANALYZE``/migração, aponte ``--db`` para uma CÓPIA (``VACUUM INTO``).

Exemplos (a partir da raiz da worktree)::

    .venv/Scripts/python.exe scripts/bench_snapshot.py --db C:/Users/User/AppData/Local/Orin/data/orin.db \
        --recent 20 --biggest 20 --files-root . --files-query main --files-query chat

Para comparar com outro código, defina ``ORIN_BENCH_SRC=<pasta src>`` (ex.: ``git archive <rev> src``).

Saída: uma linha por conversa (tempo em ms), resumo (mediana, p95, máximo) e o veredito contra o
limite ``--budget-ms`` (200 ms por padrão). Código de saída 1 se algum limite for estourado.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# ORIN_BENCH_SRC aponta o benchmark para outra árvore de código (ex.: um ``git archive`` da base) para comparar.
sys.path.insert(0, os.environ.get("ORIN_BENCH_SRC") or str(ROOT / "src"))

from sqlalchemy import create_engine, event  # noqa: E402

from agentos import fast_json  # noqa: E402

DEFAULT_DB = Path.home() / "AppData" / "Local" / "Orin" / "data" / "orin.db"


def _ro_engine(db: Path):
    uri = f"file:{db.resolve().as_posix()}?mode=ro"
    engine = create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(uri, uri=True, timeout=30, check_same_thread=False),
        future=True,
        # Mesmos (de)serializadores JSON do engine de produção (``create_local_engine``).
        json_serializer=fast_json.dumps_str,
        json_deserializer=fast_json.loads,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(connection, _record) -> None:  # noqa: ANN001
        cursor = connection.cursor()
        try:
            # Mesmos PRAGMAs de leitura de ``create_local_engine`` (sem journal_mode, que escreve).
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA temp_store=MEMORY")
            cursor.execute("PRAGMA cache_size=-32768")
        finally:
            cursor.close()

    return engine


def _pick(raw: sqlite3.Connection, recent: int, biggest: int) -> list[tuple[str, str, str, str]]:
    """Dois grupos independentes (uma conversa pode aparecer nos dois, e é medida nos dois)."""
    picked: list[tuple[str, str, str, str]] = []
    for cid, uid in raw.execute(
        "select conversation_id, user_id from conversations order by updated_at desc limit ?", (recent,)
    ):
        picked.append(("recent", cid, uid, ""))
    if biggest:
        rows = raw.execute(
            """select e.conversation_id, c.user_id, count(*) n
               from conversation_activity_events e join conversations c on c.conversation_id = e.conversation_id
               group by e.conversation_id order by n desc limit ?""",
            (biggest,),
        ).fetchall()
        for cid, uid, n in rows:
            picked.append(("biggest", cid, uid, f"events={n}"))
    return picked


def _summary(label: str, values: list[float], budget_ms: float) -> bool:
    if not values:
        print(f"{label}: sem dados")
        return True
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]
    worst = ordered[-1]
    ok = worst <= budget_ms
    print(
        f"{label}: n={len(values)} mediana={statistics.median(values):.0f}ms p95={p95:.0f}ms "
        f"max={worst:.0f}ms limite={budget_ms:.0f}ms -> {'OK' if ok else 'ACIMA DO LIMITE'}"
    )
    return ok


def _bench_snapshots(args: argparse.Namespace) -> bool:
    from agentos.conversations.chat import ChatApplication, PostgresChatStore
    from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore

    engine = _ro_engine(args.db)
    raw = sqlite3.connect(f"file:{args.db.resolve().as_posix()}?mode=ro", uri=True)
    targets = _pick(raw, args.recent, args.biggest)
    store = PostgresChatStore(engine, PostgresAgenticActivityStore(engine, "bench-cursor-secret-not-real-0123456789"))
    app = ChatApplication(store)
    groups: dict[str, list[float]] = {"recent": [], "biggest": []}
    cold_groups: dict[str, list[float]] = {"recent": [], "biggest": []}
    for kind, cid, uid, extra in targets:
        times: list[float] = []
        status = "ok"
        for _ in range(max(1, args.repeat)):
            t0 = time.perf_counter()
            try:
                app.get(cid, uid, message_limit=args.message_limit)
            except Exception as exc:  # noqa: BLE001
                status = f"{type(exc).__name__}: {str(exc)[:100]}"
            times.append((time.perf_counter() - t0) * 1000)
        cold, best = times[0], min(times)
        print(f"[{kind:7s}] 1a={cold:6.0f}ms melhor={best:6.0f}ms  {cid}  {extra}  {status}")
        groups[kind].append(best)
        cold_groups[kind].append(cold)
    print()
    print("-- primeira chamada (cache do SO possivelmente frio; varia com o uso do app em paralelo) --")
    _summary(f"1a chamada, {args.recent} mais recentes", cold_groups["recent"], args.budget_ms)
    _summary(f"1a chamada, {args.biggest} com mais eventos", cold_groups["biggest"], args.budget_ms)
    print(f"-- melhor de {max(1, args.repeat)} chamadas (veredito) --")
    ok_recent = _summary(f"snapshot {args.recent} mais recentes", groups["recent"], args.budget_ms)
    ok_big = _summary(f"snapshot {args.biggest} com mais eventos", groups["biggest"], args.budget_ms)
    return ok_recent and ok_big


def _bench_files(args: argparse.Namespace) -> bool:
    from agentos.code_mode.mentions import list_workspace_files

    root = Path(args.files_root).resolve()
    queries = args.files_query or ["", "main", "chat", "snapshot", "test_"]
    values: list[float] = []
    for query in queries:
        for attempt in range(max(1, args.repeat)):
            t0 = time.perf_counter()
            items = list_workspace_files(root, query, limit=20)
            dt = (time.perf_counter() - t0) * 1000
            if attempt == 0:
                values.append(dt)
                print(f"[files  ] {dt:8.0f}ms  q={query!r:12s} {len(items)} itens  {items[:2]}")
    print()
    return _summary(f"busca @ em {root.name}", values, args.files_budget_ms)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="banco SQLite (aberto somente leitura)")
    parser.add_argument("--recent", type=int, default=20, help="N conversas mais recentes")
    parser.add_argument("--biggest", type=int, default=20, help="N conversas com mais eventos de atividade")
    parser.add_argument("--message-limit", type=int, default=50)
    parser.add_argument("--repeat", type=int, default=3, help="repetições por conversa (reporta a primeira e a melhor)")
    parser.add_argument("--budget-ms", type=float, default=200.0)
    parser.add_argument(
        "--scan-cap", type=int, default=0, help="sobrescreve MAX_INITIAL_SCAN_ROWS só nesta execução (experimento)"
    )
    parser.add_argument("--files-root", type=str, default="", help="raiz do workspace para medir a busca do @")
    parser.add_argument("--files-query", action="append", default=[], help="consulta (repetível)")
    parser.add_argument("--files-budget-ms", type=float, default=150.0)
    parser.add_argument("--skip-snapshots", action="store_true")
    args = parser.parse_args()

    ok = True
    if args.scan_cap > 0:
        from agentos.conversations import snapshot_queries

        snapshot_queries.MAX_INITIAL_SCAN_ROWS = args.scan_cap
    if not args.skip_snapshots:
        if not args.db.is_file():
            print(f"banco não encontrado: {args.db}", file=sys.stderr)
            return 2
        ok = _bench_snapshots(args) and ok
    if args.files_root:
        ok = _bench_files(args) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

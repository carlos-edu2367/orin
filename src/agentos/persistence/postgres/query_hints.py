"""Query-planner hints for the local SQLite runtime that keep the owner predicate intact.

Why this exists: ``conversation_activity_events`` has ~600k rows and two competing indexes for the
common ``user_id = ? AND conversation_id = ? ORDER BY id DESC`` read: ``(user_id, id)`` and
``(conversation_id, id)``. Without ``sqlite_stat1`` SQLite cannot know that ``user_id`` matches the
whole table (single local user) and picks ``(user_id, id)``, scanning every conversation's events
to find one conversation's rows (1 s+ per snapshot). The conversation id is the selective key.

``owner_eq`` keeps the ``user_id`` filter (so tenant isolation is unchanged: the row is still
rejected when the owner differs) but, on SQLite, writes the column as ``+user_id`` (unary plus), which
the planner never uses for an index lookup. The ``conversation_id`` index is then the only candidate.
On any other dialect it renders the plain column, so behavior there is identical to ``col == value``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.elements import ColumnElement, ColumnClause


class _NoIndex(ColumnElement):
    """A column reference the SQLite planner will not use as an index key."""

    inherit_cache = False
    __visit_name__ = "no_index_column"

    def __init__(self, column: ColumnClause[Any]) -> None:
        super().__init__()
        self.column = column
        self.type = column.type

    @property
    def _from_objects(self) -> list[Any]:  # type: ignore[override]
        return list(self.column._from_objects)


@compiles(_NoIndex)
def _compile_default(element: _NoIndex, compiler: Any, **kw: Any) -> str:
    return compiler.process(element.column, **kw)


@compiles(_NoIndex, "sqlite")
def _compile_sqlite(element: _NoIndex, compiler: Any, **kw: Any) -> str:
    return "+" + compiler.process(element.column, **kw)


def owner_eq(column: ColumnClause[Any], user_id: object) -> ColumnElement[bool]:
    """``column = :user_id`` that never drives index selection on SQLite (the filter itself stays)."""
    return _NoIndex(column) == user_id


__all__ = ["owner_eq"]

"""The shared record of who did what in a workspace."""
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from .models import Activity, User
from .realtime.hub import hub


def record(
    session: Session,
    workspace_id: str,
    actor_id: str | None,
    kind: str,
    summary: str,
    data: dict | None = None,
    announce: bool = True,
) -> Activity:
    """Append one entry and push it to everyone watching the workspace."""
    entry = Activity(
        workspace_id=workspace_id,
        actor_id=actor_id,
        kind=kind,
        summary=summary,
        data=data or {},
    )
    session.add(entry)
    session.flush()
    if announce:
        hub.publish(
            workspace_id,
            "activity.new",
            {
                "id": entry.id,
                "kind": kind,
                "summary": summary,
                "actor_id": actor_id,
                "data": data or {},
                "created_at": entry.created_at.isoformat(),
            },
        )
    return entry


def recent(session: Session, workspace_id: str, limit: int = 50) -> list[dict]:
    """The latest activity, with the actor's display name resolved."""
    rows = session.scalars(
        select(Activity)
        .where(Activity.workspace_id == workspace_id)
        .order_by(desc(Activity.id))
        .limit(max(1, min(limit, 200)))
    ).all()
    names = _actor_names(session, {row.actor_id for row in rows if row.actor_id})
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "summary": row.summary,
            "actor_id": row.actor_id,
            "actor_name": names.get(row.actor_id, "RITZZ"),
            "data": row.data or {},
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]


def _actor_names(session: Session, ids: set[str]) -> dict[str, str]:
    """Resolve user ids to names in one query."""
    if not ids:
        return {}
    rows = session.scalars(select(User).where(User.id.in_(ids))).all()
    return {row.id: row.name for row in rows}

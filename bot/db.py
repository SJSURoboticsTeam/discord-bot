"""Thin, synchronous Supabase data layer. Call from async code with asyncio.to_thread."""
from typing import Any, Optional

from supabase import Client, create_client

import config as C

_sb: Client = create_client(C.SUPABASE_URL, C.SUPABASE_SERVICE_KEY)


def _rows(resp) -> list[dict[str, Any]]:
    return resp.data or []


def _first(resp) -> Optional[dict[str, Any]]:
    rows = _rows(resp)
    return rows[0] if rows else None


# --- Structure ---------------------------------------------------------
def subsystems():
    return _rows(_sb.table("subsystems").select("*").order("sort_order").order("name").execute())


def projects():
    return _rows(_sb.table("projects").select("*").order("sort_order").order("name").execute())


def subsystem_members():
    return _rows(_sb.table("subsystem_members").select("*").execute())


def project_members():
    return _rows(_sb.table("project_members").select("*").execute())


def set_subsystem_role(subsystem_id: str, role_id: str):
    _sb.table("subsystems").update({"discord_role_id": role_id}).eq("id", subsystem_id).execute()


def add_subsystem_members(subsystem_id: str, member_ids: list[str]):
    if not member_ids:
        return
    rows = [{"subsystem_id": subsystem_id, "member_id": m} for m in member_ids]
    _sb.table("subsystem_members").upsert(
        rows, on_conflict="subsystem_id,member_id", ignore_duplicates=True
    ).execute()


# --- Members -----------------------------------------------------------
def members():
    return _rows(_sb.table("members").select("*").execute())


def get_member(discord_id: str):
    return _first(_sb.table("members").select("*").eq("discord_id", discord_id).limit(1).execute())


def upsert_members(rows: list[dict]):
    for i in range(0, len(rows), 200):
        _sb.table("members").upsert(rows[i : i + 200], on_conflict="discord_id").execute()


def mark_departed(present_ids: list[str]):
    """Flag members who are no longer in the server."""
    q = _sb.table("members").update({"in_guild": False}).eq("in_guild", True)
    if present_ids:
        q = q.not_.in_("discord_id", present_ids)
    q.execute()


def set_in_guild(discord_id: str, in_guild: bool):
    _sb.table("members").update({"in_guild": in_guild}).eq("discord_id", discord_id).execute()


def set_disciplines(discord_id: str, disciplines: list[str]):
    _sb.table("members").update({"disciplines": disciplines}).eq("discord_id", discord_id).execute()


# --- Check-ins ---------------------------------------------------------
def assignments(member_id: Optional[str] = None):
    q = _sb.table("checkin_assignments").select("*")
    if member_id:
        q = q.eq("member_id", member_id)
    return _rows(q.execute())


def cycle_by_due(due_iso: str):
    return _first(_sb.table("checkin_cycles").select("*").eq("due_at", due_iso).limit(1).execute())


def create_cycle(opens_iso: str, due_iso: str):
    return _first(
        _sb.table("checkin_cycles").insert({"opens_at": opens_iso, "due_at": due_iso}).execute()
    )


def latest_open_cycle(now_iso: str):
    """The most recent cycle that has opened — late submissions go here until the next one opens."""
    return _first(
        _sb.table("checkin_cycles")
        .select("*")
        .lte("opens_at", now_iso)
        .order("due_at", desc=True)
        .limit(1)
        .execute()
    )


def cycles_needing_summary(now_iso: str):
    return _rows(
        _sb.table("checkin_cycles")
        .select("*")
        .lte("due_at", now_iso)
        .is_("summarized_at", "null")
        .execute()
    )


def cycles_summary_requested():
    return _rows(_sb.table("checkin_cycles").select("*").eq("summary_requested", True).execute())


def update_cycle(cycle_id: str, fields: dict):
    _sb.table("checkin_cycles").update(fields).eq("id", cycle_id).execute()


def updates_for_cycle(cycle_id: str):
    return _rows(_sb.table("updates").select("*").eq("cycle_id", cycle_id).execute())


def _match(q, cycle_id, subsystem_id, project_id, member_id=None):
    q = q.eq("cycle_id", cycle_id).eq("subsystem_id", subsystem_id)
    if member_id is not None:
        q = q.eq("member_id", member_id)
    return q.eq("project_id", project_id) if project_id else q.is_("project_id", "null")


def find_update(cycle_id, member_id, subsystem_id, project_id):
    q = _sb.table("updates").select("*")
    return _first(_match(q, cycle_id, subsystem_id, project_id, member_id).limit(1).execute())


def save_update(row: dict):
    existing = find_update(row["cycle_id"], row["member_id"], row["subsystem_id"], row.get("project_id"))
    if existing:
        _sb.table("updates").update(row).eq("id", existing["id"]).execute()
    else:
        _sb.table("updates").insert(row).execute()


def save_summary(cycle_id, subsystem_id, project_id, summary: str, generated_by: str, generated_at: str):
    q = _sb.table("summaries").select("id")
    existing = _first(_match(q, cycle_id, subsystem_id, project_id).limit(1).execute())
    row = {
        "cycle_id": cycle_id,
        "subsystem_id": subsystem_id,
        "project_id": project_id,
        "summary": summary,
        "generated_by": generated_by,
        "generated_at": generated_at,
    }
    if existing:
        _sb.table("summaries").update(row).eq("id", existing["id"]).execute()
    else:
        _sb.table("summaries").insert(row).execute()

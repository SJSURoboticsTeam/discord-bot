"""Thin, synchronous SQLite data layer. Call from async code with asyncio.to_thread."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

import config as C

_SCHEMA = Path(__file__).with_name("schema.sql")
_BOOL_COLUMNS = {"is_lead", "is_admin", "in_guild", "summary_requested", "is_late"}


@contextmanager
def _connect():
    """A short-lived connection per call, so it is safe across to_thread workers.

    Commits on success, rolls back on error.
    """
    conn = sqlite3.connect(C.DATABASE_PATH, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("pragma foreign_keys = on")  # off by default; needed for cascades
        with conn:
            yield conn
    finally:
        conn.close()


def init():
    """Create the database from schema.sql if it doesn't exist yet."""
    Path(C.DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(C.DATABASE_PATH, timeout=30)
    try:
        conn.execute("pragma journal_mode = wal")  # readers don't block the writer
        if conn.execute("pragma user_version").fetchone()[0] == 0:
            conn.executescript(_SCHEMA.read_text(encoding="utf-8"))
    finally:
        conn.close()


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    """Turn stored integers and JSON back into bools and lists."""
    out = dict(row)
    for key in _BOOL_COLUMNS & out.keys():
        out[key] = bool(out[key])
    if "disciplines" in out:
        out["disciplines"] = json.loads(out["disciplines"])
    return out


def _rows(sql: str, params=()) -> list[dict[str, Any]]:
    with _connect() as conn:
        return [_decode(r) for r in conn.execute(sql, params).fetchall()]


def _first(sql: str, params=()) -> Optional[dict[str, Any]]:
    rows = _rows(sql, params)
    return rows[0] if rows else None


def _execute(sql: str, params=()):
    with _connect() as conn:
        conn.execute(sql, params)


# In the helpers below, table and column names are interpolated into the SQL. They must
# come from our own code or an allowlist (see api.py), never straight from user input.
def _insert(table: str, fields: dict) -> dict[str, Any]:
    return _first(
        f"insert into {table} ({', '.join(fields)}) "
        f"values ({', '.join(':' + c for c in fields)}) returning *",
        fields,
    )


def _update(table: str, row_id: str, fields: dict) -> Optional[dict[str, Any]]:
    """Returns the updated row, or None if there is no row with that id."""
    return _first(
        f"update {table} set {', '.join(f'{c} = :{c}' for c in fields)} "
        "where id = :row_id returning *",
        {**fields, "row_id": row_id},
    )


def _delete(table: str, row_id: str) -> bool:
    return _first(f"delete from {table} where id = ? returning id", (row_id,)) is not None


def _upsert(table: str, rows: list[dict], conflict: str):
    """Insert rows; on conflict, overwrite only the columns that row supplies."""
    with _connect() as conn:
        for row in rows:
            cols = list(row)
            conn.execute(
                f"insert into {table} ({', '.join(cols)}) "
                f"values ({', '.join(':' + c for c in cols)}) "
                f"on conflict ({conflict}) do update set "
                f"{', '.join(f'{c} = excluded.{c}' for c in cols)}",
                row,
            )


init()


# --- Structure ---------------------------------------------------------
def subsystems():
    return _rows("select * from subsystems order by sort_order, name")


def projects():
    return _rows("select * from projects order by sort_order, name")


def subsystem_members():
    return _rows("select * from subsystem_members")


def project_members():
    return _rows("select * from project_members")


def create_subsystem(fields: dict):
    return _insert("subsystems", fields)


def update_subsystem(subsystem_id: str, fields: dict):
    return _update("subsystems", subsystem_id, fields)


def delete_subsystem(subsystem_id: str):
    return _delete("subsystems", subsystem_id)


def create_project(fields: dict):
    return _insert("projects", fields)


def update_project(project_id: str, fields: dict):
    return _update("projects", project_id, fields)


def delete_project(project_id: str):
    return _delete("projects", project_id)


def set_subsystem_role(subsystem_id: str, role_id: str):
    _update("subsystems", subsystem_id, {"discord_role_id": role_id})


def add_subsystem_members(subsystem_id: str, member_ids: list[str]):
    with _connect() as conn:
        conn.executemany(
            "insert into subsystem_members (subsystem_id, member_id) values (?, ?) "
            "on conflict (subsystem_id, member_id) do nothing",
            [(subsystem_id, m) for m in member_ids],
        )


def remove_subsystem_member(subsystem_id: str, member_id: str):
    _execute(
        "delete from subsystem_members where subsystem_id = ? and member_id = ?",
        (subsystem_id, member_id),
    )


def add_project_member(project_id: str, member_id: str):
    _execute(
        "insert into project_members (project_id, member_id) values (?, ?) "
        "on conflict (project_id, member_id) do nothing",
        (project_id, member_id),
    )


def remove_project_member(project_id: str, member_id: str):
    _execute(
        "delete from project_members where project_id = ? and member_id = ?",
        (project_id, member_id),
    )


# --- Members -----------------------------------------------------------
def members():
    return _rows("select * from members")


def get_member(discord_id: str):
    return _first("select * from members where discord_id = ?", (discord_id,))


def upsert_members(rows: list[dict]):
    _upsert("members", rows, "discord_id")


def mark_departed(present_ids: list[str]):
    """Flag members who are no longer in the server."""
    # json_each passes the whole list as one parameter, so server size doesn't matter.
    _execute(
        "update members set in_guild = 0 "
        "where in_guild = 1 and discord_id not in (select value from json_each(?))",
        (json.dumps(present_ids),),
    )


def set_in_guild(discord_id: str, in_guild: bool):
    _execute("update members set in_guild = ? where discord_id = ?", (in_guild, discord_id))


def set_disciplines(discord_id: str, disciplines: list[str]):
    _execute(
        "update members set disciplines = ? where discord_id = ?",
        (json.dumps(disciplines), discord_id),
    )


# --- Check-ins ---------------------------------------------------------
def assignments(member_id: Optional[str] = None):
    if member_id:
        return _rows("select * from checkin_assignments where member_id = ?", (member_id,))
    return _rows("select * from checkin_assignments")


def cycle_by_due(due_iso: str):
    return _first("select * from checkin_cycles where due_at = ?", (due_iso,))


def create_cycle(opens_iso: str, due_iso: str):
    return _first(
        "insert into checkin_cycles (opens_at, due_at) values (?, ?) returning *",
        (opens_iso, due_iso),
    )


def latest_open_cycle(now_iso: str):
    """The most recent cycle that has opened — late submissions go here until the next one opens."""
    return _first(
        "select * from checkin_cycles where opens_at <= ? order by due_at desc limit 1",
        (now_iso,),
    )


def cycles_needing_summary(now_iso: str):
    return _rows(
        "select * from checkin_cycles where due_at <= ? and summarized_at is null", (now_iso,)
    )


def cycles_summary_requested():
    return _rows("select * from checkin_cycles where summary_requested = 1")


def recent_cycles(limit: int = 30):
    return _rows("select * from checkin_cycles order by due_at desc limit ?", (limit,))


def update_cycle(cycle_id: str, fields: dict):
    return _update("checkin_cycles", cycle_id, fields)


def updates_for_cycle(cycle_id: str):
    return _rows("select * from updates where cycle_id = ? order by submitted_at", (cycle_id,))


def summaries_for_cycle(cycle_id: str):
    return _rows("select * from summaries where cycle_id = ?", (cycle_id,))


def find_update(cycle_id, member_id, subsystem_id, project_id):
    # "is" matches a null project_id as well as a real one.
    return _first(
        "select * from updates "
        "where cycle_id = ? and member_id = ? and subsystem_id = ? and project_id is ?",
        (cycle_id, member_id, subsystem_id, project_id),
    )


def save_update(row: dict):
    _upsert("updates", [row], "cycle_id, member_id, subsystem_id, ifnull(project_id, '')")


def save_summary(cycle_id, subsystem_id, project_id, summary: str, generated_by: str, generated_at: str):
    row = {
        "cycle_id": cycle_id,
        "subsystem_id": subsystem_id,
        "project_id": project_id,
        "summary": summary,
        "generated_by": generated_by,
        "generated_at": generated_at,
    }
    _upsert("summaries", [row], "cycle_id, subsystem_id, ifnull(project_id, '')")

"""Team Tracker Discord bot.

* Syncs server members (and lead/admin status) into the SQLite database.
* Keeps a Discord role per subsystem in sync with the assignments in the database.
* Friday noon: DMs everyone a check-in (Discord form or chat conversation).
* Saturday 8 AM: reminds anyone who hasn't finished.
* Saturday 11 AM: closes the week and writes per-project + per-subsystem summaries.
"""
import asyncio
import calendar
import logging
import time as _time
from collections import defaultdict
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import tasks

import api
import config as C
import db
from schedule import fmt_due, fmt_short, iso, parse, slot_before, upcoming_due
from summarize import summarize

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tracker")

GUILD = discord.Object(id=C.GUILD_ID)
BRAND = discord.Color.from_rgb(0, 85, 162)
MENTIONS = discord.AllowedMentions(users=True, roles=False, everyone=False)
STOP_WORDS = {"none", "no", "nope", "n/a", "na", "-", "nothing"}
CHAT_TRIGGERS = {"checkin", "check in", "check-in", "update", "/checkin"}


def run(fn, *args, **kwargs):
    """Run a blocking database call off the event loop."""
    return asyncio.to_thread(fn, *args, **kwargs)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


# =====================================================================
# Catalog of subsystems/projects (cached briefly)
# =====================================================================
class Catalog:
    def __init__(self, subs: list[dict], projs: list[dict]):
        self.subs = {s["id"]: s for s in subs}
        self.projs = {p["id"]: p for p in projs}

    def resolve(self, kind: str, ident: str):
        if kind == "p":
            p = self.projs.get(ident)
            return (p["subsystem_id"], p["id"]) if p else (None, None)
        return (ident, None) if ident in self.subs else (None, None)

    def project_name(self, sid, pid) -> str:
        return self.projs.get(pid, {}).get("name", "Unknown project") if pid else "General"

    def label(self, sid, pid) -> str:
        sub = self.subs.get(sid, {}).get("name", "Unknown")
        return f"{sub} › {self.project_name(sid, pid)}" if pid else f"{sub} (general)"


_catalog: Catalog | None = None
_catalog_at = 0.0


async def load_catalog(force: bool = False) -> Catalog:
    global _catalog, _catalog_at
    if force or _catalog is None or _time.monotonic() - _catalog_at > 60:
        subs, projs = await asyncio.gather(run(db.subsystems), run(db.projects))
        _catalog, _catalog_at = Catalog(subs, projs), _time.monotonic()
    return _catalog


def key_of(a: dict):
    return ("p", a["project_id"]) if a.get("project_id") else ("s", a["subsystem_id"])


def triple(a: dict):
    return (a["member_id"], a["subsystem_id"], a.get("project_id"))


# =====================================================================
# Member helpers
# =====================================================================
def _role_flags(m: discord.Member):
    names = [r.name.lower() for r in m.roles]
    is_admin = m.guild_permissions.administrator or any(t in n for n in names for t in C.ADMIN_ROLE_TERMS)
    is_lead = any(t in n for n in names for t in C.LEAD_ROLE_TERMS)
    return is_lead, is_admin


def member_row(m: discord.Member) -> dict:
    is_lead, is_admin = _role_flags(m)
    return {
        "discord_id": str(m.id),
        "username": m.name,
        "display_name": m.display_name,
        "avatar_url": m.display_avatar.url,
        "is_lead": is_lead,
        "is_admin": is_admin,
        "in_guild": True,
        "updated_at": iso(utcnow()),
    }


def can_lead(user) -> bool:
    if not isinstance(user, discord.Member):
        guild = bot.get_guild(C.GUILD_ID)
        user = guild.get_member(user.id) if guild else None
    if user is None:
        return False
    is_lead, is_admin = _role_flags(user)
    return is_lead or is_admin


def can_admin(user) -> bool:
    return isinstance(user, discord.Member) and _role_flags(user)[1]


async def ensure_member(user: discord.abc.User):
    """Make sure a members row exists before writing an update that references it."""
    if await run(db.get_member, str(user.id)):
        return
    guild = bot.get_guild(C.GUILD_ID)
    m = guild.get_member(user.id) if guild else None
    row = member_row(m) if m else {
        "discord_id": str(user.id), "username": user.name,
        "display_name": getattr(user, "display_name", user.name),
        "avatar_url": user.display_avatar.url, "in_guild": True,
    }
    await run(db.upsert_members, [row])


# =====================================================================
# Check-in UI: embed, buttons, form (modal), chat conversation
# =====================================================================
def checkin_embed(cycle, items, catalog: Catalog, done=frozenset(), reminder=False) -> discord.Embed:
    due = parse(cycle["due_at"])
    e = discord.Embed(
        title=f"📅 Due {fmt_due(due, C.TZ)}",
        color=discord.Color.orange() if reminder else BRAND,
    )
    intro = (
        "⏰ **Reminder:** you still have check-ins to submit before the deadline.\n\n"
        if reminder else "👋 It's weekly check-in time!\n\n"
    )
    e.description = intro + (
        "Submit one update per project. Each update covers:\n"
        "• **Progress**\n• **Blockers / conflicts / dependencies**\n• **Next steps**"
    )
    lines = [
        ("✅ " if triple(a) in done else "▫️ ") + catalog.label(a["subsystem_id"], a.get("project_id"))
        for a in items
    ]
    e.add_field(name="Your projects", value=clip("\n".join(lines) or "—", 1024), inline=False)
    if C.DASHBOARD_URL:
        e.add_field(name="Dashboard", value=C.DASHBOARD_URL, inline=False)
    e.set_footer(text="Tap a button to fill out a form, or answer in chat. "
                      "You can edit an update until the next check-in opens.")
    return e


class FormButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"ci:form:(?P<kind>[ps]):(?P<ident>[0-9a-fA-F-]{36})",
):
    """Persistent button that opens the check-in form for one project (survives restarts)."""

    def __init__(self, kind: str, ident: str, label: str = "Fill out check-in", done: bool = False):
        super().__init__(discord.ui.Button(
            label=clip(label, 80),
            style=discord.ButtonStyle.secondary if done else discord.ButtonStyle.primary,
            custom_id=f"ci:form:{kind}:{ident}",
        ))
        self.kind, self.ident = kind, ident

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["kind"], match["ident"], label=item.label or "Fill out check-in")

    async def callback(self, interaction: discord.Interaction):
        await open_form(interaction, self.kind, self.ident)


class ChatButton(discord.ui.DynamicItem[discord.ui.Button], template=r"ci:chat"):
    def __init__(self):
        super().__init__(discord.ui.Button(
            label="💬 Answer in chat instead", style=discord.ButtonStyle.secondary, custom_id="ci:chat",
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_message("Sure — I'll ask you in DMs. 👇", ephemeral=True)
        asyncio.create_task(chat_checkin(interaction.user))


def checkin_view(items, catalog: Catalog, done=frozenset()) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for a in items[:24]:
        kind, ident = key_of(a)
        is_done = triple(a) in done
        label = ("✅ " if is_done else "📝 ") + catalog.label(a["subsystem_id"], a.get("project_id"))
        view.add_item(FormButton(kind, ident, label, done=is_done))
    view.add_item(ChatButton())
    return view


class CheckinModal(discord.ui.Modal):
    def __init__(self, cycle: dict, sid: str, pid: str | None, label: str, existing: dict | None):
        super().__init__(title=clip(f"Check-in: {label}", 45), timeout=1800)
        self.cycle, self.sid, self.pid, self.label = cycle, sid, pid, label
        due = parse(cycle["due_at"])
        ex = existing or {}
        self.progress = discord.ui.TextInput(
            label=clip(f"Progress · due {fmt_short(due, C.TZ)}", 45),
            style=discord.TextStyle.paragraph, max_length=2000, required=True,
            placeholder=clip(f"What did you get done this week? Due {fmt_due(due, C.TZ)}.", 100),
            default=ex.get("progress"),
        )
        self.blockers = discord.ui.TextInput(
            label="Blockers / conflicts / dependencies",
            style=discord.TextStyle.paragraph, max_length=1500, required=False,
            placeholder="What's stopping you, any conflicts, or who are you waiting on? Blank if none.",
            default=ex.get("blockers"),
        )
        self.next_steps = discord.ui.TextInput(
            label="Next steps",
            style=discord.TextStyle.paragraph, max_length=1500, required=True,
            placeholder="What will you work on next?",
            default=ex.get("next_steps"),
        )
        for item in (self.progress, self.blockers, self.next_steps):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        late = utcnow() > parse(self.cycle["due_at"])
        row = {
            "cycle_id": self.cycle["id"],
            "member_id": str(interaction.user.id),
            "subsystem_id": self.sid,
            "project_id": self.pid,
            "progress": self.progress.value.strip(),
            "blockers": (self.blockers.value or "").strip() or None,
            "next_steps": self.next_steps.value.strip(),
            "is_late": late,
            "submitted_at": iso(utcnow()),
        }
        try:
            await ensure_member(interaction.user)
            await run(db.save_update, row)
        except Exception:
            log.exception("Saving update failed")
            await interaction.followup.send("⚠️ Couldn't save that — please try again in a minute.", ephemeral=True)
            return
        note = " (after the deadline, so it's marked late)" if late else ""
        await interaction.followup.send(f"✅ Saved your update for **{self.label}**{note}.", ephemeral=True)


async def open_form(interaction: discord.Interaction, kind: str, ident: str):
    cycle, catalog = await asyncio.gather(run(db.latest_open_cycle, iso(utcnow())), load_catalog())
    if not cycle:
        await interaction.response.send_message("There's no check-in open right now.", ephemeral=True)
        return
    sid, pid = catalog.resolve(kind, ident)
    if not sid:
        await interaction.response.send_message(
            "That project no longer exists — use `/checkin` to see your current list.", ephemeral=True)
        return
    existing = await run(db.find_update, cycle["id"], str(interaction.user.id), sid, pid)
    await interaction.response.send_modal(CheckinModal(cycle, sid, pid, catalog.label(sid, pid), existing))


_active_chats: set[int] = set()


async def chat_checkin(user: discord.abc.User):
    """Walk a member through their check-in as a DM conversation."""
    if user.id in _active_chats:
        return
    _active_chats.add(user.id)
    dm = await user.create_dm()
    try:
        cycle = await run(db.latest_open_cycle, iso(utcnow()))
        if not cycle:
            await dm.send("There's no check-in open right now.")
            return
        catalog = await load_catalog()
        items, updates = await asyncio.gather(
            run(db.assignments, str(user.id)), run(db.updates_for_cycle, cycle["id"]))
        done = {(u["member_id"], u["subsystem_id"], u.get("project_id")) for u in updates}
        pending = [a for a in items if triple(a) not in done]
        if not items:
            await dm.send("You're not assigned to any in-progress project yet — ask a lead to add you.")
            return
        if not pending:
            await dm.send("You're all caught up ✅ To edit an update, use the buttons or `/checkin`.")
            return

        due = parse(cycle["due_at"])
        await dm.send(
            f"📅 **Due {fmt_due(due, C.TZ)}**\n"
            f"Let's do your check-in here — {len(pending)} project(s). Reply to each question.\n"
            "Type `skip` to skip a project or `cancel` to stop."
        )

        async def ask(question: str, optional: bool = False) -> str | None:
            await dm.send(question)
            while True:
                msg = await bot.wait_for(
                    "message", timeout=900,
                    check=lambda m: m.author.id == user.id and m.channel.id == dm.id,
                )
                text = msg.content.strip()
                low = text.lower()
                if low in ("cancel", "skip"):
                    return low.upper()
                if optional and low in STOP_WORDS:
                    return ""
                if text:
                    return text[:2000]
                await dm.send("Please reply with some text (or `skip` / `cancel`).")

        for a in pending:
            label = catalog.label(a["subsystem_id"], a.get("project_id"))
            answers = {}
            for field, question, optional in (
                ("progress", f"**{label}** — what progress did you make this week?", False),
                ("blockers", "Any **blockers, conflicts, or dependencies**? (reply `none` if not)", True),
                ("next_steps", "What are your **next steps**?", False),
            ):
                reply = await ask(question, optional)
                if reply == "CANCEL":
                    await dm.send("Cancelled. Say `checkin` any time to pick up where you left off.")
                    return
                if reply == "SKIP":
                    answers = None
                    break
                answers[field] = reply
            if answers is None:
                await dm.send(f"Skipped **{label}**.")
                continue
            await ensure_member(user)
            await run(db.save_update, {
                "cycle_id": cycle["id"], "member_id": str(user.id),
                "subsystem_id": a["subsystem_id"], "project_id": a.get("project_id"),
                "progress": answers["progress"], "blockers": answers["blockers"] or None,
                "next_steps": answers["next_steps"], "is_late": utcnow() > due,
                "submitted_at": iso(utcnow()),
            })
            await dm.send(f"✅ Saved **{label}**.")
        await dm.send("All done — thanks! 🚀")
    except asyncio.TimeoutError:
        await dm.send("I didn't hear back, so I paused. Say `checkin` any time to continue.")
    except Exception:
        log.exception("Chat check-in failed")
        await dm.send("⚠️ Something went wrong saving your check-in. Please try the form buttons instead.")
    finally:
        _active_chats.discard(user.id)


# =====================================================================
# Pings, reminders, summaries
# =====================================================================
async def collect(cycle):
    catalog, assigns, updates = await asyncio.gather(
        load_catalog(force=True), run(db.assignments), run(db.updates_for_cycle, cycle["id"]))
    done = {(u["member_id"], u["subsystem_id"], u.get("project_id")) for u in updates}
    return catalog, assigns, updates, done


async def announce(text: str):
    if not C.ANNOUNCE_CHANNEL_ID:
        return
    channel = bot.get_channel(C.ANNOUNCE_CHANNEL_ID)
    if channel is None:
        try:
            channel = await bot.fetch_channel(C.ANNOUNCE_CHANNEL_ID)
        except discord.HTTPException:
            log.warning("Announce channel %s not found", C.ANNOUNCE_CHANNEL_ID)
            return
    await channel.send(clip(text, 2000), allowed_mentions=MENTIONS)


async def dm_checkins(cycle, *, only_missing: bool, reminder: bool):
    catalog, assigns, _, done = await collect(cycle)
    by_member = defaultdict(list)
    for a in assigns:
        if only_missing and triple(a) in done:
            continue
        by_member[a["member_id"]].append(a)

    guild = bot.get_guild(C.GUILD_ID)
    sent, failed = 0, []
    for mid, items in by_member.items():
        member = guild.get_member(int(mid)) if guild else None
        if member is None:
            failed.append(mid)
            continue
        try:
            await member.send(
                embed=checkin_embed(cycle, items, catalog, done, reminder),
                view=checkin_view(items, catalog, done),
            )
            sent += 1
        except discord.HTTPException:
            failed.append(mid)
        await asyncio.sleep(0.4)  # stay well under Discord rate limits
    return sent, failed


async def ping_cycle(cycle, *, reminder: bool):
    sent, failed = await dm_checkins(cycle, only_missing=reminder, reminder=reminder)
    field = "reminded_at" if reminder else "pinged_at"
    await run(db.update_cycle, cycle["id"], {field: iso(utcnow())})
    kind = "Reminders" if reminder else "Check-ins"
    msg = f"📬 {kind} sent to {sent} member(s) — due {fmt_due(parse(cycle['due_at']), C.TZ)}."
    if failed:
        msg += "\n⚠️ Couldn't DM (DMs closed?): " + " ".join(f"<@{m}>" for m in failed)
    log.info(msg)
    await announce(msg)
    return sent, failed


async def missing_report(cycle):
    catalog, assigns, _, done = await collect(cycle)
    missing = defaultdict(list)
    for a in assigns:
        if triple(a) not in done:
            missing[a["member_id"]].append(catalog.label(a["subsystem_id"], a.get("project_id")))
    submitted = sum(1 for a in assigns if triple(a) in done)
    return missing, submitted, len(assigns)


async def generate_summaries(cycle, *, final: bool):
    catalog, assigns, updates, done = await collect(cycle)
    names = {
        m["discord_id"]: m.get("display_name") or m.get("username") or m["discord_id"]
        for m in await run(db.members)
    }
    exp_proj, exp_sub = defaultdict(int), defaultdict(int)
    for a in assigns:
        exp_proj[(a["subsystem_id"], a.get("project_id"))] += 1
        exp_sub[a["subsystem_id"]] += 1

    by_proj, by_sub = defaultdict(list), defaultdict(list)
    for u in updates:
        sid, pid = u["subsystem_id"], u.get("project_id")
        entry = {
            "name": names.get(u["member_id"], u["member_id"]),
            "progress": u["progress"], "blockers": u.get("blockers"),
            "next_steps": u.get("next_steps"), "late": u.get("is_late"),
        }
        if pid:
            by_proj[(sid, pid)].append(entry)
        by_sub[sid].append({**entry, "name": f"{entry['name']} ({catalog.project_name(sid, pid)})"})

    stamp = iso(utcnow())
    project_keys = set(by_proj) | {k for k in exp_proj if k[1]}
    for sid, pid in project_keys:
        if sid not in catalog.subs:
            continue
        text, by = await summarize(catalog.label(sid, pid), by_proj.get((sid, pid), []), exp_proj.get((sid, pid), 0))
        await run(db.save_summary, cycle["id"], sid, pid, text, by, stamp)
    for sid in set(by_sub) | set(exp_sub):
        if sid not in catalog.subs:
            continue
        text, by = await summarize(catalog.subs[sid]["name"], by_sub.get(sid, []), exp_sub.get(sid, 0))
        await run(db.save_summary, cycle["id"], sid, None, text, by, stamp)

    fields = {"summary_requested": False}
    if final:
        fields["summarized_at"] = stamp
    await run(db.update_cycle, cycle["id"], fields)

    submitted = sum(1 for a in assigns if triple(a) in done)
    if final:
        msg = (f"📊 Check-in for the week due {fmt_due(parse(cycle['due_at']), C.TZ)} is closed: "
               f"{submitted}/{len(assigns)} submitted.")
        if C.DASHBOARD_URL:
            msg += f" Summaries: {C.DASHBOARD_URL}"
        await announce(msg)
    return submitted, len(assigns)


@tasks.loop(seconds=60)
async def scheduler():
    try:
        now = datetime.now(C.TZ)
        due = upcoming_due(now, C.DUE_DAY, C.DUE_TIME, C.TZ)
        ping_at = slot_before(due, C.PING_DAY, C.PING_TIME, C.TZ)
        remind_at = slot_before(due, C.REMINDER_DAY, C.REMINDER_TIME, C.TZ)

        if now >= ping_at:
            cycle = await run(db.cycle_by_due, iso(due))
            if cycle is None:
                cycle = await run(db.create_cycle, iso(ping_at), iso(due))
            if not cycle.get("pinged_at"):
                await ping_cycle(cycle, reminder=False)
            elif (remind_at > ping_at and now >= remind_at and not cycle.get("reminded_at")
                  and parse(cycle["pinged_at"]) < remind_at):  # don't remind right after a late first ping
                await ping_cycle(cycle, reminder=True)

        for cycle in await run(db.cycles_needing_summary, iso(now)):
            await generate_summaries(cycle, final=True)
        for cycle in await run(db.cycles_summary_requested):
            await generate_summaries(cycle, final=False)
    except Exception:
        log.exception("Scheduler tick failed")


@scheduler.before_loop
async def _wait_scheduler():
    await bot.wait_until_ready()


# =====================================================================
# Member + subsystem role sync
# =====================================================================
_sync_lock = asyncio.Lock()


async def sync_members(guild: discord.Guild) -> int:
    rows = [member_row(m) for m in guild.members if not m.bot]
    await run(db.upsert_members, rows)
    await run(db.mark_departed, [r["discord_id"] for r in rows])
    return len(rows)


async def sync_roles(guild: discord.Guild) -> int:
    subs, projs, sub_members, proj_members = await asyncio.gather(
        run(db.subsystems), run(db.projects), run(db.subsystem_members), run(db.project_members))

    role_for: dict[str, discord.Role] = {}
    for s in subs:
        role = guild.get_role(int(s["discord_role_id"])) if s.get("discord_role_id") else None
        adopted = False
        if role is None:
            role = discord.utils.find(lambda r, n=s["name"].lower(): r.name.lower() == n, guild.roles)
            adopted = role is not None
        if role is None:
            try:
                role = await guild.create_role(name=s["name"], mentionable=True,
                                               reason="Team tracker: subsystem role")
            except discord.Forbidden:
                log.warning("Missing Manage Roles permission — can't create role %s", s["name"])
                continue
        elif role.name != s["name"]:
            try:
                await role.edit(name=s["name"], reason="Team tracker: subsystem renamed")
            except discord.Forbidden:
                log.warning("Can't rename role %s (is the bot's role above it?)", role.name)
        if str(role.id) != (s.get("discord_role_id") or ""):
            await run(db.set_subsystem_role, s["id"], str(role.id))
            if adopted:
                # First time linking an existing role: import its current holders so they
                # aren't stripped of it. The dashboard is the source of truth from here on.
                holders = [str(m.id) for m in role.members if not m.bot]
                await run(db.add_subsystem_members, s["id"], holders)
                for h in holders:
                    sub_members.append({"subsystem_id": s["id"], "member_id": h})
        role_for[s["id"]] = role

    proj_info = {p["id"]: (p["subsystem_id"], p["status"]) for p in projs}
    desired = defaultdict(set)
    for r in sub_members:
        desired[r["member_id"]].add(r["subsystem_id"])
    for r in proj_members:
        sid, status = proj_info.get(r["project_id"], (None, None))
        if sid and status != "completed":
            desired[r["member_id"]].add(sid)

    managed = {r.id: r for r in role_for.values()}
    changes = 0
    for m in guild.members:
        if m.bot:
            continue
        want = {role_for[s].id for s in desired.get(str(m.id), ()) if s in role_for}
        have = {r.id for r in m.roles if r.id in managed}
        add = [managed[i] for i in want - have]
        remove = [managed[i] for i in have - want] if C.REMOVE_UNASSIGNED_ROLES else []
        try:
            if add:
                await m.add_roles(*add, reason="Team tracker: assigned on dashboard")
            if remove:
                await m.remove_roles(*remove, reason="Team tracker: unassigned on dashboard")
            changes += len(add) + len(remove)
        except discord.Forbidden:
            log.warning("Can't change roles for %s — move the bot's role above the subsystem roles", m)
    return changes


async def full_sync():
    guild = bot.get_guild(C.GUILD_ID)
    if guild is None:
        log.warning("Bot is not in guild %s", C.GUILD_ID)
        return 0, 0
    async with _sync_lock:
        n = await sync_members(guild)
        changes = await sync_roles(guild)
    await load_catalog(force=True)
    return n, changes


@tasks.loop(seconds=C.ROLE_SYNC_SECONDS)
async def role_sync():
    try:
        n, changes = await full_sync()
        if changes:
            log.info("Synced %d members, %d role change(s)", n, changes)
    except Exception:
        log.exception("Role sync failed")


@role_sync.before_loop
async def _wait_role_sync():
    await bot.wait_until_ready()


# =====================================================================
# Client, events, slash commands
# =====================================================================
class TrackerBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True  # privileged: enable "Server Members Intent" in the dev portal
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.api_runner = None

    async def setup_hook(self):
        if C.API_ENABLED:
            self.api_runner = await api.start()
        else:
            log.warning("Dashboard API is off — set DISCORD_CLIENT_ID to turn it on")
        self.add_dynamic_items(FormButton, ChatButton)
        await self.tree.sync(guild=GUILD)
        scheduler.start()
        role_sync.start()

    async def close(self):
        if self.api_runner:
            await self.api_runner.cleanup()
        await super().close()


bot = TrackerBot()


@bot.event
async def on_ready():
    log.info("Logged in as %s (%s)", bot.user, bot.user.id)


@bot.event
async def on_member_join(member: discord.Member):
    if member.guild.id == C.GUILD_ID and not member.bot:
        await run(db.upsert_members, [member_row(member)])


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if after.guild.id != C.GUILD_ID or after.bot:
        return
    if before.roles != after.roles or before.display_name != after.display_name:
        await run(db.upsert_members, [member_row(after)])


@bot.event
async def on_member_remove(member: discord.Member):
    if member.guild.id == C.GUILD_ID:
        await run(db.set_in_guild, str(member.id), False)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.guild is not None:
        return
    if message.author.id in _active_chats:
        return  # an ongoing chat check-in is consuming these messages
    if message.content.strip().lower() in CHAT_TRIGGERS:
        asyncio.create_task(chat_checkin(message.author))


def _schedule_text() -> str:
    return (f"Check-ins go out {calendar.day_name[C.PING_DAY]} at {C.PING_TIME:%H:%M} and are due "
            f"{calendar.day_name[C.DUE_DAY]} at {C.DUE_TIME:%H:%M}.")


@bot.tree.command(name="checkin", description="Fill out (or edit) your weekly check-in", guild=GUILD)
async def checkin_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    cycle = await run(db.latest_open_cycle, iso(utcnow()))
    if not cycle:
        await interaction.followup.send(f"No check-in is open right now. {_schedule_text()}", ephemeral=True)
        return
    catalog = await load_catalog()
    items, updates = await asyncio.gather(
        run(db.assignments, str(interaction.user.id)), run(db.updates_for_cycle, cycle["id"]))
    if not items:
        await interaction.followup.send(
            "You're not assigned to any in-progress project yet — ask a lead to add you on the dashboard.",
            ephemeral=True)
        return
    done = {(u["member_id"], u["subsystem_id"], u.get("project_id")) for u in updates}
    await interaction.followup.send(
        embed=checkin_embed(cycle, items, catalog, done), view=checkin_view(items, catalog, done), ephemeral=True)


class DisciplineSelect(discord.ui.Select):
    def __init__(self, current: list[str]):
        options = [discord.SelectOption(label=v, value=k, default=k in current) for k, v in C.DISCIPLINES.items()]
        super().__init__(placeholder="Choose your disciplines", min_values=0,
                         max_values=len(options), options=options)

    async def callback(self, interaction: discord.Interaction):
        await ensure_member(interaction.user)
        await run(db.set_disciplines, str(interaction.user.id), list(self.values))
        chosen = ", ".join(C.DISCIPLINES[v] for v in self.values) or "none"
        await interaction.response.send_message(f"Saved your disciplines: **{chosen}**", ephemeral=True)


@bot.tree.command(name="disciplines", description="Set your disciplines (mechanical, firmware, …)", guild=GUILD)
async def disciplines_cmd(interaction: discord.Interaction):
    me = await run(db.get_member, str(interaction.user.id))
    view = discord.ui.View(timeout=300)
    view.add_item(DisciplineSelect((me or {}).get("disciplines") or []))
    await interaction.response.send_message("Pick all that apply:", view=view, ephemeral=True)


@bot.tree.command(name="missing", description="Leads: who hasn't submitted this week's check-in", guild=GUILD)
async def missing_cmd(interaction: discord.Interaction):
    if not can_lead(interaction.user):
        await interaction.response.send_message("Only leads and admins can use this.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    cycle = await run(db.latest_open_cycle, iso(utcnow()))
    if not cycle:
        await interaction.followup.send("No check-in has been opened yet.", ephemeral=True)
        return
    missing, submitted, total = await missing_report(cycle)
    head = f"**{submitted}/{total}** submitted — due {fmt_due(parse(cycle['due_at']), C.TZ)}"
    if not missing:
        await interaction.followup.send(f"{head}\nEveryone's in ✅", ephemeral=True)
        return
    lines = [f"<@{mid}> — {', '.join(labels)}" for mid, labels in missing.items()]
    embed = discord.Embed(title="Missing check-ins", description=clip("\n".join(lines), 4000), color=BRAND)
    await interaction.followup.send(head, embed=embed, ephemeral=True)


@bot.tree.command(name="checkin_start", description="Admins: send this week's check-in now", guild=GUILD)
async def checkin_start_cmd(interaction: discord.Interaction):
    if not can_admin(interaction.user):
        await interaction.response.send_message("Only admins can use this.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    now = datetime.now(C.TZ)
    due = upcoming_due(now, C.DUE_DAY, C.DUE_TIME, C.TZ)
    cycle = await run(db.cycle_by_due, iso(due)) or await run(db.create_cycle, iso(now), iso(due))
    sent, failed = await dm_checkins(cycle, only_missing=True, reminder=False)
    if not cycle.get("pinged_at"):
        await run(db.update_cycle, cycle["id"], {"pinged_at": iso(utcnow())})
    msg = f"Sent check-ins to {sent} member(s), due {fmt_due(due, C.TZ)}."
    if failed:
        msg += f" Couldn't DM {len(failed)}: " + " ".join(f"<@{m}>" for m in failed)
    await interaction.followup.send(clip(msg, 2000), ephemeral=True)


@bot.tree.command(name="summarize", description="Leads: regenerate this week's summaries now", guild=GUILD)
async def summarize_cmd(interaction: discord.Interaction):
    if not can_lead(interaction.user):
        await interaction.response.send_message("Only leads and admins can use this.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    cycle = await run(db.latest_open_cycle, iso(utcnow()))
    if not cycle:
        await interaction.followup.send("No check-in has been opened yet.", ephemeral=True)
        return
    submitted, total = await generate_summaries(cycle, final=False)
    await interaction.followup.send(f"Summaries updated ({submitted}/{total} submitted).", ephemeral=True)


@bot.tree.command(name="sync", description="Leads: sync members and subsystem roles now", guild=GUILD)
async def sync_cmd(interaction: discord.Interaction):
    if not can_lead(interaction.user):
        await interaction.response.send_message("Only leads and admins can use this.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    n, changes = await full_sync()
    await interaction.followup.send(f"Synced {n} members, {changes} role change(s).", ephemeral=True)


if __name__ == "__main__":
    bot.run(C.DISCORD_TOKEN, log_handler=None)

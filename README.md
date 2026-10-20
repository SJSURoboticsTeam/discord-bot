# Team Tracker

Weekly check-ins, subsystem summaries, and member assignments for a robotics team. It has three parts:

| Part | Where it runs | What it does |
|---|---|---|
| `web/` | GitHub Pages (free) | Dashboard. Discord login. Shows summaries and who's missing. Leads manage subsystems, projects, members, and disciplines here. |
| `bot/` | Any always-on machine (free VM now, Raspberry Pi later) | Discord bot. Syncs members and subsystem roles, sends the Friday check-ins and Saturday reminder, writes the summaries. |
| `supabase/` | Supabase (free tier) | Postgres database and Discord OAuth. Row-level security means only leads and admins can edit. |

```
Discord ⇄ bot (Python) ⇄ Supabase ⇄ dashboard (GitHub Pages)
```

## How it works

- **Structure.** The hierarchy is Subsystem → Project. Each project is *In progress*, *Inactive*, or *Completed*. People can be on several projects. They can also be a "general" member of a subsystem, which is useful for Drone and Non-Technical since those have no projects yet.
- **Disciplines.** The six disciplines are Mechanical, Firmware, Electrical, Intelligent Systems, Science, and Mission Controls. Leads set them on the dashboard, or members set their own with `/disciplines`.
- **Roles.** Each subsystem has a Discord role named after it, and the bot keeps it in sync with dashboard assignments every 2 minutes.
  - If a role with that name already exists, the bot adopts it. Its current holders are imported as general members, so nobody loses the role.
  - People on *Completed* projects lose that subsystem's role unless they're assigned to it some other way.
- **Schedule** (Pacific time, configurable):
  - **Friday 12:00 PM.** Everyone assigned to an in-progress project gets a DM. The top of the DM shows the due date, and there is one button per project.
  - **Saturday 8:00 AM.** Anyone with a missing update gets a reminder.
  - **Saturday 11:00 AM.** The week closes and summaries are generated. Late submissions are still accepted and marked *Late*.
- **Updates.** Each update has Progress, Blockers / conflicts / dependencies, and Next steps. Members fill these in using either:
  - a **Discord form** (a pop-up modal), or
  - a **DM conversation**: tap "Answer in chat", or DM the bot `checkin`.

  Updates can be edited until the next week opens.
- **Summaries.** Each project and each subsystem gets an auto summary, and the individual updates are shown grouped by project. Without an API key the summary is rule-based and free. Set `ANTHROPIC_API_KEY` to have Claude write it instead.
- **Missing list.** Leads see who's missing on the dashboard or with `/missing`.

### Slash commands
| Command | Who | |
|---|---|---|
| `/checkin` | everyone | Open your check-in forms (or edit them) |
| `/disciplines` | everyone | Set your disciplines |
| `/missing` | leads | Who hasn't submitted this week |
| `/summarize` | leads | Regenerate summaries now |
| `/sync` | leads | Sync members + roles now |
| `/checkin_start` | admins | Send this week's check-in now (handy for testing) |

"Lead" means you have a Discord role whose name contains `lead`. "Admin" means a role containing `admin`, `president`, or `officer`, or the Administrator permission. Change these with `LEAD_ROLE_TERMS` and `ADMIN_ROLE_TERMS`.

---

## Setup (about 30 minutes)

### 1. Discord application
1. Go to <https://discord.com/developers/applications> and choose **New Application**.
2. On the **Bot** page:
   - **Reset Token** and copy it. This is `DISCORD_TOKEN`.
   - Turn on **Server Members Intent**.
3. On the **OAuth2** page, copy the **Client ID** and **Client Secret**. You need them in step 2.
4. Invite the bot:
   1. Go to **OAuth2 → URL Generator**.
   2. Select the scopes `bot` and `applications.commands`.
   3. Select the permissions **Manage Roles**, **Send Messages**, and **Embed Links**.
   4. Open the generated URL and add the bot to your server.
5. In **Server Settings → Roles**, drag the bot's role **above** the subsystem roles. Otherwise it can't assign them.
6. Get your server ID:
   1. Turn on **Developer Mode** (User Settings → Advanced).
   2. Right-click the server and choose **Copy Server ID**. This is `GUILD_ID`.

### 2. Supabase
1. Create a project at <https://supabase.com> (free tier).
2. Open the **SQL Editor**, paste in all of `supabase/schema.sql`, and run it. This creates the tables and security rules, and seeds your subsystems and projects.
3. Go to **Authentication → Sign In / Providers → Discord**. Enable it and paste the Discord Client ID and Secret.
4. Copy the **Callback URL** Supabase shows you. In the Discord dev portal, add it under **OAuth2 → Redirects**.
5. Go to **Authentication → URL Configuration**:
   - Set **Site URL** to your Pages URL, e.g. `https://<github-user>.github.io/team-tracker/`.
   - Add the same URL to **Redirect URLs**.
6. Go to **Project Settings → API** and copy:
   - the **Project URL**,
   - the **anon public** key, which goes in the dashboard,
   - the **service_role** key, which goes in the bot. Keep this one secret.

### 3. Dashboard (GitHub Pages)
1. Put this folder in a GitHub repo, e.g. `team-tracker`.
2. Edit `web/config.js` and fill in `SUPABASE_URL` and `SUPABASE_ANON_KEY`. The anon key is safe to commit.
3. In the repo, go to **Settings → Pages → Source** and choose **GitHub Actions**.
4. Push to `main`. The workflow in `.github/workflows/pages.yml` deploys `web/`.

### 4. Bot
```bash
cd bot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in the values
python bot.py
```
Within about 2 minutes:
- the members table fills,
- the subsystem roles exist,
- you can log into the dashboard.

To check it works end to end:
1. Assign yourself to a project on the dashboard.
2. Run `/checkin_start` in Discord and fill out the DM.
3. Run `/summarize`.
4. Refresh the dashboard. Your update and its summary should appear.

#### Free hosting now
The bot needs a machine that's always on. Free options:
- **Oracle Cloud Always Free** (ARM VM) or a **Google Cloud e2-micro** free-tier VM. Both ask for a card to verify your identity but don't charge. Follow the systemd steps below.
- Your own laptop, while testing.

Use **Docker** if you prefer: `docker build -t team-tracker bot && docker run -d --restart=always --env-file bot/.env team-tracker`.

#### Raspberry Pi later
1. Clone the repo to `/home/pi/team-tracker`.
2. Create the venv as above.
3. Copy `bot/team-tracker.service` to `/etc/systemd/system/`.
4. Run `sudo systemctl enable --now team-tracker`.

Logs: `journalctl -u team-tracker -f`.

---

## Configuration (`bot/.env`)
| Variable | Default | |
|---|---|---|
| `PING_DAY` / `PING_TIME` | `fri` / `12:00` | When check-ins go out |
| `REMINDER_DAY` / `REMINDER_TIME` | `sat` / `08:00` | Reminder for missing updates |
| `DUE_DAY` / `DUE_TIME` | `sat` / `11:00` | Deadline (summaries generated) |
| `TIMEZONE` | `America/Los_Angeles` | |
| `ANNOUNCE_CHANNEL_ID` | — | Channel for "sent / closed" notices and people with DMs closed |
| `DASHBOARD_URL` | — | Linked in the DMs |
| `REMOVE_UNASSIGNED_ROLES` | `true` | Strip a subsystem role when unassigned |
| `ANTHROPIC_API_KEY` | — | Optional AI summaries |

If you change `TIMEZONE`, change it in `web/config.js` too.

## Notes
- Every logged-in team member can **read** the dashboard. Only leads and admins can **edit**. The bot is the only thing that writes updates and summaries.
- Deleting a subsystem or project deletes its check-in history. Mark it *Completed* or *Inactive* instead to keep the history.
- A deleted subsystem's Discord role is left in place. Delete it manually if you no longer want it.
- People with DMs from server members turned off can't get the DM. They are listed in the announce channel and can use `/checkin` in the server instead.

# Team Tracker

Weekly check-ins, subsystem summaries, and member assignments for a robotics team. It has three parts:

| Part | Where it runs | What it does |
|---|---|---|
| `web/` | GitHub Pages (free) | Dashboard. Discord login. Shows summaries and who's missing. Leads manage subsystems, projects, members, and disciplines here. |
| `bot/` | Any always-on machine (free VM now, Raspberry Pi later) | Discord bot. Syncs members and subsystem roles, sends the Friday check-ins and Saturday reminder, writes the summaries. Also holds the SQLite database and serves the dashboard's API. |
| `supabase/` | — | The earlier Postgres schema, kept for reference. Nothing uses it. |

```
Discord ⇄ bot (Python: SQLite + API) ⇄ dashboard (GitHub Pages)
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
3. On the **OAuth2** page:
   - Copy the **Client ID** and **Client Secret**. These are `DISCORD_CLIENT_ID` and `DISCORD_CLIENT_SECRET`.
   - Under **Redirects**, add your API address followed by `/auth/callback`, e.g. `https://tracker-api.example.com/auth/callback`.
4. Invite the bot:
   1. Go to **OAuth2 → URL Generator**.
   2. Select the scopes `bot` and `applications.commands`.
   3. Select the permissions **Manage Roles**, **Send Messages**, and **Embed Links**.
   4. Open the generated URL and add the bot to your server.
5. In **Server Settings → Roles**, drag the bot's role **above** the subsystem roles. Otherwise it can't assign them.
6. Get your server ID:
   1. Turn on **Developer Mode** (User Settings → Advanced).
   2. Right-click the server and choose **Copy Server ID**. This is `GUILD_ID`.

### 2. API address
The dashboard talks to the bot over HTTP, so the bot's machine needs an address that browsers can reach. GitHub Pages is served over HTTPS, so the API must be **HTTPS** too. The bot serves plain HTTP on port 8080; put one of these in front of it:
- **A reverse proxy** such as Caddy, if you have a domain pointing at the machine. This is the whole Caddyfile:
  ```
  tracker-api.example.com {
      reverse_proxy 127.0.0.1:8080
  }
  ```
- **A tunnel** such as Cloudflare Tunnel, if the machine isn't reachable from the internet (e.g. a Pi at home).

That public address is `API_PUBLIC_URL`.

### 3. Dashboard (GitHub Pages)
1. Put this folder in a GitHub repo, e.g. `team-tracker`.
2. Edit `web/config.js` and set `API_URL` to the same value as `API_PUBLIC_URL`.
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
For `SESSION_SECRET`, use the output of `openssl rand -hex 32`. Set `DASHBOARD_URL` to your Pages URL.

The database is created and seeded with your subsystems and projects on first start. Within about 2 minutes:
- the members table fills,
- the subsystem roles exist,
- you can log into the dashboard.

To check it works end to end:
1. Assign yourself to a project on the dashboard.
2. Run `/checkin_start` in Discord and fill out the DM.
3. Run `/summarize`.
4. Refresh the dashboard. Your update and its summary should appear.

To try it all on one computer, set `DASHBOARD_URL=http://localhost:5500/` and `API_PUBLIC_URL=http://localhost:8080`, set `API_URL` in `web/config.js` to match, add `http://localhost:8080/auth/callback` to the Discord redirects, and serve the dashboard with `python3 -m http.server 5500 -d web`.

#### Free hosting now
The bot needs a machine that's always on. Free options:
- **Oracle Cloud Always Free** (ARM VM) or a **Google Cloud e2-micro** free-tier VM. Both ask for a card to verify your identity but don't charge. Follow the systemd steps below.
- Your own laptop, while testing.

#### Docker
Use **Docker** if you prefer:
```bash
docker build -t team-tracker bot
docker run -d --name team-tracker --restart=always --env-file bot/.env \
  -v team-tracker-data:/data -p 127.0.0.1:8080:8080 team-tracker
```
- `-v team-tracker-data:/data` keeps the database when you replace the container. Without a named volume, a new container starts with an empty database.
- `-p 127.0.0.1:8080:8080` makes the API reachable only from this machine, where your reverse proxy or tunnel runs.
- Leave `DATABASE_PATH` and `API_HOST` unset in `.env`; the image sets them.

#### Raspberry Pi later
1. Clone the repo to `/home/pi/team-tracker`.
2. Create the venv as above. The system's SQLite must be 3.37 or newer.
3. Copy `bot/team-tracker.service` to `/etc/systemd/system/`.
4. Run `sudo systemctl enable --now team-tracker`.

Logs: `journalctl -u team-tracker -f`.

---

## Configuration (`bot/.env`)
| Variable | Default | |
|---|---|---|
| `DISCORD_CLIENT_ID` | — | Turns on the dashboard API. Blank runs the bot without it |
| `DISCORD_CLIENT_SECRET` | — | Required with the API |
| `API_PUBLIC_URL` | — | Required with the API. Its public address |
| `SESSION_SECRET` | — | Required with the API, 32+ characters. Changing it signs everyone out |
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8080` | Where the API listens (Docker uses `0.0.0.0`) |
| `DATABASE_PATH` | `bot/data/team-tracker.db` | SQLite file (Docker uses `/data/team-tracker.db`) |
| `PING_DAY` / `PING_TIME` | `fri` / `12:00` | When check-ins go out |
| `REMINDER_DAY` / `REMINDER_TIME` | `sat` / `08:00` | Reminder for missing updates |
| `DUE_DAY` / `DUE_TIME` | `sat` / `11:00` | Deadline (summaries generated) |
| `TIMEZONE` | `America/Los_Angeles` | |
| `ANNOUNCE_CHANNEL_ID` | — | Channel for "sent / closed" notices and people with DMs closed |
| `DASHBOARD_URL` | — | Linked in the DMs. Required with the API: logins return here, and only this site may use the API from a browser |
| `REMOVE_UNASSIGNED_ROLES` | `true` | Strip a subsystem role when unassigned |
| `ANTHROPIC_API_KEY` | — | Optional AI summaries |

If you change `TIMEZONE`, change it in `web/config.js` too.

## Database
The database is one SQLite file, created from `bot/schema.sql`.

```bash
# Open a shell (Docker). Without Docker, run sqlite3 on bot/data/team-tracker.db.
docker exec -it team-tracker sqlite3 /data/team-tracker.db
# Back up while the bot is running, then copy the backup off the machine.
docker exec team-tracker sqlite3 /data/team-tracker.db ".backup /data/backup.db"
docker cp team-tracker:/data/backup.db .
```
- In the shell, run `PRAGMA foreign_keys = ON;` first. Otherwise deletes don't cascade and invalid references are accepted.
- Timestamps must be written as `2026-01-31T19:00:00.000000Z` (UTC).
- Editing `bot/schema.sql` does not change a database that already exists.

## Security
- SQLite has no users or row-level security. `bot/api.py` enforces who can do what, and anyone with access to the database file or `bot/.env` has full control.
- Every API request needs a login from Discord, and lead/admin status is checked on each change. Logins last 7 days.
- Changes are also refused unless the request's `Origin` is the dashboard. Browsers set this header truthfully, but other programs can fake it, so the login check is what protects the data. No web API can tell for certain that a request came from a particular front end.

## Notes
- Every logged-in team member can **read** the dashboard. Only leads and admins can **edit**. The bot is the only thing that writes updates and summaries.
- Deleting a subsystem or project deletes its check-in history. Mark it *Completed* or *Inactive* instead to keep the history.
- A deleted subsystem's Discord role is left in place. Delete it manually if you no longer want it.
- People with DMs from server members turned off can't get the DM. They are listed in the announce channel and can use `/checkin` in the server instead.

# 🎬 Movie ticket-drop alerts for Bengaluru

Sends a Telegram alert as soon as shows for a movie (any format or language) open on **District** or
**BookMyShow**, at one theatre or at any theatre in Bengaluru, for a week you choose. Alerts for
priority days keep repeating until you acknowledge them.

Choose the movie, theatre and week in Telegram with **`/new`**. Until you do, it watches what
`config.yaml` says: *Avengers: Doomsday* at PVR Nexus (Forum), Koramangala, Dec 21–27, 2026.

It runs entirely free on **GitHub Actions** (public repo), with the **Telegram Bot API** for alerts
and a git branch for state. No computer of yours needs to stay on.

> **Why WARP?** Tested on 2026-12-11, GitHub's hosted runners (Microsoft US IPs) get **HTTP 403**
> from both sites, whatever browser profile is used. District's Akamai denies them, and
> BookMyShow shows Cloudflare's "Attention Required" block page. Routed through **Cloudflare WARP**
> (free; proxy mode on the runner), both sites return full data. **Tor** is installed as a
> fallback; it passes District only.

```
each run queues the next + cron */10 backup ─▶ Actions job (~50 min loop, one at a time via `concurrency`)
   start        : Cloudflare WARP (SOCKS5 :40000) + Tor (:9050) → SCRAPE_PROXIES
   continuously : Telegram long-poll  →  commands, /new setup, ✅ button; escalation reminders
   every 5 min  : District + BookMyShow via WARP  →  diff vs state  →  Telegram
   every 10 min : state.json heartbeat  →  force-push to branch `state` (always one commit)
"Watchdog" workflow (cron): reads `state` → Telegram 🛑 if checks stopped
```

## Choosing what to watch: `/new`

1. **Movie**: tap one from the list, type part of its name, or paste a District or BookMyShow link.
   If it isn't listed anywhere yet, use the name as typed.
2. **Theatre** (optional): keep the current one, type a name such as "orion", or skip this step to
   watch **any theatre in Bengaluru**.
3. **Week**: Monday–Sunday. Upcoming movies start at their release week.
4. **Days**: switch days on or off, choose the ⭐ priority days (Fri–Sun, all or none), then tap
   **Start watching**.

The new watch replaces the old one and is checked right away. `/cancel` leaves the old one running.
All languages are included. The choice is saved in `state.json` on the `state` branch, which is as
public as the repo.

When the last date has passed, the bot asks what's next. If you don't choose anything within 48 hours
(`idle_stop_hours`), it stops itself.

## Pausing and stopping

- **`/pause`** stops checks and alerts. The bot keeps listening, so `/resume` works from Telegram.
- **`/stop`** asks first, then shuts everything down: it disables both workflows and cancels the queued
  run. The bot can't hear you after that. **To start again:** GitHub → **Actions → Doomsday ticket
  monitor → Enable workflow**, then **Run workflow**. That also switches the Watchdog back on.

## How detection works

This table describes watching one theatre:

| | District | BookMyShow |
|---|---|---|
| Protection | Akamai (no challenge at this rate) | Cloudflare TLS fingerprinting (plain clients get 403) |
| Client | `curl_cffi` impersonating Chrome | `curl_cffi` impersonating Safari |
| Page | `/movies/<cinema-slug>-CD1022297?fromdate=YYYY-MM-DD` | `/cinemas/bengaluru/<slug>/buytickets/PVFF/YYYYMMDD` |
| Data | `__NEXT_DATA__` → `serverState` → `sessionDates`, `sessions` | `__INITIAL_STATE__` → `getShowtimesByVenue` → `ShowDatesArray`, `Event[]` |
| Movie match | `contentId`, or the title | `EventGroup` from `config.yaml`, or the title |

- **Steady state:** each cycle costs **one request per site**. The monitor requests the most-wanted
  unopened date; that page always carries the cinema's list of published dates, and it already
  contains that date's shows if the date just opened.
- **Once a watch date is published:** its page is fetched every cycle (one request per date) to
  catch the movie being added and new formats appearing.
- **Inventory is shared:** both sites sell PVR's same seats (identical session IDs), so either site
  is enough to detect an opening. Seats-left counts come from District.

**Any theatre** uses each site's page for the movie instead. A District page covers every theatre for
one language and one date; a BookMyShow page covers every theatre for one format and one date. Each
cycle has a budget of about 5 (District) and 4 (BookMyShow) requests, up to three times that when many
dates open at once. The budget goes first to spotting new dates, then to re-reading known dates in
turn. BookMyShow formats take turns, so one that only BookMyShow sells can take several cycles to
show up. Theatres are paired across the two sites by location and name (52 of District's 57); an
unpaired one can appear once per site.

### Alerts

| Alert | When | Sound |
|---|---|---|
| 🎬🚨 **TICKETS OPEN** | First time shows for the movie appear for a date (either site) | 🔔 loud |
| 🚨 **REMINDER #n** | Priority dates: every 2 min for 60 min, then every 15 min, until acknowledged | 🔔 loud |
| 🆕 **New format** | One theatre: a new format, screen or language appears for an opened date (e.g. 4DX or GOLD added later) | 🔔 loud |
| ➕ More theatres | Any theatre: more theatres or formats appear for an opened date | 🔕 silent |
| ⚠️ **Checks failing** | A site failed 3 cycles in a row (blocked, network or parse error) | 🔔 loud |
| ✔️ Also live on … | The second site confirms an opened date | 🔕 silent |
| 👀 Date published, movie not listed yet | One theatre: it published a watch date without the movie (it often follows soon) | 🔕 silent |
| 💓 Daily status | Daily at 09:00 IST: the same overview as `/status` | 🔕 silent |

**To acknowledge**, tap **✅ Acknowledge**, or send the bot one of these:
- `/ack` acknowledges all dates.
- `/ack 25` acknowledges a single date.

### Bot commands
These commands appear in the bot's **/** menu, and only your chat ID can use them:

| Command | What it does |
|---|---|
| `/status` | Instant overview without a new site check: last check time, site health, published dates, and every remaining watch date (🎬 open / 👀 published, movie not listed yet / ⏳ not open yet). Includes buttons for checking now, pausing, `/new` and `/stop`. |
| `/check` | Checks District and BookMyShow right now, then replies with the fresh status. Any new opening triggers the normal loud alert. At most one forced check per minute; within a minute of the last check, you get that result instead. |
| `/new`, `/cancel` | Chooses another movie, theatre and week; `/cancel` leaves the setup. |
| `/pause`, `/resume` | Stops and restarts checks and alerts. |
| `/stop` | Shuts the bot down completely, after asking. |
| `/ack`, `/ack 25` | Stops reminders for all dates, or for one date. |
| `/help` | Lists the commands. `/start` and unknown commands also show this. |

Replies usually take a few seconds. They wait while a check is running (up to about a minute for any
theatre), and for a few minutes when one 50-minute run hands over to the next.

## Setup

### 1. Create the Telegram bot
1. In Telegram, open **@BotFather**, send `/newbot`, and copy the **token**.
2. Save the token to `.env`, which is git-ignored and only readable by you. Paste the token at the
   hidden prompt and press Enter:
   ```bash
   cd BMSTicketNotification
   printf 'Bot token: '; read -rs TOKEN; echo
   printf 'TELEGRAM_BOT_TOKEN=%s\n' "$TOKEN" > .env && chmod 600 .env && unset TOKEN
   ```
3. Run the setup helper (after the venv from step 2 below exists):
   ```bash
   .venv/bin/python -m monitor.setup_telegram
   ```
   It checks the token, then asks you to open `t.me/<your bot>` and tap **Start** or send "hi".
   It saves your **chat ID** to `.env`, sends a test alert, and waits for you to tap ✅.
   For a group instead: add the bot to the group, send a message there, and use the group's negative
   ID. Several IDs can be listed comma-separated in `TELEGRAM_CHAT_ID`.
4. Make the alerts impossible to miss:
   - Open the bot chat → **Notifications** → pick a loud custom sound.
   - Allow the bot through iOS Focus or Android Do Not Disturb.

### 2. Test locally (macOS or Linux, Python ≥ 3.9)
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q

# Live dry run against dates that are already on sale (prints the alerts instead of sending them)
.venv/bin/python -m monitor.main --once --dry-run --target-dates 2026-12-17..2026-12-20

# Real Telegram test using a throwaway state file. The token and chat ID are read from .env.
# Dec 19 is treated as a priority date, so it gets the Acknowledge button.
# Leave it running for ~5 min to see reminders, then tap ✅.
.venv/bin/python -m monitor.main --state /tmp/test_state.json \
  --target-dates 2026-12-19 --priority-dates 2026-12-19 --duration 5m
```

### 3. Deploy on GitHub Actions
1. Create a **public** repo; public repos get unlimited free Actions minutes:
   ```bash
   gh repo create <you>/BMSTicketNotification --public
   git remote add origin https://github.com/<you>/BMSTicketNotification.git
   ```
2. Set the secrets straight from `.env`, without retyping them:
   ```bash
   gh secret set -f .env
   ```
   Public-repo logs are public, but secrets are masked and the code never prints them.
3. Push with `git push -u origin main`. The **Doomsday ticket monitor** starts on its next
   10-minute cron, or right away via **Actions → Doomsday ticket monitor → Run workflow**.
   You'll get 🟢 *Monitor started*, and from then on a run is always active or queued.
4. **Smoke test (optional):** run the workflow with `dry_run` ✅, `once` ✅ and `target_dates` =
   `2026-12-17..2026-12-20`. The log should show `routes: socks5h://127.0.0.1:40000,…`, then
   `district: ok via=warp … doomsday={…}` and `bms: ok via=warp …`.

**Stopping:** send `/stop` in Telegram (see [Pausing and stopping](#pausing-and-stopping)). If the bot
isn't responding, use **Actions → Doomsday ticket monitor → ⋯ → Disable workflow**, and the same for
**Watchdog**.

**State:** `state.json` lives on the `state` branch. It's force-pushed as a single commit on every
alert or acknowledgement, and every 10 min as a heartbeat. To start fresh, delete that branch.

**Watchdog:** a separate workflow sends a loud 🛑 if the monitor hasn't checked for 25+ min (for
example, scheduled runs dropped or the workflow was disabled). It's scheduled every 20 min, but GitHub
delays or drops most scheduled runs: in December 2026 it ran about 4 times a day. Test it
with **Run workflow → test_message ✅**.

### 4. Optional: extra dead-man switch (healthchecks.io, free)
1. Create a check with **period 5 min** and **grace 15 min**, and add its Telegram integration.
2. Save the ping URL (`https://hc-ping.com/<uuid>`) as the repo secret `HEALTHCHECK_URL`.

Every cycle pings it, or pings `/fail` when both sites fail.

## Configuration (`config.yaml`)

| Key | Default | Meaning |
|---|---|---|
| `movie`, `venue`, `dates`, `languages`, `sites` | *Doomsday*, PVR Nexus, 21–27 Dec | Used until the first `/new`; after that the saved choice applies |
| `cadence.scrape_every_s` / `jitter_s` | 300 / 30 | Scrape cycle interval, ± jitter |
| `cadence.request_gap_s` | `[3, 7]` | Random pause between requests to one site |
| `cadence.tick_s` | 55 | Telegram long-poll length (acknowledgement latency) |
| `escalation.*` | 120 s, 60 min, 900 s | Reminder cadence (fast phase, then slow) |
| `health.fail_cycles_before_alert` | 3 | Consecutive failed cycles before ⚠️ |
| `end_at` | 2026-12-27 23:59 IST | End of the `config.yaml` watch; a `/new` watch ends after its last date |
| `idle_stop_hours` | 48 | After a watch ends, how long to wait for `/new` before stopping completely |

The movie and venue IDs in `config.yaml` were verified live on 2026-12-11. If a site re-IDs the venue, the parser
fails loudly (⚠️ alert) instead of silently missing an opening. To find new IDs:
- **BMS:** the venue code is the segment after `/buytickets/` in the cinema page URL.
- **District:** the cinema ID is the number after `CD` in the cinema page URL.

## Risks and limits
- **WARP is the critical dependency.** If Cloudflare changes free WARP, or either site starts
  blocking WARP addresses:
  - Tor keeps District working, and District alone is enough to detect an opening.
  - If every route fails, ⚠️ *Checks failing* fires after 3 cycles.
- **Bot protection can tighten at any time.**
  - BMS already needs TLS impersonation, and datacenter IPs are blocked outright.
  - Health alerts, the daily heartbeat and the Watchdog make sure failures are never silent.
- **Rate limits.** The monitor stays near 1–2 requests/min per site, with jitter and no retry storms.
  Any-theatre watches use the most.
  A 403 or 429 ends that site's cycle.
- **Cron isn't exact.** GitHub's cron isn't punctual, but the looped job plus the `concurrency`
  queue gives a steady 5-minute cadence. The Watchdog catches long gaps.
- **Terms of service.** GitHub Actions is meant for software workflows, and the ticketing sites
  discourage automation. This is a personal, low-rate, time-boxed monitor that only reads public
  pages. It never books, logs in, or solves captchas.

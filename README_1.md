# Phantom Radar — free MNQ news & bias bot for Telegram

What you get on Telegram (all times New York):

| When | Message |
|---|---|
| 7:45 AM, Mon–Fri | Morning brief: bias (bullish / bearish / neutral) from the Asia + London sessions, targets, key levels (previous day, Asia, London, overnight), today's US news with times, and big overnight headlines |
| All day, every 10 min | Breaking-news alert, only for headlines that move NQ: Powell/FOMC, US data, Trump/tariffs, wars, big tech, huge crypto news |
| 4:30 PM, Mon–Fri | Recap: NY session move, whether the morning bias was right, whether a target was hit, and your hit rate over the last 20 days |

Cost: $0. GitHub Actions runs it, and the data comes from Yahoo Finance (NQ=F), Forex Factory and investingLive (formerly ForexLive).

---

## Setup (about 10 minutes)

### 1. Create your Telegram bot
1. In Telegram, search for **@BotFather** and send `/newbot`.
2. Pick a name (e.g. *Phantom Brief*) and a username ending in `bot`.
3. BotFather replies with a **token** like `123456:ABC-xyz…`. Keep it private.
4. Open your new bot and send it any message (e.g. `hi`). It can't message you until you do this.

### 2. Get your chat ID
Open this in a browser, with your token pasted in:
`https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`
Find `"chat":{"id":123456789` — that number is your **chat ID**.

### 3. Put the code on GitHub
1. Create a new repository, for example `phantom-brief`.
   - Make it **Public** so the runs are free with no limit. Your token stays hidden in Secrets either way.
   - A private repo gets 2,000 free minutes a month, and running every 10 minutes uses about 4,000. If you want it private, change `*/10` to `*/20` in the workflow file.
2. Upload these files, keeping the folders:
   - `phantom_brief.py`
   - `requirements.txt`
   - `.github/workflows/phantom-brief.yml`

### 4. Add your two secrets
Repo → **Settings → Secrets and variables → Actions → New repository secret**:
- `TELEGRAM_BOT_TOKEN` = the token from BotFather
- `TELEGRAM_CHAT_ID` = the number from step 2

### 5. Test it
Repo → **Actions → Phantom Radar → Run workflow**, type `morning` in the box and run it. You should get the brief on Telegram within a minute. Try `recap` and `news` the same way.

After that it runs on its own.

---

## How the bias is decided (same model as the Phantom Bias indicator)

- **Asia** = 8 PM – midnight, **London** = 2 – 5 AM.
- **Confirmed:** after 5 AM, the first London extreme taken sets the bias the *other* way. London high swept → bearish, targets London low then Asia low. London low swept → bullish.
- **Lean** (nothing taken after 5 AM yet):
  - London swept the Asia high and closed back below it → bearish. Broke it and held → bullish. Same in reverse for the Asia low.
  - London took both Asia high and low → neutral (search & destroy).
  - London stayed inside Asia → follows London's direction, or neutral if it went sideways.

Treat it as a starting read, not a signal. Confirm with your 15m structure and the 5m entry.

## Good to know
- **GitHub can start scheduled runs late**, usually by a few minutes, sometimes 15+ at busy times. The morning brief goes out on the first run after 7:45 AM, so it can arrive a bit after.
- Yahoo's futures data is about 10 minutes delayed. That's fine for the overnight levels and the recap.
- The recap grades the bias as right if the NY session (9:30 open → 4 PM close) moved in that direction.
- To change the news filter, edit `NQ_PATTERNS` near the top of `phantom_brief.py`.
- If GitHub pauses the schedule after 60 days without a code change, open Actions and click **Enable workflow**.

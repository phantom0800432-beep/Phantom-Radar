"""
PHANTOM RADAR — free MNQ/NQ Telegram bot
  • 7:45 AM ET  premarket brief (Ivan's bias checklist): HTF bias, Asia /
                London / After-London fibs (-1, -2.5, -4), bias + LH/LL → AH/AL
                targets, 2+ confluence limit zones, wickless candles, equal
                highs/lows, today's US news, overnight headlines
  • all day     breaking-news alerts that move NQ (plus huge crypto news)
  • 4:30 PM ET  recap: was the morning bias right, running hit rate
  • 5:45 PM ET  Asia brief (Sun–Thu): bias for the 6–9 PM Asia window from
                what NY did, key levels, news during Asia hours

Runs every 10 minutes on GitHub Actions. Each run decides what to send from
the New York clock, so DST and late-starting runs are handled automatically.

Data sources (all free):
  - Price:     Yahoo Finance NQ=F 5-minute bars (same index as MNQ)
  - Calendar:  Forex Factory weekly feed (nfs.faireconomy.media)
  - Headlines: investingLive (formerly ForexLive) RSS

Secrets (GitHub → Settings → Secrets → Actions):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

Manual runs:
  python phantom_brief.py                  # normal scheduled behaviour
  python phantom_brief.py --force morning  # send the morning brief now
  python phantom_brief.py --force recap    # send the recap now
  python phantom_brief.py --force asia     # send the Asia brief now
  python phantom_brief.py --force news     # send current matching headlines
  add --dry-run to print instead of sending to Telegram
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

# ─────────────────────────── settings ───────────────────────────
SYMBOL = "NQ=F"                 # Yahoo symbol; MNQ tracks the same index
ASIA = (time(20, 0), time(0, 0))     # 8 PM – midnight ET (same as Phantom Bias)
LONDON = (time(2, 0), time(5, 0))    # 2 AM – 5 AM ET
NY_SESSION = (time(9, 30), time(16, 0))
MORNING_AT = time(7, 45)
MORNING_UNTIL = time(9, 30)
RECAP_AT = time(16, 30)
RECAP_UNTIL = time(18, 0)
ASIA_BRIEF_AT = time(17, 45)          # Asia brief, Sun–Thu
ASIA_BRIEF_UNTIL = time(18, 45)
ASIA_TRADE = (time(18, 0), time(21, 0))   # your Asia trading window (graded next morning)
AFTER_LONDON = (time(5, 0), time(9, 30))
EXT_LEVELS = (1.0, 2.5, 4.0)    # fib extensions -1, -2.5, -4
MIN_LEG = 15.0                  # NQ points; smaller legs are treated as no leg
CONF_TOL = 10.0                 # levels this close together count as one confluence zone
EQ_TOL = 1.0                    # equal highs/lows within this many points
TICK = 0.25
CONSOL_RATIO = 0.35             # |close-open| / range below this = consolidation
MAX_ALERTS_PER_RUN = 5
STATE_FILE = Path(os.environ.get("STATE_FILE", "state/state.json"))

FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FEEDS = [
    "https://investinglive.com/feed/news/",
    "https://investinglive.com/feed/centralbank/",
    "https://investinglive.com/feed/cryptocurrency/",
]
UA = {"User-Agent": "Mozilla/5.0 (PhantomBrief; personal use)"}

# ─────────────────────── headline filter ────────────────────────
# A headline is sent only if it matches one of these groups.
NQ_PATTERNS = {
    "Fed": r"\bpowell\b|\bfomc\b|fed chair|fed (?:cuts?|hikes?|holds?|decision)|rate decision|emergency (?:cut|meeting)",
    "US data": r"\bus (?:cpi|ppi|pce|gdp|retail sales|nonfarm|payrolls|jobless claims|ism|jolts|unemployment)|\bnfp\b|non-?farm",
    "Trump / policy": r"\btrump\b|\btariffs?\b|white house|executive order|government shutdown|debt ceiling",
    "Geopolitics": r"\bwar\b|\bmissiles?\b|\binvasion\b|\bnuclear\b|airstrikes?|\btaiwan\b|\biran\b|north korea",
    "Big tech": r"\bnvidia\b|\bapple\b|\bmicrosoft\b|\bamazon\b|\balphabet\b|\bgoogle\b|\bmeta\b|\btesla\b|\bbroadcom\b|\bnasdaq\b|chip export|export controls?",
    "Markets": r"us stocks? (?:plunge|tumble|crash|surge|soar)|circuit breaker|trading halt|flash crash|treasury yields? (?:spike|surge|jump|plunge)",
}
CRYPTO_WORDS = r"\bbitcoin\b|\bbtc\b|\bether(?:eum)?\b|\bcrypto\b"
CRYPTO_BIG = r"crash|plunge|plummet|tumble|surge|soar|record|all-time high|\betf\b|\bsec\b|hack|bankrupt|collapse|halt|liquidat|ban\b"
# Noise that matches the words above but rarely moves NQ
SKIP_PATTERNS = r"technical analysis|reference rate|option expir|fx option|economic calendar|\bpodcast\b|what'?s on the agenda|\bpreview\b"


def classify_headline(title: str) -> str | None:
    t = title.lower()
    if re.search(SKIP_PATTERNS, t):
        return None
    for tag, pat in NQ_PATTERNS.items():
        if re.search(pat, t):
            return tag
    if re.search(CRYPTO_WORDS, t) and re.search(CRYPTO_BIG, t):
        return "Crypto"
    return None


# ───────────────────────── helpers ──────────────────────────────
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return {"seen": [], "history": []}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state["seen"] = state.get("seen", [])[-500:]
    state["history"] = state.get("history", [])[-60:]
    state["asia_history"] = state.get("asia_history", [])[-60:]
    STATE_FILE.write_text(json.dumps(state, indent=1))


# ───────────────────────── Spanish version ─────────────────────────
# Every message goes out in English, then Spanish, in one post.
LANGS = [l.strip() for l in os.environ.get("LANGS", "en,es").split(",") if l.strip()]

ES_DAYS = {"Mon": "Lun", "Tue": "Mar", "Wed": "Mié", "Thu": "Jue", "Fri": "Vie", "Sat": "Sáb", "Sun": "Dom"}
ES_MONTHS = {"Jan": "ene", "Feb": "feb", "Mar": "mar", "Apr": "abr", "May": "may", "Jun": "jun",
             "Jul": "jul", "Aug": "ago", "Sep": "sep", "Oct": "oct", "Nov": "nov", "Dec": "dic"}

# (regex, replacement) — applied in order, so longer phrases come first
ES = [
    # headers
    (r"PHANTOM RADAR — PREMARKET", "PHANTOM RADAR — PREMERCADO"),
    (r"PHANTOM RADAR — ASIA", "PHANTOM RADAR — ASIA"),
    (r"PHANTOM RADAR — RECAP", "PHANTOM RADAR — RESUMEN"),
    (r"— (Mon|Tue|Wed|Thu|Fri|Sat|Sun) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d+)",
     lambda m: f"— {ES_DAYS[m[1]]} {m[3]} {ES_MONTHS[m[2]]}"),
    # news reaction
    (r"📰 <b>NEWS REACTION</b>", "📰 <b>REACCIÓN A LA NOTICIA</b>"),
    (r"⚠️ <b>PROVISIONAL</b> — high-impact news at (.+?)\. Wait for the release; the reaction gets posted ~10 min after\.",
     r"⚠️ <b>PROVISIONAL</b> — noticia de alto impacto a las \1. Espera el dato; la reacción se publica ~10 min después."),
    (r"Actual (\S+) vs (\S+) expected", r"Dato \1 vs \2 esperado"),
    (r"Forecast was (.+?) — actual number not found in the headlines yet\.",
     r"Se esperaba \1 — aún no aparece el dato real en los titulares."),
    (r"HOTTER than expected", "MÁS ALTA de lo esperado"), (r"COOLER than expected", "MÁS BAJA de lo esperado"),
    (r"STRONGER than expected", "MÁS FUERTE de lo esperado"), (r"WEAKER than expected", "MÁS DÉBIL de lo esperado"),
    (r"HIGHER than expected", "MÁS ALTO de lo esperado"), (r"LOWER than expected", "MÁS BAJO de lo esperado"),
    (r"IN LINE</b> with expectations", "EN LÍNEA</b> con lo esperado"),
    (r"Usually: hot inflation usually pressures NQ ▼", "Normalmente: inflación alta presiona al NQ ▼"),
    (r"Usually: cool inflation usually supports NQ ▲", "Normalmente: inflación baja apoya al NQ ▲"),
    (r"Usually: strong jobs → higher yields, usually pressures NQ ▼", "Normalmente: empleo fuerte → rendimientos más altos, presiona al NQ ▼"),
    (r"Usually: weak jobs → rate-cut hopes, often supports NQ ▲", "Normalmente: empleo débil → esperanza de recortes, suele apoyar al NQ ▲"),
    (r"Usually: rising unemployment → rate-cut hopes, often supports NQ ▲", "Normalmente: más desempleo → esperanza de recortes, suele apoyar al NQ ▲"),
    (r"Usually: falling unemployment → higher yields, often pressures NQ ▼", "Normalmente: menos desempleo → rendimientos más altos, suele presionar al NQ ▼"),
    (r"Usually: more claims → softer labor market, often supports NQ ▲", "Normalmente: más solicitudes → mercado laboral más flojo, suele apoyar al NQ ▲"),
    (r"Usually: fewer claims → firm labor market, often pressures NQ ▼", "Normalmente: menos solicitudes → mercado laboral firme, suele presionar al NQ ▼"),
    (r"Usually: mixed for NQ — watch the first 5-min candle", "Normalmente: efecto mixto en el NQ — mira la primera vela de 5 min"),
    (r"MNQ first 5 min:", "MNQ primeros 5 min:"), (r" — no clear reaction", " — sin reacción clara"),
    (r"✅ News move AGREES with the premarket bias", "✅ El movimiento de la noticia COINCIDE con el sesgo de premercado"),
    (r"⚠️ News move went AGAINST the premarket bias (\(.+?\))\. Wait for new structure before trusting the bias\.",
     r"⚠️ El movimiento de la noticia fue EN CONTRA del sesgo de premercado \1. Espera nueva estructura antes de confiar en el sesgo."),
    (r"Premarket bias (\(.+?\)) still stands — the news didn't move price much\.",
     r"El sesgo de premercado \1 sigue en pie — la noticia no movió mucho el precio."),
    (r"\[Headline\]", "[Titular]"),
    # preview warnings
    (r"⚠️ <b>PREVIEW — NY is still open\.</b> This call can change until the 4:00 PM close\. The real Asia brief posts at 5:45 PM\.",
     "⚠️ <b>VISTA PREVIA — NY sigue abierto.</b> Este sesgo puede cambiar hasta el cierre de las 4:00 PM. El informe real de Asia se publica a las 5:45 PM."),
    (r"⚠️ <b>PREVIEW — sent outside 7:45–9:30 AM\.</b> Not today's real premarket call\.",
     "⚠️ <b>VISTA PREVIA — enviado fuera de 7:45–9:30 AM.</b> No es el sesgo real de premercado de hoy."),
    # sections
    (r"1️⃣ HTF bias", "1️⃣ Sesgo HTF"),
    (r"2️⃣ Fibs</b>  \(OTE wick→wick · Manip wick→body\)", "2️⃣ Fibs</b>  (OTE mecha→mecha · Manip mecha→cuerpo)"),
    (r"3️⃣ Limit zones</b> \(2\+ confluences\)", "3️⃣ Zonas para límite</b> (2+ confluencias)"),
    (r"4️⃣ Rules", "4️⃣ Reglas"),
    (r"📍 Levels", "📍 Niveles"),
    (r"📅 Today's US news \(ET\)", "📅 Noticias de EE. UU. hoy (ET)"),
    (r"📅 News during Asia \(ET\)", "📅 Noticias durante Asia (ET)"),
    (r"⚡ Overnight headlines", "⚡ Titulares de la noche"),
    (r"⚡ Headlines since 9:30 AM", "⚡ Titulares desde las 9:30 AM"),
    # fibs
    (r"→ London direction", "→ dirección de Londres"),
    (r"→ premarket direction", "→ dirección del premercado"),
    (r"(?<=</b>) → bias|  → bias", "  → sesgo"),
    (r"no clean leg", "sin tramo claro"),
    (r"✓ = level already reached", "✓ = nivel ya alcanzado"),
    (r"After-London fib points UP\.", "El fib post-Londres apunta ARRIBA."),
    (r"After-London fib points DOWN\.", "El fib post-Londres apunta ABAJO."),
    (r"London fib \(no clean after-London leg yet\) points UP\.",
     "El fib de Londres apunta ARRIBA (aún no hay tramo post-Londres claro)."),
    (r"London fib \(no clean after-London leg yet\) points DOWN\.",
     "El fib de Londres apunta ABAJO (aún no hay tramo post-Londres claro)."),
    (r"HTF agrees (\d+)/(\d+)\.", r"El HTF coincide \1/\2."),
    (r"No clean leg in London or after London — stand aside until one forms\.",
     "No hay tramo claro en Londres ni después — espera a que se forme uno."),
    (r"After-London", "Post-Londres"),
    # bias words
    (r"ASIA BIAS:", "SESGO ASIA:"),
    (r"BIAS:", "SESGO:"),
    (r"BULLISH", "ALCISTA"), (r"BEARISH", "BAJISTA"), (r"NEUTRAL", "NEUTRAL"),
    (r"\(confirmed\)", "(confirmado)"), (r"\(lean\)", "(inclinación)"),
    (r"🎯 Targets hit:", "🎯 Objetivos alcanzados:"),
    (r"🎯 Targets:", "🎯 Objetivos:"),
    (r"Already taken:", "Ya tomados:"),
    (r"⛔ Target side already taken — NO TRADE per checklist\.",
     "⛔ El lado objetivo ya fue tomado — NO OPERAR según la lista."),
    (r"Price now:", "Precio actual:"),
    (r"Close:", "Cierre:"),
    # limit zones / rules
    (r"Limit only with 2\+ confluences\. Market only after structure: level hit → 0\.5 → 0\.618, or clean wick \+ fast reversal\.",
     "Límite solo con 2+ confluencias. A mercado solo tras estructura: nivel tocado → 0.5 → 0.618, o mecha limpia + reversión rápida."),
    (r"Wickless 1H \(targets, keep off your stop\):", "Velas sin mecha 1H (objetivos, lejos de tu stop):"),
    (r"Equal highs \(launchpad / resistance\):", "Máximos iguales (plataforma / resistencia):"),
    (r"Equal lows \(launchpad / support\):", "Mínimos iguales (plataforma / soporte):"),
    # news
    (r"⚠️ High-impact news at (.+?) — no new trades 10 min before\.",
     r"⚠️ Noticia de alto impacto a las \1 — no abras operaciones 10 min antes."),
    (r"🚫 FOMC day — expect chop before 2 PM and a big move after\.",
     "🚫 Día de FOMC — espera rango antes de las 2 PM y un movimiento fuerte después."),
    (r" — expect thin trading or an early close", " — poco volumen o cierre temprano"),
    (r"No medium or high-impact US news today\.", "Hoy no hay noticias de EE. UU. de impacto medio o alto."),
    (r"No high-impact news during Asia tonight\.", "Esta noche no hay noticias de alto impacto durante Asia."),
    (r"⚠️ Couldn't load the calendar — check Forex Factory before trading\.",
     "⚠️ No se pudo cargar el calendario — revisa Forex Factory antes de operar."),
    (r"⚠️ Couldn't load headlines\.", "⚠️ No se pudieron cargar los titulares."),
    (r"Nothing major overnight\.", "Nada importante durante la noche."),
    (r"Nothing major since the open\.", "Nada importante desde la apertura."),
    # asia brief reasons
    (r"NY took BOTH the overnight high and low\. Choppy — wait for Asia to break the NY high or low\.",
     "NY tomó el máximo Y el mínimo nocturno. Mercado errático — espera a que Asia rompa el máximo o mínimo de NY."),
    (r"NY swept the overnight high and closed back in the lower half of the day \(rejection\)\.",
     "NY barrió el máximo nocturno y cerró en la mitad inferior del día (rechazo)."),
    (r"NY swept the overnight low and closed back in the upper half of the day \(rejection\)\.",
     "NY barrió el mínimo nocturno y cerró en la mitad superior del día (rechazo)."),
    (r"NY trended up and closed near the day's high \(continuation\)\.",
     "NY subió en tendencia y cerró cerca del máximo del día (continuación)."),
    (r"NY trended down and closed near the day's low \(continuation\)\.",
     "NY bajó en tendencia y cerró cerca del mínimo del día (continuación)."),
    (r"NY closed mid-range with no clean sweep\. Neutral — wait for Asia to break the NY high or low\.",
     "NY cerró a mitad de rango sin barrida clara. Neutral — espera a que Asia rompa el máximo o mínimo de NY."),
    (r"No NY session data found\.", "No hay datos de la sesión de NY."),
    (r"Price data unavailable this morning\.", "Datos de precio no disponibles esta mañana."),
    (r"Price data unavailable\.", "Datos de precio no disponibles."),
    (r"Not enough overnight data yet\.", "Aún no hay suficientes datos de la noche."),
    # recap
    (r"NY session: open", "Sesión NY: apertura"), (r"→ close", "→ cierre"),
    (r"NY high (\S+) / low (\S+)  \(range", r"NY máx \1 / mín \2  (rango"),
    (r"No NY session data today\.", "Hoy no hay datos de la sesión de NY."),
    (r"No morning bias was recorded today\.", "Hoy no se registró sesgo de la mañana."),
    (r"Morning bias:", "Sesgo de la mañana:"),
    (r"Neutral day — no call to grade\.", "Día neutral — nada que calificar."),
    (r"✅ Bias was RIGHT", "✅ El sesgo ACERTÓ"), (r"❌ Bias was WRONG", "❌ El sesgo FALLÓ"),
    (r"📊 NY bias, last (\d+) graded days: right", r"📊 Sesgo NY, últimos \1 días calificados: acertó"),
    (r"🌏 Asia bias, last (\d+) graded nights: right", r"🌏 Sesgo Asia, últimas \1 noches calificadas: acertó"),
    (r"a target hit", "objetivo alcanzado"),
    (r"Last night's Asia call", "Sesgo de Asia de anoche"),
    (r"✅ right", "✅ acertó"), (r"❌ wrong", "❌ falló"), (r", hit ", ", alcanzó "),
    (r"pts 6–9 PM", "pts 6–9 PM"),
    # level names (after full sentences, so sentences above match first)
    (r"Overnight \(pre-NY\)", "Nocturno (antes de NY)"),
    (r"NY session:", "Sesión NY:"),
    (r"Prev day high", "Máx. día anterior"), (r"Prev day low", "Mín. día anterior"),
    (r"Prev day", "Día anterior"),
    (r"London high", "Máx. Londres"), (r"London low", "Mín. Londres"),
    (r"Asia high", "Máx. Asia"), (r"Asia low", "Mín. Asia"),
    (r"NY high", "Máx. NY"), (r"NY low", "Mín. NY"),
    (r"\bLondon\b", "Londres"),
    (r"PREMIUM \(above today's 50%\)", "PREMIUM (sobre el 50% de hoy)"),
    (r"DISCOUNT \(below today's 50%\)", "DESCUENTO (bajo el 50% de hoy)"),
    # alert tags
    (r"\[US data\]|<b>US data</b>", lambda m: m[0].replace("US data", "Datos EE. UU.")),
    (r"\[Trump / policy\]|<b>Trump / policy</b>", lambda m: m[0].replace("Trump / policy", "Trump / política")),
    (r"\[Geopolitics\]|<b>Geopolitics</b>", lambda m: m[0].replace("Geopolitics", "Geopolítica")),
    (r"\[Big tech\]|<b>Big tech</b>", lambda m: m[0].replace("Big tech", "Grandes tecnológicas")),
    (r"\[Markets\]|<b>Markets</b>", lambda m: m[0].replace("Markets", "Mercados")),
    (r"\[Crypto\]|<b>Crypto</b>", lambda m: m[0].replace("Crypto", "Cripto")),
]


def _translate_many(texts: list[str]) -> list[str]:
    """Machine-translate headline text to Spanish (free Google Translate, no key). Falls back to English."""
    if not texts:
        return []
    import time as _t
    try:
        from deep_translator import GoogleTranslator
        tr = GoogleTranslator(source="en", target="es")
    except Exception as ex:
        print("translate error:", ex, file=sys.stderr)
        return texts
    # One request for everything (the free service allows ~5 requests/second)
    for attempt in range(2):
        try:
            joined = tr.translate("\n".join(texts)) or ""
            parts = [p.strip() for p in joined.split("\n")]
            if len(parts) == len(texts):
                return parts
            break
        except Exception as ex:
            print("translate error:", ex, file=sys.stderr)
            _t.sleep(2 * (attempt + 1))
    # Backup: MyMemory (free, no key; Google often blocks GitHub's servers)
    out = []
    try:
        from deep_translator import MyMemoryTranslator
        mm = MyMemoryTranslator(source="en-US", target="es-ES")
    except Exception as ex:
        print("translate error:", ex, file=sys.stderr)
        return texts
    for t in texts:
        try:
            r = mm.translate(t[:490])
            out.append(r if r and "MYMEMORY WARNING" not in r else t)
        except Exception as ex:
            print("translate error (mymemory):", ex, file=sys.stderr)
            out.append(t)
        _t.sleep(0.3)
    return out


HEADLINE_LINE = re.compile(r"^(• \[[^\]]+\] )(.+)$")


def to_spanish(text: str) -> str:
    lines = text.split("\n")
    # headlines: "• [Tag] Title" lines, and the body line of an alert
    idx, raw = [], []
    for i, ln in enumerate(lines):
        m = HEADLINE_LINE.match(ln)
        if m:
            idx.append(i); raw.append(html.unescape(m[2]))
        elif i == 1 and lines[0].startswith("🚨"):
            idx.append(i); raw.append(html.unescape(ln))
    out = _translate_many(raw)
    for i, t in zip(idx, out):
        m = HEADLINE_LINE.match(lines[i])
        lines[i] = (m[1] + esc(t)) if m else esc(t)
    es = "\n".join(lines)
    for pat, rep in ES:
        es = re.sub(pat, rep, es)
    return es


def bilingual(text: str) -> list[str]:
    """Return the message(s) to post: English + Spanish in one post when it fits."""
    parts = []
    if "en" in LANGS:
        parts.append(text)
    if "es" in LANGS:
        parts.append(to_spanish(text))
    if len(parts) == 1:
        return parts
    joined = parts[0] + "\n\n━━━━━━━━━━━━\n🇪🇸 <b>ESPAÑOL</b>\n\n" + parts[1]
    return [joined] if len(joined) <= 4000 else [parts[0], "🇪🇸 <b>ESPAÑOL</b>\n\n" + parts[1]]


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def px(v: float | None) -> str:
    return "—" if v is None else f"{v:,.2f}"


def fmt_t(dt: datetime) -> str:
    return dt.strftime("%-I:%M %p")


def send(text: str, dry: bool) -> None:
    for msg in bilingual(text):
        _send_one(msg, dry)


def _send_one(text: str, dry: bool) -> None:
    if dry:
        print("\n" + "=" * 60 + "\n" + text + "\n" + "=" * 60)
        return
    import requests
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    # TELEGRAM_CHAT_ID can hold several chats separated by commas
    # (e.g. your private chat and a channel: 1084198113,-1002110144918)
    chats = [c.strip() for c in os.environ["TELEGRAM_CHAT_ID"].split(",") if c.strip()]
    failed = 0
    for chat in chats:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat, "text": text[:4000], "parse_mode": "HTML",
                  "disable_web_page_preview": "true"},
            timeout=20,
        )
        if not r.ok:
            failed += 1
            print(f"Telegram error for chat {chat}:", r.status_code, r.text, file=sys.stderr)
    if failed == len(chats):
        raise RuntimeError("Telegram send failed for every chat")


def market_open(now: datetime) -> bool:
    """CME equity futures: Sun 6 PM → Fri 5 PM ET (ignores holidays)."""
    wd, t = now.weekday(), now.time()
    if wd == 5:
        return False
    if wd == 6:
        return t >= time(18, 0)
    if wd == 4:
        return t < time(17, 0)
    return True


# ───────────────────────── price data ───────────────────────────
def get_bars():
    """5-minute NQ bars in New York time as a list of dicts."""
    import yfinance as yf
    df = yf.Ticker(SYMBOL).history(period="5d", interval="5m", prepost=True)
    if df is None or df.empty:
        raise RuntimeError("No price data from Yahoo")
    df = df.tz_convert(NY)
    return [
        {"t": ts.to_pydatetime(), "o": float(r.Open), "h": float(r.High),
         "l": float(r.Low), "c": float(r.Close)}
        for ts, r in df.iterrows()
    ]


def window(bars, start: datetime, end: datetime):
    return [b for b in bars if start <= b["t"] < end]


def hl(bars):
    if not bars:
        return None
    return {"h": max(b["h"] for b in bars), "l": min(b["l"] for b in bars),
            "o": bars[0]["o"], "c": bars[-1]["c"]}


def direction(s) -> int:
    if not s:
        return 0
    rng = s["h"] - s["l"]
    if rng <= 0 or abs(s["c"] - s["o"]) / rng < CONSOL_RATIO:
        return 0
    return 1 if s["c"] > s["o"] else -1


def trading_day(dt: datetime) -> date:
    """Futures day starts 6 PM ET the evening before."""
    return (dt + timedelta(hours=6)).date()


def at(d: date, t: time) -> datetime:
    return datetime.combine(d, t, NY)


def compute_bias(bars, now: datetime) -> dict:
    today = trading_day(now)
    days = sorted({trading_day(b["t"]) for b in bars if trading_day(b["t"]) < today})
    prev = days[-1] if days else None

    pd_ = hl([b for b in bars if trading_day(b["t"]) == prev]) if prev else None
    on = hl(window(bars, at(today - timedelta(days=1), time(18, 0)), now))
    asia = hl(window(bars, at(today - timedelta(days=1), ASIA[0]), at(today, ASIA[1])))
    lon = hl(window(bars, at(today, LONDON[0]), at(today, LONDON[1])))
    after = window(bars, at(today, LONDON[1]), now)
    last = bars[-1]["c"] if bars else None

    res = {"date": today.isoformat(), "pd": pd_, "on": on, "asia": asia,
           "lon": lon, "last": last, "bias": 0, "lean": True,
           "why": "Not enough overnight data yet.", "targets": []}
    if not (asia and lon):
        return res

    took_ah = lon["h"] > asia["h"]
    took_al = lon["l"] < asia["l"]

    # Core rule: first London extreme taken after 5 AM → bias to the other side
    first = None
    for b in after:
        hi, lo = b["h"] > lon["h"], b["l"] < lon["l"]
        if hi or lo:
            first = ("LH" if hi and not lo else "LL" if lo and not hi
                     else ("LH" if b["c"] < b["o"] else "LL"), b["t"])
            break

    if first and first[0] == "LH":
        res.update(bias=-1, lean=False,
                   why=f"London high was swept at {fmt_t(first[1])} → sellers likely in control.",
                   targets=[("London low", lon["l"]), ("Asia low", asia["l"])])
    elif first and first[0] == "LL":
        res.update(bias=1, lean=False,
                   why=f"London low was swept at {fmt_t(first[1])} → buyers likely in control.",
                   targets=[("London high", lon["h"]), ("Asia high", asia["h"])])
    elif took_ah and took_al:
        res.update(bias=0, why="London took BOTH Asia high and low (search & destroy). Wait for NY to show its hand.")
    elif took_ah:
        if lon["c"] < asia["h"]:
            res.update(bias=-1, why="London swept the Asia high and closed back below it (rejection).",
                       targets=[("Asia low", asia["l"])])
        else:
            res.update(bias=1, why="London broke the Asia high and held above it (continuation).",
                       targets=[("London high", lon["h"])])
    elif took_al:
        if lon["c"] > asia["l"]:
            res.update(bias=1, why="London swept the Asia low and closed back above it (rejection).",
                       targets=[("Asia high", asia["h"])])
        else:
            res.update(bias=-1, why="London broke the Asia low and held below it (continuation).",
                       targets=[("London low", lon["l"])])
    else:
        d = direction(lon)
        if d == 1:
            res.update(bias=1, why="London stayed inside Asia but pushed up.",
                       targets=[("Asia high", asia["h"])])
        elif d == -1:
            res.update(bias=-1, why="London stayed inside Asia but pushed down.",
                       targets=[("Asia low", asia["l"])])
        else:
            res.update(bias=0, why="London stayed inside Asia and went sideways. Consolidation day — wait for the 9:30 open.")

    # Drop targets price has already reached
    if last is not None:
        res["targets"] = [(n, v) for n, v in res["targets"]
                          if (res["bias"] == 1 and v > last) or (res["bias"] == -1 and v < last)]
    return res


# ───────────────────── premarket checklist (Ivan's model) ─────────────────────
def get_htf():
    """1-hour and daily bars (New York time)."""
    import yfinance as yf
    t = yf.Ticker(SYMBOL)
    out = {}
    for key, period, interval in (("h1", "1mo", "60m"), ("d1", "6mo", "1d")):
        df = t.history(period=period, interval=interval, prepost=True)
        if df is None or df.empty:
            out[key] = []
            continue
        if df.index.tz is not None:
            df = df.tz_convert(NY)
        out[key] = [{"t": ts.to_pydatetime(), "o": float(r.Open), "h": float(r.High),
                     "l": float(r.Low), "c": float(r.Close)} for ts, r in df.iterrows()]
    return out


def resample(bars, minutes: int):
    out, cur, key = [], None, None
    for b in bars:
        k = (b["t"].replace(second=0, microsecond=0) - timedelta(minutes=b["t"].minute % minutes))
        if k != key:
            if cur:
                out.append(cur)
            key, cur = k, {"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
        else:
            cur["h"] = max(cur["h"], b["h"]); cur["l"] = min(cur["l"], b["l"]); cur["c"] = b["c"]
    if cur:
        out.append(cur)
    return out


def trend(bars, n: int = 20) -> int:
    """+1 if the last close is above its n-bar EMA, -1 if below."""
    if len(bars) < n:
        return 0
    k, ema = 2 / (n + 1), bars[0]["c"]
    for b in bars[1:]:
        ema = b["c"] * k + ema * (1 - k)
    return 1 if bars[-1]["c"] > ema else -1


def fib_leg(bars, name: str) -> dict | None:
    """Fib a session's leg. Low printed first → up leg (fib low to high); high first → down leg.
    Returns OTE (wick-to-wick) and manipulation (wick-to-body) fibs with -1/-2.5/-4 extensions."""
    if not bars:
        return None
    hi_b = max(bars, key=lambda b: b["h"])
    lo_b = min(bars, key=lambda b: b["l"])
    if hi_b["h"] - lo_b["l"] < MIN_LEG:
        return {"name": name, "dir": 0, "hi": hi_b["h"], "lo": lo_b["l"], "fibs": []}
    up = lo_b["t"] < hi_b["t"]
    if up:
        one = lo_b["l"]
        zeros = (("OTE", hi_b["h"]), ("Manip", max(hi_b["o"], hi_b["c"])))
    else:
        one = hi_b["h"]
        zeros = (("OTE", lo_b["l"]), ("Manip", min(lo_b["o"], lo_b["c"])))
    sign = 1 if up else -1
    fibs = []
    for kind, zero in zeros:
        rng = abs(zero - one)
        if rng < MIN_LEG / 2:
            continue
        fibs.append({
            "kind": kind, "one": one, "zero": zero,
            "ext": [(f"-{k:g}", zero + sign * k * rng) for k in EXT_LEVELS],
            "r50": zero - sign * 0.5 * rng, "r618": zero - sign * 0.618 * rng,
        })
    return {"name": name, "dir": sign, "hi": hi_b["h"], "lo": lo_b["l"],
            "t_hi": hi_b["t"], "t_lo": lo_b["t"], "fibs": fibs}


def levels_hit(leg: dict, later) -> list[str]:
    """Which extension levels of a leg were reached by the bars that came after it."""
    if not leg or not leg["fibs"] or not later:
        return []
    hi = max(b["h"] for b in later); lo = min(b["l"] for b in later)
    hit = []
    for f in leg["fibs"]:
        for lab, v in f["ext"]:
            if (leg["dir"] == 1 and hi >= v) or (leg["dir"] == -1 and lo <= v):
                hit.append(f"{f['kind']} {lab}")
    return hit


def wickless(h1, now: datetime, last: float):
    """Unfilled 1H wickless candles (open = low on a green candle, open = high on a red one)."""
    out = []
    for i, b in enumerate(h1):
        if b["t"] >= now - timedelta(hours=1):
            break
        lvl = None
        if b["c"] > b["o"] and b["o"] - b["l"] <= TICK:
            lvl = b["o"]
        elif b["c"] < b["o"] and b["h"] - b["o"] <= TICK:
            lvl = b["o"]
        if lvl is None:
            continue
        rest = h1[i + 1:]
        if rest and min(x["l"] for x in rest) <= lvl <= max(x["h"] for x in rest):
            continue  # price has traded back through it — filled
        out.append(lvl)
    above = sorted(v for v in out if v > last)[:2]
    below = sorted((v for v in out if v < last), reverse=True)[:2]
    return above, below


def equal_levels(bars, last: float):
    """Equal highs / equal lows from 5m swing points."""
    hs, ls = [], []
    for i in range(2, len(bars) - 2):
        w = bars[i - 2:i + 3]
        if bars[i]["h"] == max(x["h"] for x in w):
            hs.append(bars[i]["h"])
        if bars[i]["l"] == min(x["l"] for x in w):
            ls.append(bars[i]["l"])

    def pairs(vals):
        vals = sorted(vals); out = []
        for a, b in zip(vals, vals[1:]):
            if b - a <= EQ_TOL and not (out and abs(out[-1] - a) <= EQ_TOL):
                out.append(round((a + b) / 2 / TICK) * TICK)
        return out
    eqh = [v for v in pairs(hs) if v > last]
    eql = [v for v in pairs(ls) if v < last]
    return sorted(eqh)[:2], sorted(eql, reverse=True)[:2]


def confluence_zones(legs, last: float):
    """Cluster all fib levels not yet reached; zones where 2+ different fibs line up are limit candidates."""
    pts = []
    for leg in legs:
        if not leg:
            continue
        for f in leg["fibs"]:
            for lab, v in f["ext"]:
                pts.append((v, f"{leg['name']} {f['kind']} {lab}"))
            pts.append((f["r618"], f"{leg['name']} {f['kind']} 0.618"))
    zones = []
    for side in (1, -1):
        cand = sorted([p for p in pts if (p[0] - last) * side > 2], key=lambda p: p[0] * side)
        i = 0
        while i < len(cand):
            grp = [cand[i]]
            j = i + 1
            while j < len(cand) and abs(cand[j][0] - grp[0][0]) <= CONF_TOL:
                grp.append(cand[j]); j += 1
            if len({g[1].split(" ")[0] for g in grp}) >= 2:   # 2+ different fibs
                zones.append({"side": side, "price": sum(g[0] for g in grp) / len(grp),
                              "labels": [g[1] for g in grp]})
            i = j
    up = [z for z in zones if z["side"] == 1][:3]
    dn = [z for z in zones if z["side"] == -1][:3]
    return up, dn


def premarket(bars, htf, now: datetime) -> dict:
    today = trading_day(now)
    y = today - timedelta(days=1)
    asia_b = window(bars, at(y, ASIA[0]), at(today, ASIA[1]))
    lon_b = window(bars, at(today, LONDON[0]), at(today, LONDON[1]))
    aft_b = window(bars, at(today, AFTER_LONDON[0]), now)
    last = bars[-1]["c"] if bars else None
    res = {"date": today.isoformat(), "bias": 0, "lean": True, "targets": [], "last": last,
           "why": "Not enough overnight data yet.", "legs": [], "htf": {}, "taken": [],
           "zones": ([], []), "wickless": ([], []), "eq": ([], []), "no_trade": False}
    if not (asia_b and lon_b and last is not None):
        return res

    asia = fib_leg(asia_b, "Asia")
    lon = fib_leg(lon_b, "London")
    aft = fib_leg(aft_b, "After-London") if aft_b else None
    asia["hit"] = levels_hit(asia, lon_b)
    lon["hit"] = levels_hit(lon, aft_b)
    if aft:
        aft["hit"] = []
    res["legs"] = [l for l in (asia, lon, aft) if l]

    # 1) HTF bias — daily, 1H, 15m
    d1, h1 = htf.get("d1", []), htf.get("h1", [])
    d_done = [b for b in d1 if b["t"].date() < today]
    res["htf"] = {
        "D": (1 if d_done[-1]["c"] > d_done[-1]["o"] else -1) if d_done else 0,
        "1H": trend([b for b in h1 if b["t"] <= now]),
        "15m": trend(resample(bars, 15)),
    }

    # 2) Bias: After-London fib decides; London fib is the fallback (lean)
    lh, ll = hl(lon_b)["h"], hl(lon_b)["l"]
    ah, al = hl(asia_b)["h"], hl(asia_b)["l"]
    if aft and aft["dir"] != 0:
        bias, src, lean = aft["dir"], "After-London fib", False
    elif lon["dir"] != 0:
        bias, src, lean = lon["dir"], "London fib (no clean after-London leg yet)", True
    else:
        bias, src, lean = 0, "", True

    # Which session extremes were already taken after London
    taken = []
    if aft_b:
        ahi, alo = max(b["h"] for b in aft_b), min(b["l"] for b in aft_b)
        for n, v, up in (("London high", lh, 1), ("Asia high", ah, 1), ("London low", ll, -1), ("Asia low", al, -1)):
            if (up == 1 and ahi > v) or (up == -1 and alo < v):
                taken.append(n)
    res["taken"] = taken

    if bias == 1:
        tg = [("London high", lh), ("Asia high", ah)]
    elif bias == -1:
        tg = [("London low", ll), ("Asia low", al)]
    else:
        tg = []
    tg = [(n, v) for n, v in tg if n not in taken and (v - last) * bias > 0]
    tg.sort(key=lambda x: abs(x[1] - last))   # in the order price will reach them
    first_target = "London high" if bias == 1 else "London low"
    res["no_trade"] = bias != 0 and first_target in taken and not tg

    arrow = {1: "▲", -1: "▼", 0: "◆"}
    res.update(bias=bias, lean=lean, targets=tg,
               why=(f"{src} points {'UP' if bias == 1 else 'DOWN'}." if bias else
                    "No clean leg in London or after London — stand aside until one forms."))
    htf_dirs = [v for v in res["htf"].values() if v]
    if bias and htf_dirs:
        agree = sum(1 for v in htf_dirs if v == bias)
        res["why"] += f" HTF agrees {agree}/{len(htf_dirs)}."

    res["zones"] = confluence_zones(res["legs"], last)
    res["wickless"] = wickless(h1, now, last)
    res["eq"] = equal_levels(window(bars, at(y, time(18, 0)), now), last)
    return res


def compute_asia_bias(bars, now: datetime) -> dict:
    """Bias for tonight's Asia window, read from the most recent NY session."""
    ny_days = sorted({b["t"].date() for b in bars
                      if NY_SESSION[0] <= b["t"].time() < NY_SESSION[1] and b["t"] <= now})
    res = {"date": now.date().isoformat(), "bias": 0, "lean": True, "targets": [],
           "why": "No NY session data found.", "ny": None, "pre": None, "pd": None, "last": None}
    if not ny_days:
        return res
    d = ny_days[-1]
    tday = trading_day(at(d, time(12, 0)))
    ny = hl(window(bars, at(d, NY_SESSION[0]), at(d, NY_SESSION[1])))
    pre = hl(window(bars, at(tday - timedelta(days=1), time(18, 0)), at(d, NY_SESSION[0])))
    days = sorted({trading_day(b["t"]) for b in bars if trading_day(b["t"]) < tday})
    pd_ = hl([b for b in bars if trading_day(b["t"]) == days[-1]]) if days else None
    full = hl(window(bars, at(tday - timedelta(days=1), time(18, 0)), at(d, time(17, 0))))
    last = full["c"] if full else None
    res.update(ny=ny, pre=pre, pd=pd_, last=last, day=full)
    if not (ny and pre and full):
        return res

    took_h = ny["h"] > pre["h"]
    took_l = ny["l"] < pre["l"]
    rng = full["h"] - full["l"]
    pos = (last - full["l"]) / rng if rng > 0 else 0.5
    nyd = direction(ny)

    if took_h and took_l:
        res.update(why="NY took BOTH the overnight high and low. Choppy — wait for Asia to break the NY high or low.")
    elif took_h and pos < 0.5:
        res.update(bias=-1, why="NY swept the overnight high and closed back in the lower half of the day (rejection).",
                   targets=[("NY low", ny["l"])] + ([("Prev day low", pd_["l"])] if pd_ else []))
    elif took_l and pos > 0.5:
        res.update(bias=1, why="NY swept the overnight low and closed back in the upper half of the day (rejection).",
                   targets=[("NY high", ny["h"])] + ([("Prev day high", pd_["h"])] if pd_ else []))
    elif pos >= 0.75 and nyd == 1:
        res.update(bias=1, why="NY trended up and closed near the day's high (continuation).",
                   targets=[("NY high", ny["h"])] + ([("Prev day high", pd_["h"])] if pd_ else []))
    elif pos <= 0.25 and nyd == -1:
        res.update(bias=-1, why="NY trended down and closed near the day's low (continuation).",
                   targets=[("NY low", ny["l"])] + ([("Prev day low", pd_["l"])] if pd_ else []))
    else:
        res.update(why="NY closed mid-range with no clean sweep. Neutral — wait for Asia to break the NY high or low.")

    if last is not None:
        res["targets"] = [(n, v) for n, v in res["targets"]
                          if (res["bias"] == 1 and v > last) or (res["bias"] == -1 and v < last)]
    return res


def grade_asia(bars, asia: dict) -> dict | None:
    """Grade a stored Asia bias against its 6–9 PM window."""
    if not asia or asia.get("bias", 0) == 0:
        return None
    d = date.fromisoformat(asia["date"])
    w = hl(window(bars, at(d, ASIA_TRADE[0]), at(d, ASIA_TRADE[1])))
    if not w:
        return None
    b = asia["bias"]
    move = w["c"] - w["o"]
    hit = [n for n, v in asia.get("targets", [])
           if (b == 1 and w["h"] >= v) or (b == -1 and w["l"] <= v)]
    return {"date": asia["date"], "bias": b, "right": (b == 1 and move > 0) or (b == -1 and move < 0),
            "hit": bool(hit), "hit_names": hit, "move": move}


# ───────────────────────── news sources ─────────────────────────
def get_calendar(now: datetime, start: datetime | None = None, end: datetime | None = None,
                 usd_only: bool = True):
    import requests
    r = requests.get(FF_URL, headers=UA, timeout=20)
    r.raise_for_status()
    out = []
    for e in r.json():
        if usd_only and e.get("country") != "USD":
            continue
        try:
            dt = datetime.fromisoformat(e["date"]).astimezone(NY)
        except Exception:
            continue
        if start is None and dt.date() != now.date():
            continue
        if start is not None and not (start <= dt < end):
            continue
        if not usd_only and e.get("country") != "USD" and e.get("impact") != "High":
            continue
        out.append({"t": dt, "title": e.get("title", ""), "impact": e.get("impact", ""),
                    "cc": e.get("country", ""),
                    "f": e.get("forecast", ""), "p": e.get("previous", "")})
    return sorted(out, key=lambda x: x["t"])


def get_headlines():
    import feedparser
    items, seen_links = [], set()
    for url in FEEDS:
        try:
            feed = feedparser.parse(url, agent=UA["User-Agent"])
        except Exception as ex:
            print("feed error", url, ex, file=sys.stderr)
            continue
        for e in feed.entries:
            link = e.get("link") or e.get("id")
            title = (e.get("title") or "").strip()
            if not link or not title or link in seen_links:
                continue
            seen_links.add(link)
            ts = e.get("published_parsed") or e.get("updated_parsed")
            dt = datetime(*ts[:6], tzinfo=ZoneInfo("UTC")).astimezone(NY) if ts else None
            items.append({"id": link, "title": title, "t": dt, "tag": classify_headline(title)})
    return items


# ───────────────────────── news reaction ─────────────────────────
# Which headline words belong to which calendar event, and how NQ usually takes a surprise.
EVENT_KINDS = [
    # (calendar title regex, headline regex, kind)
    (r"\bCPI\b", r"\bCPI\b", "inflation"),
    (r"\bPPI\b", r"\bPPI\b", "inflation"),
    (r"\bPCE\b", r"\bPCE\b", "inflation"),
    (r"Non-Farm|NFP|Payrolls", r"non-?farm|payrolls|\bNFP\b", "jobs"),
    (r"ADP", r"\bADP\b", "jobs"),
    (r"Unemployment Rate", r"unemployment rate", "unemployment"),
    (r"Unemployment Claims|Jobless", r"jobless claims|initial claims", "claims"),
    (r"Retail Sales", r"retail sales", "growth"),
    (r"GDP", r"\bGDP\b", "growth"),
    (r"ISM", r"\bISM\b", "growth"),
    (r"FOMC|Federal Funds|Fed Chair|Powell", r"\bFOMC\b|\bFed\b|Powell|rate decision", "fed"),
]
USUAL = {
    "inflation": {1: ("HOTTER than expected", "hot inflation usually pressures NQ ▼"),
                  -1: ("COOLER than expected", "cool inflation usually supports NQ ▲")},
    "jobs": {1: ("STRONGER than expected", "strong jobs → higher yields, usually pressures NQ ▼"),
             -1: ("WEAKER than expected", "weak jobs → rate-cut hopes, often supports NQ ▲")},
    "unemployment": {1: ("HIGHER than expected", "rising unemployment → rate-cut hopes, often supports NQ ▲"),
                     -1: ("LOWER than expected", "falling unemployment → higher yields, often pressures NQ ▼")},
    "claims": {1: ("HIGHER than expected", "more claims → softer labor market, often supports NQ ▲"),
               -1: ("LOWER than expected", "fewer claims → firm labor market, often pressures NQ ▼")},
    "growth": {1: ("STRONGER than expected", "mixed for NQ — watch the first 5-min candle"),
               -1: ("WEAKER than expected", "mixed for NQ — watch the first 5-min candle")},
}
VS = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*(%|[kKmMbB])?\s*(?:vs\.?|versus)\s*([-+]?\d+(?:\.\d+)?)\s*(%|[kKmMbB])?\s*(?:exp|est|expected|forecast)",
                re.I)
REACT_AFTER = 10     # minutes after the release before posting
REACT_GIVEUP = 60    # stop trying this long after the release
REACT_MIN_MOVE = 15  # NQ points; smaller first-5-min moves count as "no clear reaction"


def get_bars_1m():
    import yfinance as yf
    df = yf.Ticker(SYMBOL).history(period="1d", interval="1m", prepost=True)
    if df is None or df.empty:
        return []
    df = df.tz_convert(NY)
    return [{"t": ts.to_pydatetime(), "o": float(r.Open), "h": float(r.High),
             "l": float(r.Low), "c": float(r.Close)} for ts, r in df.iterrows()]


def event_kind(title: str):
    for cal_re, head_re, kind in EVENT_KINDS:
        if re.search(cal_re, title, re.I):
            return kind, head_re
    return None, None


def find_release_headline(ev: dict, heads):
    kind, head_re = event_kind(ev["title"])
    if not head_re:
        return None
    lo, hi = ev["t"] - timedelta(minutes=3), ev["t"] + timedelta(minutes=30)
    cands = [h for h in heads if h.get("t") and lo <= h["t"] <= hi and re.search(head_re, h["title"], re.I)]
    cands.sort(key=lambda h: (0 if VS.search(h["title"]) else 1, h["t"]))
    return cands[0] if cands else None


def news_reaction(ev: dict, heads, bars1m, morning: dict | None) -> str | None:
    """Build the post-release message, or None if price data isn't there yet."""
    t0 = ev["t"]
    w = [b for b in bars1m if t0 <= b["t"] < t0 + timedelta(minutes=5)]
    if len(w) < 4:
        return None
    move = w[-1]["c"] - w[0]["o"]
    rng_hi, rng_lo = max(b["h"] for b in w), min(b["l"] for b in w)
    d = 0 if abs(move) < REACT_MIN_MOVE else (1 if move > 0 else -1)

    kind, _ = event_kind(ev["title"])
    L = [f"📰 <b>NEWS REACTION</b> — {esc(ev['title'])} ({fmt_t(t0)})", ""]
    h = find_release_headline(ev, heads)
    surprise = None
    if h:
        L.append(f"• [Headline] {esc(h['title'])}")
        m = VS.search(h["title"])
        if m:
            a, e = float(m[1]), float(m[3])
            if a != e:
                surprise = 1 if a > e else -1
            L.append(f"Actual {m[1]}{m[2] or ''} vs {m[3]}{m[4] or ''} expected")
    elif ev.get("f"):
        L.append(f"Forecast was {esc(ev['f'])} — actual number not found in the headlines yet.")
    if surprise is not None and kind in USUAL:
        label, usual = USUAL[kind][surprise]
        L.append(f"→ <b>{label}</b>. Usually: {usual}")
    elif surprise is None and h and VS.search(h["title"]):
        L.append("→ <b>IN LINE</b> with expectations.")

    arrow = {1: "▲", -1: "▼", 0: "◆"}[d]
    L.append(f"MNQ first 5 min: {arrow} {move:+,.2f} pts (H {px(rng_hi)} / L {px(rng_lo)})"
             + ("" if d else " — no clear reaction"))
    mb = (morning or {}).get("bias", 0)
    if mb and d:
        if d == mb:
            L.append(f"✅ News move AGREES with the premarket bias ({ARROW[mb]}).")
        else:
            L.append(f"⚠️ News move went AGAINST the premarket bias ({ARROW[mb]}). "
                     "Wait for new structure before trusting the bias.")
    elif mb:
        L.append(f"Premarket bias ({ARROW[mb]}) still stands — the news didn't move price much.")
    return "\n".join(L)


def check_news_reactions(state: dict, now: datetime, heads, args, errors) -> None:
    today = now.date().isoformat()
    # calendar: fetch at most once an hour (Forex Factory asks for light use)
    c = state.get("cal_cache") or {}
    if c.get("date") != today or now.timestamp() - c.get("fetched", 0) > 3600:
        try:
            evs = get_calendar(now)
            state["cal_cache"] = {"date": today, "fetched": now.timestamp(),
                                  "events": [{**e, "t": e["t"].isoformat()} for e in evs]}
        except Exception as ex:
            errors.append(f"calendar: {ex}")
    evs = [{**e, "t": datetime.fromisoformat(e["t"])} for e in (state.get("cal_cache") or {}).get("events", [])]
    done = set(state.get("reacted", []))
    due = [e for e in evs if e["impact"] == "High"
           and e["t"] + timedelta(minutes=REACT_AFTER) <= now < e["t"] + timedelta(minutes=REACT_GIVEUP)
           and f"{e['t'].isoformat()}|{e['title']}" not in done]
    if not due:
        return
    try:
        bars = get_bars_1m()
    except Exception as ex:
        errors.append(f"1m price: {ex}")
        return
    morning = state.get("morning") if (state.get("morning") or {}).get("date") == today else None
    # events released at the same minute are reported together (e.g. CPI m/m and y/y)
    by_time = {}
    for e in due:
        by_time.setdefault(e["t"], []).append(e)
    for t0, group in by_time.items():
        msg = news_reaction(group[0], heads, bars, morning)
        if msg is None:
            continue  # price data not in yet — try again next check
        if len(group) > 1:
            msg = msg.replace(f"— {esc(group[0]['title'])} ", "— " + esc(" / ".join(g["title"] for g in group)) + " ", 1)
        send(msg, args.dry_run)
        for e in group:
            done.add(f"{e['t'].isoformat()}|{e['title']}")
    state["reacted"] = sorted(done)[-50:]


# ───────────────────────── messages ─────────────────────────────
ARROW = {1: "▲ BULLISH", -1: "▼ BEARISH", 0: "◆ NEUTRAL"}
IMPACT = {"High": "🔴", "Medium": "🟠"}


def morning_text(b: dict, cal, heads, now: datetime, cal_ok: bool = True, heads_ok: bool = True,
                 asia_grade: dict | None = None) -> str:
    A = {1: "▲", -1: "▼", 0: "◆"}
    L = [f"🌅 <b>PHANTOM RADAR — PREMARKET</b> — {now:%a %b %-d}", ""]
    if not (MORNING_AT <= now.time() < MORNING_UNTIL):
        L += ["⚠️ <b>PREVIEW — sent outside 7:45–9:30 AM.</b> Not today's real premarket call.", ""]
    if asia_grade:
        g = asia_grade
        L.append(f"Last night's Asia call ({ARROW[g['bias']]}): " + ("✅ right" if g["right"] else "❌ wrong")
                 + f" ({g['move']:+,.2f} pts 6–9 PM)" + (f", hit {', '.join(g['hit_names'])}" if g["hit_names"] else ""))
        L.append("")

    # 1. HTF
    h = b.get("htf") or {}
    if h:
        L.append("<b>1️⃣ HTF bias</b>  " + "  ".join(f"{k} {A[v]}" for k, v in h.items()))
        L.append("")

    # 2. Fibs
    if b.get("legs"):
        L.append("<b>2️⃣ Fibs</b>  (OTE wick→wick · Manip wick→body)")
        role = {"Asia": "→ London direction", "London": "→ premarket direction", "After-London": "→ bias"}
        for leg in b["legs"]:
            if leg["dir"] == 0:
                L.append(f"<b>{leg['name']}</b> ◆ no clean leg (H {px(leg['hi'])} / L {px(leg['lo'])})")
                continue
            a, z = (leg["lo"], leg["hi"]) if leg["dir"] == 1 else (leg["hi"], leg["lo"])
            L.append(f"<b>{leg['name']} {A[leg['dir']]}</b> {px(a)} → {px(z)}  {role[leg['name']]}")
            for f in leg["fibs"]:
                L.append(f"  {f['kind']}: " + " · ".join(
                    f"{lab} {px(v)}" + (" ✓" if f"{f['kind']} {lab}" in leg.get("hit", []) else "")
                    for lab, v in f["ext"]))
        L.append("✓ = level already reached")
        L.append("")

    # Bias + targets
    tag = "" if b["bias"] == 0 else (" (confirmed)" if not b["lean"] else " (lean)")
    L.append(f"<b>BIAS: {ARROW[b['bias']]}</b>{tag}")
    L.append(esc(b["why"]))
    big = [e for e in cal if e["impact"] == "High" and time(8, 0) <= e["t"].time() <= NY_SESSION[1]]
    if big:
        L.append("⚠️ <b>PROVISIONAL</b> — high-impact news at "
                 + ", ".join(f"{fmt_t(e['t'])} ({esc(e['title'])})" for e in big)
                 + ". Wait for the release; the reaction gets posted ~10 min after.")
    if b["targets"]:
        L.append("🎯 Targets: " + " → ".join(f"{n} {px(v)}" for n, v in b["targets"]))
    if b.get("taken"):
        L.append("Already taken: " + ", ".join(b["taken"]))
    if b.get("no_trade"):
        L.append("⛔ Target side already taken — NO TRADE per checklist.")
    if b["last"] is not None:
        L.append(f"Price now: {px(b['last'])}")

    # 3. Limit zones
    up, dn = b.get("zones", ([], []))
    if up or dn:
        L += ["", "<b>3️⃣ Limit zones</b> (2+ confluences)"]
        for z in up:
            L.append(f"🔺 {px(z['price'])}  ({esc(', '.join(z['labels']))})")
        for z in dn:
            L.append(f"🔻 {px(z['price'])}  ({esc(', '.join(z['labels']))})")
        L.append("Limit only with 2+ confluences. Market only after structure: "
                 "level hit → 0.5 → 0.618, or clean wick + fast reversal.")

    # 4. Rules: wickless + equal highs/lows
    wa, wb = b.get("wickless", ([], []))
    ea, eb = b.get("eq", ([], []))
    if wa or wb or ea or eb:
        L += ["", "<b>4️⃣ Rules</b>"]
        if wa or wb:
            L.append("Wickless 1H (targets, keep off your stop): "
                     + " · ".join([f"▲ {px(v)}" for v in wa] + [f"▼ {px(v)}" for v in wb]))
        if ea:
            L.append("Equal highs (launchpad / resistance): " + " · ".join(px(v) for v in ea))
        if eb:
            L.append("Equal lows (launchpad / support): " + " · ".join(px(v) for v in eb))

    L += ["", "<b>📅 Today's US news (ET)</b>"]
    holiday = [e for e in cal if e["impact"] == "Holiday"]
    important = [e for e in cal if e["impact"] in IMPACT]
    for e in holiday:
        L.append(f"🏖 {esc(e['title'])} — expect thin trading or an early close")
    if important:
        for e in important:
            extra = " | ".join(x for x in (f"f {e['f']}" if e["f"] else "", f"p {e['p']}" if e["p"] else "") if x)
            L.append(f"{IMPACT[e['impact']]} {fmt_t(e['t'])}  {esc(e['title'])}" + (f"  ({esc(extra)})" if extra else ""))
        danger = [e for e in important if e["impact"] == "High"
                  and time(8, 0) <= e["t"].time() <= time(11, 30)]
        if danger:
            L.append(f"⚠️ High-impact news at {', '.join(fmt_t(e['t']) for e in danger)} — no new trades 10 min before.")
        if any(re.search(r"fomc|federal funds", e["title"], re.I) for e in important):
            L.append("🚫 FOMC day — expect chop before 2 PM and a big move after.")
    elif not cal_ok:
        L.append("⚠️ Couldn't load the calendar — check Forex Factory before trading.")
    elif not holiday:
        L.append("No medium or high-impact US news today.")

    L += ["", "<b>⚡ Overnight headlines</b>"]
    since = at(trading_day(now) - timedelta(days=1), time(18, 0))
    hot = [h for h in heads if h["tag"] and h["t"] and h["t"] >= since][:6]
    L += [f"• [{h['tag']}] {esc(h['title'])}" for h in hot] or (
        ["Nothing major overnight."] if heads_ok else ["⚠️ Couldn't load headlines."])
    return "\n".join(L)


def asia_text(b: dict, cal, heads, now: datetime, cal_ok: bool = True, heads_ok: bool = True) -> str:
    L = [f"🌏 <b>PHANTOM RADAR — ASIA</b> — {now:%a %b %-d}", ""]
    if now.weekday() < 5 and now.time() < NY_SESSION[1]:
        L += ["⚠️ <b>PREVIEW — NY is still open.</b> This call can change until the 4:00 PM close. "
              "The real Asia brief posts at 5:45 PM.", ""]
    L.append(f"<b>ASIA BIAS: {ARROW[b['bias']]}</b>" + ("" if b["bias"] == 0 else " (lean)"))
    L.append(esc(b["why"]))
    if b["targets"]:
        L.append("🎯 Targets: " + " → ".join(f"{n} {px(v)}" for n, v in b["targets"]))

    L += ["", "<b>📍 Levels</b>"]
    for name, key in (("NY session", "ny"), ("Overnight (pre-NY)", "pre"), ("Prev day", "pd")):
        s = b.get(key)
        if s:
            L.append(f"{name}: H {px(s['h'])} / L {px(s['l'])}")
    day = b.get("day")
    if day and b["last"] is not None:
        mid = (day["h"] + day["l"]) / 2
        zone = "PREMIUM (above today's 50%)" if b["last"] > mid else "DISCOUNT (below today's 50%)"
        L.append(f"Close: {px(b['last'])} — {zone}")

    L += ["", "<b>📅 News during Asia (ET)</b>"]
    important = [e for e in cal if e["impact"] in IMPACT]
    if important:
        for e in important:
            L.append(f"{IMPACT[e['impact']]} {fmt_t(e['t'])}  {esc(e['cc'])} {esc(e['title'])}")
    elif not cal_ok:
        L.append("⚠️ Couldn't load the calendar — check Forex Factory before trading.")
    else:
        L.append("No high-impact news during Asia tonight.")

    L += ["", "<b>⚡ Headlines since 9:30 AM</b>"]
    since = at(now.date(), NY_SESSION[0])
    hot = [h for h in heads if h["tag"] and h["t"] and h["t"] >= since][:6]
    L += [f"• [{h['tag']}] {esc(h['title'])}" for h in hot] or (
        ["Nothing major since the open."] if heads_ok else ["⚠️ Couldn't load headlines."])
    return "\n".join(L)


def recap_text(bars, state: dict, now: datetime) -> tuple[str, dict | None]:
    today = now.date()
    s = hl(window(bars, at(today, NY_SESSION[0]), at(today, NY_SESSION[1])))
    mb = state.get("morning") if state.get("morning", {}).get("date") == today.isoformat() else None
    L = [f"🌙 <b>PHANTOM RADAR — RECAP</b> — {now:%a %b %-d}", ""]
    if not s:
        return "\n".join(L + ["No NY session data today."]), None

    move = s["c"] - s["o"]
    L.append(f"NY session: open {px(s['o'])} → close {px(s['c'])} ({move:+,.2f} pts)")
    L.append(f"NY high {px(s['h'])} / low {px(s['l'])}  (range {s['h'] - s['l']:,.2f} pts)")

    rec = None
    if not mb:
        L += ["", "No morning bias was recorded today."]
    else:
        bias = mb["bias"]
        L += ["", f"Morning bias: <b>{ARROW[bias]}</b>"]
        if bias == 0:
            L.append("Neutral day — no call to grade.")
        else:
            right = (bias == 1 and move > 0) or (bias == -1 and move < 0)
            hit = [n for n, v in mb.get("targets", [])
                   if (bias == 1 and s["h"] >= v) or (bias == -1 and s["l"] <= v)]
            L.append("✅ Bias was RIGHT" if right else "❌ Bias was WRONG")
            if mb.get("targets"):
                L.append("🎯 Targets hit: " + (", ".join(hit) if hit else "none"))
            rec = {"date": today.isoformat(), "bias": bias, "right": right, "hit": bool(hit)}

    hist = state.get("history", []) + ([rec] if rec else [])
    last20 = [h for h in hist if h][-20:]
    if last20:
        wins = sum(h["right"] for h in last20)
        tg = sum(h.get("hit", False) for h in last20)
        L += ["", f"📊 NY bias, last {len(last20)} graded days: right {wins}/{len(last20)} "
                  f"({wins / len(last20):.0%}), a target hit {tg}/{len(last20)}"]
    ah = state.get("asia_history", [])[-20:]
    if ah:
        aw = sum(h["right"] for h in ah)
        at_ = sum(h.get("hit", False) for h in ah)
        L.append(f"🌏 Asia bias, last {len(ah)} graded nights: right {aw}/{len(ah)} "
                 f"({aw / len(ah):.0%}), a target hit {at_}/{len(ah)}")
    return "\n".join(L), rec


def alert_text(h: dict) -> str:
    when = f" ({fmt_t(h['t'])})" if h["t"] else ""
    return f"🚨 <b>{h['tag']}</b>{when}\n{esc(h['title'])}"


# ─────────────────────────── main ───────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", choices=["morning", "recap", "news", "asia"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--loop", type=float, default=0,
                    help="keep running for this many minutes, checking every --every minutes")
    ap.add_argument("--every", type=float, default=2)
    args = ap.parse_args()

    import time as _t
    state = load_state()
    end = _t.time() + args.loop * 60
    while True:
        try:
            run_once(args, state)
        except Exception as ex:
            print("run error:", ex, file=sys.stderr)
        if not args.dry_run:
            save_state(state)
        if args.force or _t.time() + args.every * 60 > end:
            break
        _t.sleep(args.every * 60)
    return 0


def run_once(args, state: dict) -> None:
    now = datetime.now(NY)
    today = now.date().isoformat()
    weekday = now.weekday() < 5
    errors = []

    # 0) Asia brief — Sun–Thu at 5:45 PM (runs before the market-open check,
    #    because Sunday's brief goes out before the 6 PM reopen)
    want_asia = args.force == "asia" or (
        not args.force and now.weekday() in (6, 0, 1, 2, 3)
        and ASIA_BRIEF_AT <= now.time() < ASIA_BRIEF_UNTIL
        and state.get("asia_sent") != today)
    if want_asia:
        a_heads = []
        try:
            a_heads = get_headlines()
        except Exception as ex:
            errors.append(f"headlines: {ex}")
        try:
            ab = compute_asia_bias(get_bars(), now)
        except Exception as ex:
            errors.append(f"price: {ex}")
            ab = {"date": today, "bias": 0, "lean": True, "targets": [], "why": "Price data unavailable.",
                  "ny": None, "pre": None, "pd": None, "last": None}
        a_ok = True
        try:
            a_cal = get_calendar(now, at(now.date(), time(18, 0)), at(now.date(), time(18, 0)) + timedelta(hours=8),
                                 usd_only=False)
        except Exception as ex:
            errors.append(f"calendar: {ex}")
            a_cal, a_ok = [], False
        send(asia_text(ab, a_cal, a_heads, now, a_ok, bool(a_heads)), args.dry_run)
        state["asia_sent"] = today
        if not args.force:
            state["asia"] = {"date": today, "bias": ab["bias"], "targets": ab["targets"], "graded": False}

    if not args.force and not market_open(now):
        return

    # Headlines are needed by both the alerts and the morning brief
    heads = []
    try:
        heads = get_headlines()
    except Exception as ex:
        errors.append(f"headlines: {ex}")
    heads_ok = bool(heads)

    # 1) Morning brief
    want_morning = args.force == "morning" or (
        not args.force and weekday and MORNING_AT <= now.time() < MORNING_UNTIL
        and state.get("morning_sent") != today)
    if want_morning:
        asia_grade = None
        try:
            bars = get_bars()
            try:
                htf = get_htf()
            except Exception as ex:
                errors.append(f"htf: {ex}")
                htf = {}
            bias = premarket(bars, htf, now)
            a = state.get("asia")
            if a and not a.get("graded") and a["date"] < today:
                asia_grade = grade_asia(bars, a)
                a["graded"] = True
                if asia_grade and not args.force:
                    state.setdefault("asia_history", []).append(
                        {k: asia_grade[k] for k in ("date", "bias", "right", "hit")})
        except Exception as ex:
            errors.append(f"price: {ex}")
            bias = {"bias": 0, "lean": True, "why": "Price data unavailable this morning.",
                    "targets": [], "last": None}
        cal_ok = True
        try:
            cal = get_calendar(now)
        except Exception as ex:
            errors.append(f"calendar: {ex}")
            cal, cal_ok = [], False
        send(morning_text(bias, cal, heads, now, cal_ok, heads_ok, asia_grade), args.dry_run)
        state["morning_sent"] = today
        state["morning"] = {"date": bias.get("date", today), "bias": bias["bias"],
                            "targets": bias["targets"]}

    # 2) Recap
    want_recap = args.force == "recap" or (
        not args.force and weekday and RECAP_AT <= now.time() < RECAP_UNTIL
        and state.get("recap_sent") != today)
    if want_recap:
        try:
            text, rec = recap_text(get_bars(), state, now)
            send(text, args.dry_run)
            if rec and not args.force:
                state.setdefault("history", []).append(rec)
        except Exception as ex:
            errors.append(f"recap: {ex}")
        state["recap_sent"] = today

    # 2b) Reaction to high-impact US releases
    if weekday and not args.force:
        check_news_reactions(state, now, heads, args, errors)

    # 3) Breaking-news alerts
    seen = set(state.get("seen", []))
    if not heads:
        pass  # feeds down this run; try again in 10 minutes
    elif not state.get("initialized") and args.force != "news":
        # First ever run: remember what's already out there, don't flood the phone
        state["seen"] = [h["id"] for h in heads]
        state["initialized"] = True
        print(f"Initialised with {len(heads)} existing headlines.")
    else:
        fresh = [h for h in heads if h["id"] not in seen]
        to_send = [h for h in fresh if h["tag"]] if args.force != "news" else [h for h in heads if h["tag"]]
        to_send.sort(key=lambda h: h["t"] or now)
        for h in to_send[-MAX_ALERTS_PER_RUN:]:
            send(alert_text(h), args.dry_run)
        state["seen"] = state.get("seen", []) + [h["id"] for h in fresh]
        state["initialized"] = True

    for e in errors:
        print(f"WARN {now:%H:%M}", e, file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())

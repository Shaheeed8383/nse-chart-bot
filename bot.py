"""
CreepyTekV2: Telegram stock chart bot for NSE / BSE.

Send a ticker (e.g. RELIANCE, TCS 1h, NIFTY 5m desktop) and the bot replies
with a candlestick chart + automatic support/resistance lines. Buttons under
the chart switch timeframe (5m/10m/15m/30m/1h/1D/1W) and Mobile/Desktop view.
Commands: /chart /quote /levels /watch /unwatch /watchlist /default /help
"""
import asyncio
import datetime as dt
import html
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

from telegram import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup,
                      InputMediaPhoto, Update)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

import charts

BOT_NAME = "CreepyTekV2"
VERSION = "2.0"
IST = ZoneInfo("Asia/Kolkata")

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("creepytek")

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
DEFAULT_TF = os.getenv("DEFAULT_TF", "1d")
DEFAULT_VIEW = os.getenv("DEFAULT_VIEW", "mobile")
WATCH_INTERVAL = int(os.getenv("WATCH_INTERVAL", "300"))  # seconds between watch checks
# Optional: comma-separated chat IDs allowed to use the bot (blank = everyone)
ALLOWED = {int(x) for x in os.getenv("ALLOWED_CHAT_IDS", "").replace(" ", "").split(",") if x}
# Private (1-to-1) messages are ignored unless BLOCK_DMS=0
BLOCK_DMS = os.getenv("BLOCK_DMS", "1") != "0"

TF_BUTTONS = ["5m", "10m", "15m", "1h", "1d", "1w"]
VIEW_WORDS = {"mobile": "mobile", "mob": "mobile", "phone": "mobile", "m": "mobile",
              "desktop": "desktop", "desk": "desktop", "pc": "desktop", "wide": "desktop"}

# In-memory state (resets when the host restarts)
PREFS: dict[int, dict] = {}                 # chat_id -> {"tf": ..., "view": ...}
WATCHES: dict[int, dict[str, float]] = {}   # chat_id -> {symbol: last price seen}
LAST_SEEN: dict[str, float] = {}            # symbol -> last price, shared by all chats

COMMANDS = [
    BotCommand("chart", "Neon chart: /chart RELIANCE 1h desktop"),
    BotCommand("signal", "Momentum score: /signal TCS 1d"),
    BotCommand("pulse", "Market pulse: NIFTY, BANKNIFTY, SENSEX, VIX"),
    BotCommand("find", "Find a stock by name: /find tdpower"),
    BotCommand("scan", "Rank symbols by momentum: /scan TCS INFY"),
    BotCommand("risk", "Position size: /risk CAPITAL RISK% ENTRY STOP [TARGET]"),
    BotCommand("quote", "Live price and day stats: /quote TCS"),
    BotCommand("levels", "Support & resistance: /levels NIFTY 1d"),
    BotCommand("watch", "Alert on level breaks: /watch RELIANCE TCS"),
    BotCommand("unwatch", "Stop watching: /unwatch RELIANCE"),
    BotCommand("watchlist", "Show your watched symbols"),
    BotCommand("default", "Set your default: /default 1h desktop"),
    BotCommand("help", "How to use CreepyTekV2"),
]

HELP = (
    f"⚡ <b>{BOT_NAME}</b> v{VERSION} · neon terminal online\n\n"
    "Send a stock symbol and I'll reply with a neon chart, auto support &amp; resistance, "
    "and a momentum read.\n\n"
    "<b>Chart</b>\n"
    "<code>RELIANCE</code> — daily chart\n"
    "<code>TCS 1h</code> — 1-hour chart\n"
    "<code>NIFTY 5m desktop</code> — 5-min, wide view\n"
    "<code>BSE:500325</code> — BSE code\n\n"
    "<b>Commands</b>\n"
    "/chart SYMBOL [tf] [view] — neon chart\n"
    "/signal SYMBOL [tf] — momentum score 0–100 (BULLISH / NEUTRAL / BEARISH)\n"
    "/pulse — NIFTY, BANKNIFTY, SENSEX and India VIX at a glance\n"
    "/scan SYMBOL… — rank up to 8 symbols by momentum\n"
    "/find NAME — find a stock by company name or ticker (any NSE/BSE listing)\n"
    "/risk CAPITAL RISK% ENTRY STOP [TARGET] — position size and R:R\n"
    "/quote SYMBOL — LTP, change, day high/low, volume\n"
    "/levels SYMBOL [tf] — support &amp; resistance as text\n"
    "/watch SYMBOL… — alert when price breaks a level\n"
    "/unwatch SYMBOL — stop an alert\n"
    "/watchlist — your watched symbols\n"
    "/default [tf] [view] — set your own defaults\n\n"
    "<b>Timeframes:</b> 5m · 10m · 15m · 30m · 1h · 1d · 1w\n"
    "<b>Views:</b> mobile (tall) · desktop (wide)\n"
    "In groups use <code>/c RELIANCE 1h</code> or <code>$RELIANCE</code>."
)


# ---------------------------------------------------------------- helpers
def allowed(update: Update) -> bool:
    chat = update.effective_chat
    if not chat:
        return False
    if chat.type == "private" and BLOCK_DMS:
        return False  # bot only works in groups; private messages are ignored
    return not ALLOWED or chat.id in ALLOWED


def chat_prefs(chat_id: int) -> tuple[str, str]:
    p = PREFS.get(chat_id, {})
    return p.get("tf", DEFAULT_TF), p.get("view", DEFAULT_VIEW)


def keyboard(symbol: str, tf: str, view: str) -> InlineKeyboardMarkup:
    tf_row = [
        InlineKeyboardButton(f"·{t.upper()}·" if t == tf else t.upper(),
                             callback_data=f"c|{symbol}|{t}|{view}")
        for t in TF_BUTTONS
    ]
    view_row = [
        InlineKeyboardButton(("✅ " if view == "mobile" else "") + "📱 Mobile",
                             callback_data=f"c|{symbol}|{tf}|mobile"),
        InlineKeyboardButton(("✅ " if view == "desktop" else "") + "🖥 Desktop",
                             callback_data=f"c|{symbol}|{tf}|desktop"),
        InlineKeyboardButton("🔄 Refresh", callback_data=f"c|{symbol}|{tf}|{view}|r"),
    ]
    return InlineKeyboardMarkup([tf_row[:3], tf_row[3:], view_row])


def parse(text: str, chat_id: int):
    """'TCS 1h desktop' -> ('TCS', '1h', 'desktop'), using this chat's defaults."""
    symbol = None
    tf, view = chat_prefs(chat_id)
    for tok in text.replace(",", " ").split():
        low = tok.lower()
        if low in charts.TF_ALIASES:
            tf = charts.TF_ALIASES[low]
        elif low in VIEW_WORDS:
            view = VIEW_WORDS[low]
        elif symbol is None:
            symbol = tok
    return symbol, tf, view


def market_open_now() -> bool:
    now = dt.datetime.now(IST)
    return now.weekday() < 5 and dt.time(9, 15) <= now.time() <= dt.time(15, 30)


async def build(symbol: str, tf: str, view: str, fresh: bool = False):
    if fresh:
        sym = charts.normalize_symbol(symbol)
        charts._cache.pop((sym, tf), None)
        charts._png_cache.pop((sym, tf, view), None)
    return await asyncio.to_thread(charts.make_chart, symbol, tf, view)


async def reply(update: Update, text: str, **kw):
    return await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, **kw)


async def send_chart(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    if not allowed(update):
        return
    raw, tf, view = parse(text, update.effective_chat.id)
    if not raw:
        await reply(update, HELP)
        return
    await context.bot.send_chat_action(update.effective_chat.id, ChatAction.UPLOAD_PHOTO)
    try:
        png, caption, sym = await build(raw, tf, view)
    except charts.SymbolNotFound:
        await reply(update, f"❌ No data for <b>{html.escape(raw.upper())}</b>. Check the NSE symbol "
                            "(e.g. RELIANCE, HDFCBANK, TATAMOTORS).")
        return
    except charts.RateLimited:
        await reply(update, "⏳ Market data is busy right now (Yahoo rate limit). "
                            "Try again in a minute.")
        return
    except Exception as e:  # network / Yahoo hiccup
        log.exception("chart failed")
        await reply(update, f"⚠️ Couldn't make the chart right now: {html.escape(str(e))[:200]}")
        return
    await update.effective_message.reply_photo(
        photo=png, caption=caption, parse_mode=ParseMode.HTML,
        reply_markup=keyboard(sym, tf, view))


# ---------------------------------------------------------------- handlers
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    await reply(update, HELP + f"\n\n<i>Your chat ID: {update.effective_chat.id}</i>")


async def cmd_chart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_chart(update, context, " ".join(context.args))


async def cmd_signal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    if not context.args:
        await reply(update, "Usage: <code>/signal TCS 1d</code>")
        return
    raw = context.args[0]
    tf = charts.TF_ALIASES.get((context.args[1] if len(context.args) > 1 else "1d").lower(), "1d")
    try:
        s = await asyncio.to_thread(charts.signal, raw, tf)
    except charts.SymbolNotFound:
        await reply(update, f"❌ No data for <b>{html.escape(raw.upper())}</b>.")
        return
    except Exception as e:
        log.exception("signal failed")
        await reply(update, f"⚠️ Signal unavailable: {html.escape(str(e))[:200]}")
        return
    icon = {"BULLISH": "🟢", "BEARISH": "🔴"}.get(s["label"], "🟡")
    filled = max(0, min(10, s["score"] // 10))
    bar = "█" * filled + "░" * (10 - filled)
    near = []
    if s["near_s"]:
        near.append(f"Support ₹{charts._fmt(s['near_s'])} ({(s['near_s'] / s['ltp'] - 1) * 100:+.1f}%)")
    if s["near_r"]:
        near.append(f"Resistance ₹{charts._fmt(s['near_r'])} ({(s['near_r'] / s['ltp'] - 1) * 100:+.1f}%)")
    await reply(
        update,
        f"⚡ <b>{html.escape(s['name'])}</b> · {s['tf'].upper()}\n"
        f"SIGNAL {icon} <b>{s['label']}</b> · {s['score']}/100\n"
        f"<code>{bar}</code>\n"
        f"LTP ₹{charts._fmt(s['ltp'])} · RSI(14) {s['rsi']:.1f}\n"
        f"EMA20 {'above' if s['ema_up'] else 'below'} EMA50 · "
        f"MACD hist {s['macd_hist']:+.2f}\n"
        + ("\n".join(near) + "\n" if near else "")
        + "<i>Model score from trend, momentum and levels. Not investment advice.</i>")


async def cmd_pulse(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    results = await asyncio.to_thread(charts.pulse)
    rows = []
    for name, q in zip(charts.PULSE_SYMBOLS, results):
        if q is None:
            rows.append(f"{name:<10} unavailable")
            continue
        if q["prev"]:
            pct = (q["ltp"] / q["prev"] - 1) * 100
            arrow = "▲" if pct >= 0 else "▼"
            rows.append(f"{q['name']:<10} {charts._fmt(q['ltp']):>10}  {arrow} {pct:+.2f}%")
        else:
            rows.append(f"{q['name']:<10} {charts._fmt(q['ltp']):>10}")
    await reply(update, "⚡ <b>CreepyTek Market Pulse</b>\n<pre>" + "\n".join(rows)
                + "</pre>\n<i>Yahoo Finance, may be delayed</i>")


async def cmd_risk(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Position sizing: /risk CAPITAL RISK% ENTRY STOP [TARGET]. Pure math, no market data."""
    if not allowed(update):
        return
    usage = ("Usage: <code>/risk CAPITAL RISK% ENTRY STOP [TARGET]</code>\n"
             "Example: <code>/risk 500000 1 2450 2420 2510</code>")
    try:
        capital, risk_pct, entry, stop = (float(x.replace(",", "")) for x in context.args[:4])
        target = float(context.args[4].replace(",", "")) if len(context.args) > 4 else None
    except (ValueError, IndexError):
        await reply(update, usage)
        return
    per_share = abs(entry - stop)
    if capital <= 0 or not 0 < risk_pct <= 100 or entry <= 0 or per_share == 0:
        await reply(update, "⚠️ Check the numbers: capital and entry must be above zero, "
                            "risk between 0 and 100, and the stop must differ from entry.")
        return
    risk_amt = capital * risk_pct / 100
    qty = int(risk_amt // per_share)
    side = "LONG" if stop < entry else "SHORT"
    lines = [
        f"⚡ <b>Position size · {side}</b>",
        f"Risk budget: ₹{risk_amt:,.0f} ({risk_pct:g}% of ₹{capital:,.0f})",
        f"Risk per share: ₹{per_share:,.2f}",
        f"<b>Quantity: {qty:,} shares</b>",
        f"Position value: ₹{qty * entry:,.0f} ({qty * entry / capital * 100:.1f}% of capital)",
        f"Loss if stopped out: ₹{qty * per_share:,.0f}",
    ]
    if target is not None and (target - entry) * (1 if side == "LONG" else -1) > 0:
        rr = abs(target - entry) / per_share
        lines.append(f"Reward at target: ₹{qty * abs(target - entry):,.0f} · R:R 1:{rr:.2f}")
    elif target is not None:
        lines.append("⚠️ Target is on the wrong side of entry for this stop.")
    lines.append("<i>Sizing arithmetic only. Not investment advice.</i>")
    await reply(update, "\n".join(lines))


async def cmd_scan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    if not context.args:
        await reply(update, "Usage: <code>/scan RELIANCE TCS INFY HDFCBANK</code> (up to 8)")
        return
    syms = context.args[:8]
    results = await asyncio.to_thread(charts.scan, syms, "1d")
    if not results:
        await reply(update, "❌ None of those symbols returned data.")
        return
    rows = [f"{'SYMBOL':<11}{'SCORE':>6}  {'SIGNAL':<8}{'RSI':>5}"]
    for r in results:
        rows.append(f"{r['name'][:10]:<11}{r['score']:>5}   {r['label']:<8}{r['rsi']:>5.1f}")
    failed = [s.upper() for s in syms if s.upper() not in {r['raw'] for r in results}]
    msg = "⚡ <b>CreepyTek Scan</b> · daily, strongest first\n<pre>" + "\n".join(rows) + "</pre>"
    if failed:
        msg += f"\n❌ No data: {html.escape(', '.join(failed))}"
    msg += "\n<i>Momentum model, not a recommendation.</i>"
    await reply(update, msg)


async def cmd_find(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    if not context.args:
        await reply(update, "Usage: <code>/find tdpower</code> (company name or ticker)")
        return
    query = " ".join(context.args)
    hits = await asyncio.to_thread(charts.find_listings, query)
    if not hits:
        await reply(update, f"❌ No NSE/BSE listing found for <b>{html.escape(query)}</b>.")
        return
    lines = [f"• <code>{html.escape(h['symbol'].split('.')[0])}</code> — {html.escape(h['name'])} "
             f"({h['symbol'].split('.')[-1]})" for h in hits]
    await reply(update, "🔎 <b>Matches</b>\n" + "\n".join(lines)
                + "\nUse any ticker above with /chart, /quote, /signal or /watch.")


async def cmd_quote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    if not context.args:
        await reply(update, "Usage: <code>/quote RELIANCE</code>")
        return
    raw = context.args[0]
    try:
        q = await asyncio.to_thread(charts.quote, raw)
    except charts.SymbolNotFound:
        await reply(update, f"❌ No data for <b>{html.escape(raw.upper())}</b>.")
        return
    except Exception as e:
        log.exception("quote failed")
        await reply(update, f"⚠️ Quote unavailable: {html.escape(str(e))[:200]}")
        return
    change = ""
    if q["prev"]:
        ch = q["ltp"] - q["prev"]
        change = f" {'🟢 ▲' if ch >= 0 else '🔴 ▼'} {ch:+,.2f} ({ch / q['prev'] * 100:+.2f}%)"
    await reply(
        update,
        f"<b>{html.escape(q['name'])}</b>\n"
        f"LTP <b>₹{charts._fmt(q['ltp'])}</b>{change}\n"
        f"Prev close: ₹{charts._fmt(q['prev']) if q['prev'] else '—'}\n"
        f"Day high / low: ₹{charts._fmt(q['high'])} / ₹{charts._fmt(q['low'])}\n"
        f"Volume: {q['volume']:,.0f}\n"
        f"<i>As of {q['when']} IST · Yahoo Finance, may be delayed</i>")


async def cmd_levels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    if not context.args:
        await reply(update, "Usage: <code>/levels NIFTY 1d</code>")
        return
    raw = context.args[0]
    tf = charts.TF_ALIASES.get((context.args[1] if len(context.args) > 1 else DEFAULT_TF).lower(), "1d")
    try:
        name, ltp, sup, res = await asyncio.to_thread(charts.levels, raw, tf)
    except charts.SymbolNotFound:
        await reply(update, f"❌ No data for <b>{html.escape(raw.upper())}</b>.")
        return
    except Exception as e:
        log.exception("levels failed")
        await reply(update, f"⚠️ Levels unavailable: {html.escape(str(e))[:200]}")
        return
    await reply(
        update,
        f"<b>{html.escape(name)}</b> · {tf.upper()} · LTP ₹{charts._fmt(ltp)}\n"
        f"🔴 Resistance: {', '.join(charts._fmt(r) for r in res) or '—'}\n"
        f"🟢 Support: {', '.join(charts._fmt(s) for s in sup) or '—'}\n"
        "<i>Computer-generated levels, not investment advice.</i>")


async def cmd_watch(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    if not context.args:
        await reply(update, "Usage: <code>/watch RELIANCE TCS</code>")
        return
    chat_id = update.effective_chat.id
    items = WATCHES.setdefault(chat_id, {})
    added, failed = [], []
    for raw in context.args[:10]:
        try:
            ltp, _, name = await asyncio.to_thread(charts.watch_check, raw, None)
            sym = charts.normalize_symbol(raw)
            items[sym] = ltp
            LAST_SEEN.setdefault(sym, ltp)
            added.append(f"{html.escape(name)} (₹{charts._fmt(ltp)})")
        except Exception:
            failed.append(html.escape(raw.upper()))
    msg = ""
    if added:
        msg += "👀 Watching: " + ", ".join(added) + f"\nChecks every {WATCH_INTERVAL // 60} min during market hours.\n"
    if failed:
        msg += "❌ Not found: " + ", ".join(failed)
    await reply(update, msg or "Nothing added.")


async def cmd_unwatch(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    if not context.args:
        await reply(update, "Usage: <code>/unwatch RELIANCE</code> (or <code>/unwatch all</code>)")
        return
    items = WATCHES.get(update.effective_chat.id, {})
    if context.args[0].lower() == "all":
        items.clear()
        await reply(update, "🛑 Cleared your watchlist.")
        return
    sym = charts.normalize_symbol(context.args[0])
    if items.pop(sym, None) is not None:
        await reply(update, f"🛑 Stopped watching {html.escape(charts.display_name(sym))}.")
    else:
        await reply(update, "That symbol isn't on your watchlist.")


async def cmd_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    items = WATCHES.get(update.effective_chat.id, {})
    if not items:
        await reply(update, "Your watchlist is empty. Try <code>/watch RELIANCE</code>.")
        return
    lines = [f"• {html.escape(charts.display_name(s))} — last seen ₹{charts._fmt(p)}"
             for s, p in items.items()]
    await reply(update, "<b>Your watchlist</b>\n" + "\n".join(lines))


async def cmd_default(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    chat_id = update.effective_chat.id
    prefs = PREFS.setdefault(chat_id, {})
    if not context.args:
        tf, view = chat_prefs(chat_id)
        await reply(update, f"Your defaults: <b>{tf.upper()}</b> · <b>{view}</b>\n"
                            "Change with <code>/default 1h desktop</code>.")
        return
    for tok in context.args:
        low = tok.lower()
        if low in charts.TF_ALIASES:
            prefs["tf"] = charts.TF_ALIASES[low]
        elif low in VIEW_WORDS:
            prefs["view"] = VIEW_WORDS[low]
    tf, view = chat_prefs(chat_id)
    await reply(update, f"✅ Defaults set: <b>{tf.upper()}</b> · <b>{view}</b>")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    text = (msg.text or "").strip()
    if update.effective_chat.type != "private":
        # in groups only react to $TICKER so normal chat isn't spammed
        if not text.startswith("$"):
            return
    if len(text) > 60:
        return
    await send_chart(update, context, text)


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not allowed(update):
        await q.answer()
        return
    parts = q.data.split("|")
    if len(parts) < 4 or parts[0] != "c":
        await q.answer()
        return
    _, sym, tf, view = parts[:4]
    fresh = len(parts) > 4
    await q.answer(f"Loading {charts.display_name(sym)} {tf.upper()} {view}…")
    try:
        png, caption, sym = await build(sym, tf, view, fresh=fresh)
        await q.edit_message_media(
            InputMediaPhoto(png, caption=caption, parse_mode=ParseMode.HTML),
            reply_markup=keyboard(sym, tf, view))
    except charts.RateLimited:
        await q.message.reply_text("⏳ Market data is busy right now (Yahoo rate limit). "
                                   "Try the button again in a minute.")
    except charts.SymbolNotFound:
        await q.message.reply_text("❌ That chart's data is no longer available.")
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            log.warning("edit failed: %s", e)
    except Exception as e:
        log.exception("button chart failed")
        await q.message.reply_text(f"⚠️ Couldn't update chart: {html.escape(str(e))[:200]}")


# ---------------------------------------------------------- watch alerts
async def watch_loop(app: Application):
    """
    Every WATCH_INTERVAL seconds, alert when a price crosses a support/resistance
    level. Each stock is fetched once per round, however many chats watch it.
    """
    while True:
        await asyncio.sleep(WATCH_INTERVAL)
        if not market_open_now():
            continue
        symbols = sorted({s for items in WATCHES.values() for s in items})
        for sym in symbols:
            try:
                ltp, crossed, name = await asyncio.to_thread(
                    charts.watch_check, sym, LAST_SEEN.get(sym))
            except Exception:
                log.exception("watch check failed for %s", sym)
                continue
            LAST_SEEN[sym] = ltp
            for chat_id, items in list(WATCHES.items()):
                if sym not in items:
                    continue
                items[sym] = ltp
                for kind, level, direction in crossed:
                    icon = "🔴" if kind == "resistance" else "🟢"
                    try:
                        await app.bot.send_message(
                            chat_id,
                            f"⚡ <b>{BOT_NAME} ALERT</b>: {html.escape(name)} {direction} through "
                            f"{kind} {icon} ₹{charts._fmt(level)}\nLTP ₹{charts._fmt(ltp)}",
                            parse_mode=ParseMode.HTML)
                    except Exception:
                        log.exception("alert send failed for chat %s", chat_id)


async def post_init(app: Application):
    await app.bot.set_my_commands(COMMANDS)
    app.create_task(watch_loop(app))
    log.info("%s v%s ready", BOT_NAME, VERSION)


# ------------------------------------------------- keep-alive web endpoint
def start_health_server():
    """Free hosts (Render/Koyeb) need an open web port. Ping '/' to keep it awake."""
    port = os.getenv("PORT")
    if not port:
        return

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(f"{BOT_NAME} is running".encode())

        def do_HEAD(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("0.0.0.0", int(port)), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("health server on port %s", port)


def main():
    if not TOKEN:
        raise SystemExit("Set the BOT_TOKEN environment variable (from @BotFather).")
    start_health_server()
    app = (Application.builder().token(TOKEN).concurrent_updates(True)
           .post_init(post_init).build())
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler(["c", "chart"], cmd_chart))
    app.add_handler(CommandHandler("signal", cmd_signal))
    app.add_handler(CommandHandler("pulse", cmd_pulse))
    app.add_handler(CommandHandler("find", cmd_find))
    app.add_handler(CommandHandler("scan", cmd_scan))
    app.add_handler(CommandHandler("risk", cmd_risk))
    app.add_handler(CommandHandler("quote", cmd_quote))
    app.add_handler(CommandHandler("levels", cmd_levels))
    app.add_handler(CommandHandler("watch", cmd_watch))
    app.add_handler(CommandHandler("unwatch", cmd_unwatch))
    app.add_handler(CommandHandler("watchlist", cmd_watchlist))
    app.add_handler(CommandHandler("default", cmd_default))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    log.info("%s starting", BOT_NAME)
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

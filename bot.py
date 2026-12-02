"""
NSE Chart Bot for Telegram.

Send a ticker (e.g. RELIANCE, TCS 1h, NIFTY 5m desktop) and the bot replies
with a candlestick chart + automatic support/resistance lines. Buttons under
the chart switch timeframe (5m/10m/15m/1h/1D/1W) and Mobile/Desktop view.
"""
import asyncio
import html
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

import charts

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("nsebot")

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
DEFAULT_TF = os.getenv("DEFAULT_TF", "1d")
DEFAULT_VIEW = os.getenv("DEFAULT_VIEW", "mobile")
# Optional: comma-separated chat IDs allowed to use the bot (blank = everyone)
ALLOWED = {int(x) for x in os.getenv("ALLOWED_CHAT_IDS", "").replace(" ", "").split(",") if x}

TF_BUTTONS = ["5m", "10m", "15m", "1h", "1d", "1w"]
VIEW_WORDS = {"mobile": "mobile", "mob": "mobile", "phone": "mobile", "m": "mobile",
              "desktop": "desktop", "desk": "desktop", "pc": "desktop", "wide": "desktop"}

HELP = (
    "📈 <b>NSE Chart Bot</b>\n\n"
    "Send a stock symbol and I'll reply with a chart with auto support & resistance.\n\n"
    "<b>Examples</b>\n"
    "<code>RELIANCE</code> — daily chart\n"
    "<code>TCS 1h</code> — 1-hour chart\n"
    "<code>NIFTY 5m desktop</code> — 5-min, wide view\n"
    "<code>BANKNIFTY 10m</code>\n"
    "<code>BSE:500325</code> — BSE code\n\n"
    "<b>Timeframes:</b> 5m · 10m · 15m · 30m · 1h · 1d · 1w\n"
    "<b>Views:</b> mobile (tall) · desktop (wide)\n\n"
    "In groups use <code>/c RELIANCE 1h</code> or <code>$RELIANCE</code>.\n"
    "Tap the buttons under any chart to change timeframe or view."
)


def allowed(update: Update) -> bool:
    return not ALLOWED or (update.effective_chat and update.effective_chat.id in ALLOWED)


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


def parse(text: str):
    """'TCS 1h desktop' -> ('TCS', '1h', 'desktop')"""
    symbol, tf, view = None, DEFAULT_TF, DEFAULT_VIEW
    for tok in text.replace(",", " ").split():
        low = tok.lower()
        if low in charts.TF_ALIASES:
            tf = charts.TF_ALIASES[low]
        elif low in VIEW_WORDS:
            view = VIEW_WORDS[low]
        elif symbol is None:
            symbol = tok
    return symbol, tf, view


async def build(symbol: str, tf: str, view: str, fresh: bool = False):
    if fresh:
        charts._cache.pop((charts.normalize_symbol(symbol), tf), None)
    return await asyncio.to_thread(charts.make_chart, symbol, tf, view)


async def send_chart(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    if not allowed(update):
        return
    raw, tf, view = parse(text)
    if not raw:
        await update.effective_message.reply_text(HELP, parse_mode=ParseMode.HTML)
        return
    await context.bot.send_chat_action(update.effective_chat.id, ChatAction.UPLOAD_PHOTO)
    try:
        png, caption, sym = await build(raw, tf, view)
    except charts.SymbolNotFound:
        await update.effective_message.reply_text(
            f"❌ No data for <b>{html.escape(raw.upper())}</b>. Check the NSE symbol "
            "(e.g. RELIANCE, HDFCBANK, TATAMOTORS).", parse_mode=ParseMode.HTML)
        return
    except Exception as e:  # network / Yahoo hiccup
        log.exception("chart failed")
        await update.effective_message.reply_text(f"⚠️ Couldn't make the chart right now: {html.escape(str(e))[:200]}")
        return
    await update.effective_message.reply_photo(
        photo=png, caption=caption, parse_mode=ParseMode.HTML,
        reply_markup=keyboard(sym, tf, view))


# ---------------------------------------------------------------- handlers
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        HELP + f"\n\n<i>Your chat ID: {update.effective_chat.id}</i>", parse_mode=ParseMode.HTML)


async def cmd_chart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_chart(update, context, " ".join(context.args))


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
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            log.warning("edit failed: %s", e)
    except Exception as e:
        log.exception("button chart failed")
        await q.message.reply_text(f"⚠️ Couldn't update chart: {html.escape(str(e))[:200]}")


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
            self.wfile.write(b"NSE chart bot is running")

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
    app = Application.builder().token(TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler(["c", "chart"], cmd_chart))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    log.info("bot started")
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

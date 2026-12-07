# CreepyTekV2 (NSE / BSE Telegram chart bot)

Send a stock symbol and CreepyTekV2 replies with a candlestick chart, automatic
support (green) and resistance (red) lines, EMA 20/50, volume and the last price.
Everything is free. Data comes from Yahoo Finance and can be delayed by about 15 minutes.

## Commands

| Command | What it does | Example |
|---|---|---|
| `/chart SYMBOL [tf] [view]` (or just send `SYMBOL`) | Candlestick chart with S/R lines | `/chart TCS 1h desktop` |
| `/signal SYMBOL [tf]` | Momentum score 0–100 from EMA trend, RSI(14), MACD and price vs EMA20 (BULLISH / NEUTRAL / BEARISH) | `/signal TCS 1d` |
| `/scan SYMBOL…` | Rank up to 8 symbols by momentum score | `/scan RELIANCE TCS INFY` |
| `/pulse` | NIFTY, BANKNIFTY, SENSEX and India VIX at a glance | `/pulse` |
| `/risk CAPITAL RISK% ENTRY STOP [TARGET]` | Position size, loss at stop, reward and R:R (no market data needed) | `/risk 500000 1 2450 2420 2510` |
| `/quote SYMBOL` | LTP, change vs previous close, day high/low, volume | `/quote RELIANCE` |
| `/levels SYMBOL [tf]` | Support and resistance as text | `/levels NIFTY 1d` |
| `/watch SYMBOL…` | Alert when price moves through a support/resistance level (up to 10 symbols) | `/watch RELIANCE TCS` |
| `/unwatch SYMBOL` or `/unwatch all` | Stop alerts | `/unwatch TCS` |
| `/watchlist` | Show watched symbols | `/watchlist` |
| `/default [tf] [view]` | Set your own default timeframe and view | `/default 1h desktop` |
| `/help` | Show the command list | `/help` |

**Timeframes:** 5m · 10m · 15m · 30m · 1h · 1d · 1w
**Views:** mobile (tall) · desktop (wide)
**Symbols:** NSE names (`RELIANCE`), BSE codes (`BSE:500325`), indices (`NIFTY`, `BANKNIFTY`, `SENSEX`, `FINNIFTY`, `MIDCPNIFTY`, `NIFTYIT`, `INDIAVIX`).
Any other listed stock works. If a ticker has no data, the bot searches Yahoo for the listing (for example `TDPOWER` resolves to `TDPOWERSYS.NS`). Use `/find NAME` to see the matches.
**Groups:** use `/c RELIANCE 1h` or `$RELIANCE`. The bot ignores other group chatter.

Watch checks run every 5 minutes (set with `WATCH_INTERVAL`, in seconds) during NSE market hours, Monday to Friday, 09:15 to 15:30 IST.

## Setup

1. **Create the bot** in Telegram: open @BotFather, send `/newbot`, and copy the token.
2. **Host it free on Render:** New → Web Service → connect this GitHub repo.
   - Runtime: Python
   - Build command: `pip install -r requirements.txt`
   - Start command: `python bot.py`
   - Instance type: Free
   - Environment variable: `BOT_TOKEN` = your token
3. **Keep it awake:** Render's free tier sleeps after 15 minutes without web traffic. Create a free UptimeRobot account and add an HTTP monitor for your Render URL, checking every 5 minutes.
4. **Run on your laptop instead:**
   ```
   pip install -r requirements.txt
   export BOT_TOKEN="your-token"      # Windows PowerShell: $env:BOT_TOKEN="your-token"
   python bot.py
   ```

## Optional settings (environment variables)

| Name | Meaning | Default |
|---|---|---|
| `BOT_TOKEN` | Telegram token from @BotFather (required) | — |
| `DEFAULT_TF` | Timeframe when none is typed | `1d` |
| `DEFAULT_VIEW` | `mobile` or `desktop` | `mobile` |
| `ALLOWED_CHAT_IDS` | Comma-separated chat IDs allowed to use the bot. Send `/start` to see yours. | everyone |
| `WATCH_INTERVAL` | Seconds between watch checks | `300` |
| `BLOCK_DMS` | `1` ignores private (1-to-1) messages so the bot works only in groups. Set `0` to allow DMs. | `1` |

## Notes

- Watchlists and `/default` settings are kept in memory. A restart (for example, a Render free-tier redeploy) clears them.
- Run only one copy of the bot per token, or Telegram returns a "Conflict" error.
- The 10-minute chart is built by joining 5-minute candles from 09:15. Yahoo has no 10-minute data.
- If charts stop working after an update, run `pip install -U yfinance`. Yahoo sometimes changes its site.
- Support and resistance levels are computer-generated and are not investment advice.

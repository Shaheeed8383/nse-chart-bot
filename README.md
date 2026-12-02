# NSE Chart Bot (Telegram)

Send a stock symbol and the bot replies with a candlestick chart. The chart includes:
- **Automatic support (green) and resistance (red) lines**, with their prices marked
- EMA 20 and EMA 50 lines, volume, and the last price
- Buttons to switch the timeframe: **5m · 10m · 15m · 1H · 1D · 1W**
- Buttons to switch the view: **📱 Mobile** (tall) or **🖥 Desktop** (wide), plus 🔄 Refresh

Everything here is free. Data comes from Yahoo Finance and can be delayed by about 15 minutes.

## How to use it in Telegram
| You send | You get |
|---|---|
| `RELIANCE` | Daily chart, mobile view |
| `TCS 1h` | 1-hour chart |
| `NIFTY 5m desktop` | 5-minute chart, wide view |
| `BANKNIFTY 10m` | 10-minute chart |
| `BSE:500325` | Chart for a BSE code |
| `/c HDFCBANK 15m` or `$HDFCBANK` | Use one of these in **groups** |

Index names that work: NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX, NIFTYIT, INDIAVIX.

---

## Step 1: Create the bot (2 minutes)
1. In Telegram, open **@BotFather** and send `/newbot`.
2. Choose a name and a username that ends in `bot`.
3. Copy the **token** it gives you. It looks like `123456:ABC-xyz…`. Keep it private.

## Step 2 (option A): Host free on Render
1. Create a free account at **github.com**. Make a new repository and upload all the files in this folder.
2. Create a free account at **render.com** and sign in with GitHub.
3. Click **New → Web Service** and pick your repository. Use these settings:
   - Runtime: **Python**
   - Build command: `pip install -r requirements.txt`
   - Start command: `python bot.py`
   - Instance type: **Free**
4. Under **Environment**, add `BOT_TOKEN` and paste your token as its value.
5. Click **Deploy**. When the log shows `bot started`, send `RELIANCE` to your bot.

**Keep it awake:** Render's free tier goes to sleep after 15 minutes with no web visits. To prevent that:
- Create a free account at **uptimerobot.com**.
- Add an **HTTP monitor** for your Render URL (for example `https://nse-chart-bot.onrender.com`) that checks every **5 minutes**.

## Step 2 (option B): Run on your own laptop
```bash
pip install -r requirements.txt
# Windows (PowerShell):  $env:BOT_TOKEN="your-token"
# Mac/Linux:             export BOT_TOKEN="your-token"
python bot.py
```
The bot works only while the laptop is on and this window stays open.

## Optional settings (environment variables)
| Name | Meaning | Default |
|---|---|---|
| `DEFAULT_TF` | Timeframe used when none is typed | `1d` |
| `DEFAULT_VIEW` | `mobile` or `desktop` | `mobile` |
| `ALLOWED_CHAT_IDS` | Comma-separated chat IDs. Only these chats can use the bot. Send `/start` to see your ID. | everyone |

## Using it in a group
Add the bot to the group. Then use `/c SYMBOL` or `$SYMBOL`. The bot ignores normal messages in groups so it won't flood the chat.

## How support and resistance are found
The bot finds swing highs and swing lows on the visible candles. It groups nearby swings into price zones, using about 0.6× ATR as the zone width. It then shows up to 3 levels above the price (resistance) and 3 below (support), preferring zones the price touched 2 or more times. These levels are computer-generated and are not investment advice.

## Notes
- The 10-minute chart is made by joining 5-minute candles from 09:15. Yahoo doesn't offer 10-minute data directly.
- Yahoo limits how much intraday history it gives. The bot already uses windows that stay inside those limits.
- If charts stop working after an update, run `pip install -U yfinance`. Yahoo sometimes changes its site.
- Run only **one** copy of the bot at a time. Two copies with the same token will cause a "Conflict" error.

"""
Chart engine: fetches NSE/BSE data from Yahoo Finance, finds support /
resistance levels automatically, and renders a candlestick chart PNG.
"""
import io
import threading
import time

import matplotlib

matplotlib.use("Agg")  # no screen needed (servers)
import matplotlib.transforms as mtransforms
import mplfinance as mpf
import numpy as np
import pandas as pd
import yfinance as yf

# ---------------------------------------------------------------- symbols
INDEX_ALIASES = {
    "NIFTY": "^NSEI",
    "NIFTY50": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "NIFTYBANK": "^NSEBANK",
    "SENSEX": "^BSESN",
    "FINNIFTY": "NIFTY_FIN_SERVICE.NS",
    "MIDCPNIFTY": "NIFTY_MID_SELECT.NS",
    "NIFTYIT": "^CNXIT",
    "NIFTYAUTO": "^CNXAUTO",
    "NIFTYPHARMA": "^CNXPHARMA",
    "NIFTYMETAL": "^CNXMETAL",
    "INDIAVIX": "^INDIAVIX",
    "VIX": "^INDIAVIX",
}


class SymbolNotFound(Exception):
    pass


def normalize_symbol(text: str) -> str:
    """'reliance' -> 'RELIANCE.NS', 'BSE:TCS' -> 'TCS.BO', 'nifty' -> '^NSEI'."""
    s = text.strip().upper().lstrip("$#").replace(" ", "")
    if s.startswith("NSE:"):
        s = s[4:]
    elif s.startswith("BSE:"):
        return s[4:] + ".BO"
    if s in INDEX_ALIASES:
        return INDEX_ALIASES[s]
    if s.startswith("^") or s.endswith(".NS") or s.endswith(".BO"):
        return s
    return s + ".NS"


def display_name(symbol: str) -> str:
    for k, v in INDEX_ALIASES.items():
        if v == symbol:
            return k
    return symbol.replace(".NS", "").replace(".BO", " (BSE)")


# ------------------------------------------------------------- timeframes
# bars = how many candles to show (mobile, desktop)
TIMEFRAMES = {
    "5m": dict(interval="5m", period="5d", resample=None, bars=(70, 150)),
    "10m": dict(interval="5m", period="1mo", resample="10min", bars=(70, 150)),
    "15m": dict(interval="15m", period="1mo", resample=None, bars=(70, 150)),
    "30m": dict(interval="30m", period="1mo", resample=None, bars=(70, 150)),
    "1h": dict(interval="60m", period="3mo", resample=None, bars=(70, 150)),
    "1d": dict(interval="1d", period="2y", resample=None, bars=(90, 180)),
    "1w": dict(interval="1wk", period="10y", resample=None, bars=(80, 160)),
}
INTRADAY = {"5m", "10m", "15m", "30m", "1h"}

TF_ALIASES = {
    "5": "5m", "5m": "5m", "5min": "5m",
    "10": "10m", "10m": "10m", "10min": "10m",
    "15": "15m", "15m": "15m", "15min": "15m",
    "30": "30m", "30m": "30m", "30min": "30m",
    "60": "1h", "60m": "1h", "1h": "1h", "h": "1h", "hour": "1h", "1hr": "1h",
    "1d": "1d", "d": "1d", "day": "1d", "daily": "1d", "1day": "1d",
    "1w": "1w", "w": "1w", "week": "1w", "weekly": "1w", "1wk": "1w",
}

# ------------------------------------------------- symbol lookup (any NSE/BSE stock)
# Short names that Yahoo lists under a longer ticker. Extend freely.
KNOWN_ALIASES = {
    "TDPOWER": "TDPOWERSYS.NS",
}
ALIAS_CACHE: dict = {}  # symbol -> resolved Yahoo symbol, or None if nothing matched


def search_listings(query: str) -> list:
    """Yahoo search for NSE/BSE listings matching a name or ticker."""
    try:
        quotes = yf.Search(query, max_results=10).quotes or []
    except Exception:
        return []
    out = []
    for q in quotes:
        sym = q.get("symbol", "")
        if sym.endswith((".NS", ".BO")):
            out.append({"symbol": sym,
                        "name": q.get("shortname") or q.get("longname") or sym,
                        "type": q.get("quoteType", "")})
    return out


def _find_alt(symbol: str):
    """Best Yahoo symbol for a ticker that returned no data, or None."""
    if symbol in ALIAS_CACHE:
        return ALIAS_CACHE[symbol]
    alt = None
    base = symbol.replace(".NS", "").replace(".BO", "")
    if not symbol.startswith("^") and base:
        if base in KNOWN_ALIASES:
            alt = KNOWN_ALIASES[base]
        else:
            # accept only listings whose ticker starts with what the user typed
            hits = [h for h in search_listings(base)
                    if h["symbol"].split(".")[0].upper().startswith(base)]
            hits.sort(key=lambda h: (not h["symbol"].endswith(".NS"),))
            alt = hits[0]["symbol"] if hits else None
    ALIAS_CACHE[symbol] = alt
    return alt


def find_listings(query: str) -> list:
    """For /find: matching NSE/BSE listings, NSE first."""
    hits = search_listings(query.strip())
    hits.sort(key=lambda h: (not h["symbol"].endswith(".NS"),))
    return hits[:8]


# --------------------------------------------------------------- fetching
_cache: dict = {}
CACHE_SECONDS = 60
RATE_LIMIT_RETRIES = 3


class RateLimited(Exception):
    """Yahoo is throttling this server. Try again shortly."""


def _history_with_retry(symbol: str, cfg: dict):
    """Yahoo throttles bursts. Back off and retry a few times before giving up."""
    delay = 2.0
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            return yf.Ticker(symbol).history(
                period=cfg["period"], interval=cfg["interval"], auto_adjust=False)
        except Exception as e:
            msg = str(e).lower()
            limited = "rate" in msg or "too many" in msg or "429" in msg
            if not limited:
                raise
            if attempt == RATE_LIMIT_RETRIES:
                raise RateLimited(symbol) from e
            time.sleep(delay)
            delay *= 2
    raise RateLimited(symbol)


def fetch(symbol: str, tf: str, _alias: bool = False) -> pd.DataFrame:
    if not _alias and ALIAS_CACHE.get(symbol):
        symbol = ALIAS_CACHE[symbol]
    key = (symbol, tf)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]

    cfg = TIMEFRAMES[tf]
    df = _history_with_retry(symbol, cfg)
    if df is None or df.empty:
        alt = None if _alias else _find_alt(symbol)
        if alt and alt != symbol:
            return fetch(alt, tf, _alias=True)
        raise SymbolNotFound(symbol)
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()

    if cfg["resample"]:
        # NSE opens 09:15, so shift 10-min buckets by 5 min (09:15, 09:25 ...)
        df = (
            df.resample(cfg["resample"], offset="5min")
            .agg({"Open": "first", "High": "max", "Low": "min",
                  "Close": "last", "Volume": "sum"})
            .dropna()
        )
    if df.empty:
        raise SymbolNotFound(symbol)

    _cache[key] = (time.time(), df)
    return df


# ---------------------------------------------------- support / resistance
def _atr(df: pd.DataFrame, n: int = 14) -> float:
    prev = df["Close"].shift()
    tr = pd.concat(
        [df["High"] - df["Low"], (df["High"] - prev).abs(), (df["Low"] - prev).abs()],
        axis=1,
    ).max(axis=1)
    v = tr.rolling(n).mean().iloc[-1]
    if not np.isfinite(v) or v <= 0:
        v = float(df["Close"].iloc[-1]) * 0.01
    return float(v)


def find_levels(df: pd.DataFrame, max_each: int = 3):
    """
    Swing-high / swing-low pivots, clustered into price zones.
    A zone touched 2+ times counts as 'strong'. Returns the nearest strong
    supports below and resistances above the last price.
    """
    highs, lows = df["High"].values, df["Low"].values
    n = len(df)
    w = max(2, n // 30)  # pivot half-width scales with number of candles
    pivots = []
    for i in range(w, n - w):
        if highs[i] == highs[i - w:i + w + 1].max():
            pivots.append(highs[i])
        if lows[i] == lows[i - w:i + w + 1].min():
            pivots.append(lows[i])
    # also respect the visible extremes
    pivots += [highs.max(), lows.min()]
    pivots.sort()

    atr = _atr(df)
    tol = atr * 0.6
    clusters: list[list[float]] = []
    for p in pivots:
        if clusters and p - np.mean(clusters[-1]) <= tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    levels = [(float(np.mean(c)), len(c)) for c in clusters]

    price = float(df["Close"].iloc[-1])
    gap = atr * 0.15  # ignore a level sitting right on the current price

    def pick(cands, reverse):
        cands = sorted(cands, key=lambda x: abs(price - x[0]))
        strong = [c for c in cands if c[1] >= 2]
        weak = [c for c in cands if c[1] < 2]
        chosen = (strong + weak)[:max_each]
        return sorted([c[0] for c in chosen], reverse=reverse)

    supports = pick([l for l in levels if l[0] < price - gap], reverse=True)
    resistances = pick([l for l in levels if l[0] > price + gap], reverse=False)
    return supports, resistances


# ---------------------------------------------------------------- drawing
# CreepyTek neon theme
BG = "#05070d"
GRID = "#14213d"
TEXT = "#9fe8ff"
GREEN = "#00ffa3"
RED = "#ff2e63"
SUPPORT = "#3f9e72"   # muted sea green for support lines
RESISTANCE = "#c8604f"  # muted clay red for resistance lines
CYAN = "#00e5ff"      # EMA20
MAGENTA = "#ff00ff"   # EMA50
LIME = "#c6ff00"      # EMA9

_mc = mpf.make_marketcolors(up=GREEN, down=RED, edge="inherit", wick="inherit",
                            volume={"up": "#00ffa340", "down": "#ff2e6340"})
STYLE = mpf.make_mpf_style(
    base_mpf_style="nightclouds",
    marketcolors=_mc,
    facecolor=BG,
    figcolor=BG,
    edgecolor=GRID,
    gridcolor=GRID,
    gridstyle=":",
    rc={"axes.labelcolor": TEXT, "xtick.color": TEXT, "ytick.color": TEXT,
        "font.size": 10, "axes.titlecolor": TEXT},
)


def _fmt(x: float) -> str:
    return f"{x:,.2f}" if x < 10000 else f"{x:,.0f}"


_png_cache: dict = {}   # (symbol, tf, view) -> (time, result); shared by all chats
PNG_CACHE_SECONDS = 60
PNG_CACHE_MAX = 200
# matplotlib is not thread-safe; only one chart is drawn at a time
_render_lock = threading.Lock()


def make_chart(raw_symbol: str, tf: str = "1d", view: str = "mobile"):
    """Returns (png_bytes, caption_html, normalized_symbol)."""
    symbol = normalize_symbol(raw_symbol)
    tf = TF_ALIASES.get(tf.lower(), tf) if tf else "1d"
    if tf not in TIMEFRAMES:
        tf = "1d"
    view = "desktop" if view == "desktop" else "mobile"

    key = (symbol, tf, view)
    hit = _png_cache.get(key)
    if hit and time.time() - hit[0] < PNG_CACHE_SECONDS:
        return hit[1]

    full = fetch(symbol, tf)
    with _render_lock:
        result = render(full, symbol, tf, view)
    _png_cache[key] = (time.time(), result)
    if len(_png_cache) > PNG_CACHE_MAX:
        for old in sorted(_png_cache, key=lambda k: _png_cache[k][0])[:PNG_CACHE_MAX // 4]:
            _png_cache.pop(old, None)
    return result


def render(full: pd.DataFrame, symbol: str, tf: str, view: str):
    cfg = TIMEFRAMES[tf]
    nbars = cfg["bars"][0 if view == "mobile" else 1]

    # EMAs on full history so they are correct at the left edge
    full = full.copy()
    full["EMA9"] = full["Close"].ewm(span=9, adjust=False).mean()
    full["EMA20"] = full["Close"].ewm(span=20, adjust=False).mean()
    full["EMA50"] = full["Close"].ewm(span=50, adjust=False).mean()
    df = full.tail(nbars)

    supports, resistances = find_levels(df)
    last = float(df["Close"].iloc[-1])

    # % change vs previous session close
    prev_close = None
    if tf in INTRADAY:
        dates = full.index.date
        older = full[dates < dates[-1]]
        if not older.empty:
            prev_close = float(older["Close"].iloc[-1])
    elif len(full) > 1:
        prev_close = float(full["Close"].iloc[-2])

    has_vol = float(df["Volume"].sum()) > 0
    adds = [
        mpf.make_addplot(df["EMA9"], color=LIME, width=1.0),
        mpf.make_addplot(df["EMA20"], color=CYAN, width=1.0),
        mpf.make_addplot(df["EMA50"], color=MAGENTA, width=1.0),
    ]

    levels = supports + resistances
    colors = [SUPPORT] * len(supports) + [RESISTANCE] * len(resistances)

    if view == "mobile":
        figsize, dpi, ratios = (7, 10), 150, (5, 1)
    else:
        figsize, dpi, ratios = (15, 7.5), 130, (4, 1)

    name = display_name(symbol)
    kwargs = dict(
        type="candle",
        style=STYLE,
        addplot=adds,
        volume=has_vol,
        figsize=figsize,
        datetime_format="%d %b %H:%M" if tf in INTRADAY else "%d %b %y",
        xrotation=0 if view == "desktop" else 30,
        title=f"\n{name}  ·  {tf.upper()}",
        ylabel="",
        tight_layout=True,
        returnfig=True,
        scale_padding={"left": 0.3, "right": 1.2, "top": 0.6, "bottom": 0.6},
    )
    if has_vol:
        kwargs["panel_ratios"] = ratios
        kwargs["ylabel_lower"] = ""
    if levels:
        kwargs["hlines"] = dict(hlines=levels, colors=colors,
                                linestyle="--", linewidths=2.2, alpha=1.0)

    fig, axes = mpf.plot(df, **kwargs)
    ax = axes[0]

    # price tags on the right edge for every S/R line + last price
    trans = mtransforms.blended_transform_factory(ax.transAxes, ax.transData)
    for lvl, col, tag in ([(s, SUPPORT, "S") for s in supports]
                          + [(r, RESISTANCE, "R") for r in resistances]):
        ax.text(1.005, lvl, f" {tag} {_fmt(lvl)} ", transform=trans, color="white",
                fontsize=8 if view == "mobile" else 9, va="center", ha="left",
                bbox=dict(boxstyle="round,pad=0.2", fc=col, ec="none"), clip_on=False)
    up = prev_close is None or last >= prev_close
    ax.axhline(last, color=GREEN if up else RED, lw=0.6, ls=":")
    ax.text(1.005, last, f" {_fmt(last)} ", transform=trans, color="black",
            fontsize=8 if view == "mobile" else 9, va="center", ha="left",
            bbox=dict(boxstyle="round,pad=0.2", fc="#ffffff", ec="none"), clip_on=False)

    # legend
    ax.text(0.01, 0.98, "EMA9", transform=ax.transAxes, color=LIME,
            fontsize=8, va="top")
    ax.text(0.07 if view == "desktop" else 0.12, 0.98, "EMA20", transform=ax.transAxes,
            color=CYAN, fontsize=8, va="top")
    ax.text(0.14 if view == "desktop" else 0.21, 0.98, "EMA50",
            transform=ax.transAxes, color=MAGENTA, fontsize=8, va="top")
    fig.text(0.99, 0.005, "CreepyTekV2 · Data: Yahoo Finance · may be delayed", color="#5c7a99",
             fontsize=7, ha="right", va="bottom")

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor=BG, bbox_inches="tight")
    matplotlib.pyplot.close(fig)
    buf.seek(0)

    # caption
    if prev_close:
        ch = last - prev_close
        pct = ch / prev_close * 100
        arrow = "🟢 ▲" if ch >= 0 else "🔴 ▼"
        change = f"{arrow} {ch:+,.2f} ({pct:+.2f}%)"
    else:
        change = ""
    when = df.index[-1].strftime("%d %b %Y %H:%M" if tf in INTRADAY else "%d %b %Y")
    caption = (
        f"⚡ <b>{name}</b> · {tf.upper()} · {view.capitalize()}\n"
        f"LTP <b>₹{_fmt(last)}</b> {change}\n"
        f"🔴 Resistance: {', '.join(_fmt(r) for r in resistances) or '—'}\n"
        f"🟢 Support: {', '.join(_fmt(s) for s in supports) or '—'}\n"
        f"<i>Last candle: {when} IST</i>"
    )
    return buf.getvalue(), caption, symbol


# ------------------------------------------------------- text commands
def levels(raw_symbol: str, tf: str = "1d"):
    """Returns (display_name, last_price, supports, resistances) for /levels."""
    symbol = normalize_symbol(raw_symbol)
    tf = TF_ALIASES.get(tf.lower(), tf) if tf else "1d"
    if tf not in TIMEFRAMES:
        tf = "1d"
    df = fetch(symbol, tf).tail(TIMEFRAMES[tf]["bars"][0])
    sup, res = find_levels(df)
    return display_name(symbol), float(df["Close"].iloc[-1]), sup, res


def quote(raw_symbol: str) -> dict:
    """Live-ish price (5m bars) plus today's day stats from daily bars."""
    symbol = normalize_symbol(raw_symbol)
    daily = fetch(symbol, "1d")
    intraday = fetch(symbol, "5m")
    ltp = float(intraday["Close"].iloc[-1])
    today = intraday.index[-1].date()
    d_dates = daily.index.date
    older = daily[d_dates < today]
    prev = float(older["Close"].iloc[-1]) if not older.empty else None
    todays = daily[d_dates == today]
    row = todays.iloc[-1] if not todays.empty else daily.iloc[-1]
    return dict(
        name=display_name(symbol), ltp=ltp, prev=prev,
        high=float(row["High"]), low=float(row["Low"]),
        volume=float(row["Volume"]),
        when=intraday.index[-1].strftime("%d %b %H:%M"),
    )


def watch_check(raw_symbol: str, prev_price):
    """
    Returns (last_price, crossed, display_name). crossed is a list of
    (kind, level, direction) for every support/resistance level the price
    moved through since prev_price. Raises SymbolNotFound for bad symbols.
    """
    symbol = normalize_symbol(raw_symbol)
    df = fetch(symbol, "15m")
    last = float(df["Close"].iloc[-1])
    sup, res = find_levels(df.tail(TIMEFRAMES["15m"]["bars"][0]))
    crossed = []
    if prev_price is not None and prev_price != last:
        lo, hi = sorted((prev_price, last))
        direction = "up" if last > prev_price else "down"
        for lvl in res:
            if lo < lvl <= hi:
                crossed.append(("resistance", lvl, direction))
        for lvl in sup:
            if lo <= lvl < hi:
                crossed.append(("support", lvl, direction))
    return last, crossed, display_name(symbol)


# ------------------------------------------------------ signal & pulse
def _rsi(close: pd.Series, n: int = 14) -> float:
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(n).mean()
    loss = (-delta.clip(upper=0)).rolling(n).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    v = rsi.iloc[-1]
    return float(v) if np.isfinite(v) else 50.0


def signal(raw_symbol: str, tf: str = "1d") -> dict:
    """
    CreepyTek momentum score (0-100) from EMA trend, price vs EMA20,
    RSI(14) and MACD histogram. Above 65 reads BULLISH, below 35 BEARISH.
    """
    symbol = normalize_symbol(raw_symbol)
    tf = TF_ALIASES.get(tf.lower(), tf) if tf else "1d"
    if tf not in TIMEFRAMES:
        tf = "1d"
    df = fetch(symbol, tf)
    close = df["Close"]
    ema20 = close.ewm(span=20, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    hist = macd - macd.ewm(span=9, adjust=False).mean()
    rsi = _rsi(close)
    last = float(close.iloc[-1])

    score = 50
    score += 15 if ema20.iloc[-1] > ema50.iloc[-1] else -15
    score += 10 if last > ema20.iloc[-1] else -10
    score += 10 if rsi > 55 else (-10 if rsi < 45 else 0)
    score += 15 if hist.iloc[-1] > 0 else -15
    score = int(max(0, min(100, score)))
    label = "BULLISH" if score >= 65 else "BEARISH" if score <= 35 else "NEUTRAL"

    sup, res = find_levels(df.tail(TIMEFRAMES[tf]["bars"][0]))
    return dict(
        name=display_name(symbol), tf=tf, ltp=last, score=score, label=label,
        rsi=rsi, ema_up=bool(ema20.iloc[-1] > ema50.iloc[-1]),
        macd_hist=float(hist.iloc[-1]),
        near_s=max(sup) if sup else None,
        near_r=min(res) if res else None,
    )


PULSE_SYMBOLS = ["NIFTY", "BANKNIFTY", "SENSEX", "INDIAVIX"]


def pulse() -> list:
    """Quote for each market pulse index. Failed symbols come back as None."""
    out = []
    for s in PULSE_SYMBOLS:
        try:
            out.append(quote(s))
        except Exception:
            out.append(None)
    return out


def scan(raw_symbols: list, tf: str = "1d") -> list:
    """Signal for each symbol, strongest score first. Bad symbols are skipped."""
    rows = []
    for raw in raw_symbols:
        try:
            s = signal(raw, tf)
        except Exception:
            continue
        s["raw"] = raw.upper()
        rows.append(s)
    return sorted(rows, key=lambda r: r["score"], reverse=True)


import os
import json
import time
import math
import requests
from datetime import datetime, timezone

# ============================================================
# ALPHA PRO SCANNER V6.2
# SMART BUY + BOTTOM REVERSAL
# BINANCE SPOT + GATE SPOT | CMC RANK 1-800
# CLOSED-CANDLE RVOL FIX | NO EARLY WATCH
# ============================================================

VERSION = "6.2"

CMC_LIMIT = 800
BATCH_SIZE_PER_EXCHANGE = 20
REQUEST_TIMEOUT = 15
REQUEST_DELAY = 0.08
COOLDOWN_HOURS = 6

STATE_FILE = "alert_history.json"
CACHE_FILE = "cmc_cache.json"

BINANCE_BASE = "https://data-api.binance.vision"
GATE_BASE = "https://api.gateio.ws/api/v4"
CMC_BASE = "https://pro-api.coinmarketcap.com"

# SMART BUY SETTINGS
SMART_MIN_SCORE = 78
MIN_VOLUME_RATIO = 1.10
MAX_RISK_PERCENT = 4.0
MIN_RSI = 42
MAX_RSI = 72
MIN_CVD_RATIO = 0.05
MIN_BOOK_RATIO = 0.50

# BOTTOM REVERSAL SETTINGS
BR_MIN_SCORE = 7
BR_MIN_7D_CHANGE = -8.0
BR_MIN_1H_CHANGE = 0.20
BR_MIN_1H_RVOL = 1.20
BR_MIN_4H_RVOL = 1.10
BR_MIN_LOWER_WICK = 0.15
BR_MAX_RSI_1H = 75
BR_MAX_RSI_4H = 75
BR_MIN_BTC_RS = -1.50

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": f"AlphaProScanner/{VERSION}"})


# ============================================================
# BASIC UTILITIES
# ============================================================

def log(message):
    print(
        f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] "
        f"{message}",
        flush=True
    )


def safe_float(value, default=0.0):
    try:
        x = float(value)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def http_get(url, params=None, headers=None):
    try:
        response = SESSION.get(
            url,
            params=params,
            headers=headers,
            timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        data = response.json()
        time.sleep(REQUEST_DELAY)
        return data
    except Exception as exc:
        log(f"API error: {url} | {exc}")
        return None


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as exc:
        log(f"Save error {path}: {exc}")


def send_telegram(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    if not token or not chat_id:
        log("Telegram secrets missing.")
        return False

    try:
        response = SESSION.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={
                "chat_id": chat_id,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            log(f"Telegram error: {result}")
            return False

        return True

    except Exception as exc:
        log(f"Telegram send failed: {exc}")
        return False


def fmt_price(x):
    x = safe_float(x)

    if x >= 1000:
        return f"{x:,.2f}"
    if x >= 1:
        return f"{x:.5f}".rstrip("0").rstrip(".")
    if x >= 0.01:
        return f"{x:.6f}".rstrip("0").rstrip(".")
    return f"{x:.8f}".rstrip("0").rstrip(".")


def fmt_indicator(x):
    return f"{x:.1f}" if x is not None else "N/A"


# ============================================================
# COINMARKETCAP
# ============================================================

def get_cmc_assets():
    api_key = os.getenv("CMC_API_KEY", "").strip()

    if not api_key:
        log("CMC_API_KEY missing.")
        return []

    cache = load_json(CACHE_FILE, {})
    now = int(time.time())

    if cache.get("timestamp", 0) + 3600 > now:
        if cache.get("assets"):
            log("Using cached CMC assets.")
            return cache["assets"]

    data = http_get(
        f"{CMC_BASE}/v1/cryptocurrency/listings/latest",
        params={
            "start": 1,
            "limit": CMC_LIMIT,
            "convert": "USD",
            "sort": "market_cap",
            "sort_dir": "desc"
        },
        headers={"X-CMC_PRO_API_KEY": api_key}
    )

    if not data or "data" not in data:
        if cache.get("assets"):
            log("CMC unavailable; using previous cache.")
            return cache["assets"]
        return []

    assets = []

    for item in data["data"]:
        quote = (item.get("quote") or {}).get("USD") or {}

        assets.append({
            "rank": item.get("cmc_rank"),
            "name": item.get("name", ""),
            "symbol": str(item.get("symbol", "")).upper(),
            "market_cap": safe_float(quote.get("market_cap")),
            "volume_24h": safe_float(quote.get("volume_24h")),
            "percent_24h": safe_float(quote.get("percent_change_24h")),
            "percent_7d": safe_float(quote.get("percent_change_7d")),
            "percent_30d": safe_float(quote.get("percent_change_30d"))
        })

    save_json(CACHE_FILE, {
        "timestamp": now,
        "assets": assets
    })

    return assets


def get_btc_dominance():
    api_key = os.getenv("CMC_API_KEY", "").strip()

    if not api_key:
        return None

    data = http_get(
        f"{CMC_BASE}/v1/global-metrics/quotes/latest",
        params={"convert": "USD"},
        headers={"X-CMC_PRO_API_KEY": api_key}
    )

    try:
        return safe_float(data["data"]["btc_dominance"])
    except Exception:
        return None


def fundamental_score(asset):
    rank = safe_float(asset.get("rank"), 1000)
    cap = safe_float(asset.get("market_cap"))
    vol = safe_float(asset.get("volume_24h"))

    score = 0

    if rank <= 50:
        score += 40
    elif rank <= 200:
        score += 32
    elif rank <= 500:
        score += 24
    elif rank <= 800:
        score += 16

    if cap > 5_000_000_000:
        score += 25
    elif cap > 1_000_000_000:
        score += 20
    elif cap > 100_000_000:
        score += 14
    elif cap > 20_000_000:
        score += 8

    turnover = vol / cap if cap > 0 else 0

    if turnover >= 0.10:
        score += 20
    elif turnover >= 0.04:
        score += 15
    elif turnover >= 0.01:
        score += 10

    if safe_float(asset.get("percent_30d")) > -20:
        score += 15

    return min(100, score)


# ============================================================
# TECHNICAL INDICATORS
# ============================================================

def ema(values, period):
    if len(values) < period:
        return None

    k = 2.0 / (period + 1)
    value = sum(values[:period]) / period

    for x in values[period:]:
        value = x * k + value * (1 - k)

    return value


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    gains = []
    losses = []

    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def macd_state(values):
    if len(values) < 40:
        return False, False

    def ema_series(seq, period):
        output = []
        k = 2 / (period + 1)
        current = sum(seq[:period]) / period

        output.extend([None] * (period - 1))
        output.append(current)

        for value in seq[period:]:
            current = value * k + current * (1 - k)
            output.append(current)

        return output

    e12 = ema_series(values, 12)
    e26 = ema_series(values, 26)

    line = [
        None if a is None or b is None else a - b
        for a, b in zip(e12, e26)
    ]

    valid = [x for x in line if x is not None]

    if len(valid) < 10:
        return False, False

    return valid[-1] > 0, valid[-1] > valid[-2]


def volume_ratio(candles, period=20):
    # candles must contain CLOSED candles only
    if len(candles) < period + 1:
        return 0.0

    previous = candles[-period-1:-1]

    if len(previous) != period:
        return 0.0

    base = sum(
        safe_float(x.get("quote_volume"))
        for x in previous
    ) / period

    current = safe_float(
        candles[-1].get("quote_volume")
    )

    return current / base if base > 0 else 0.0


def candle_lower_wick(candle):
    span = candle["high"] - candle["low"]

    if span <= 0:
        return 0.0

    body_low = min(candle["open"], candle["close"])

    return max(
        0.0,
        (body_low - candle["low"]) / span
    )


def market_structure(candles):
    if len(candles) < 12:
        return False

    highs = [x["high"] for x in candles[-12:]]
    lows = [x["low"] for x in candles[-12:]]

    higher_high = highs[-1] > max(highs[-6:-1])
    higher_low = lows[-1] > min(lows[-6:-1])

    return higher_high and higher_low


def find_support_and_fib(candles, price):
    recent = candles[-50:]

    lows = [x["low"] for x in recent]
    highs = [x["high"] for x in recent]

    support = min(lows) if lows else price
    swing_high = max(highs) if highs else price

    fib382 = swing_high - (
        (swing_high - support) * 0.382
    )

    distances = []

    if price > 0:
        distances = [
            abs(price - support) / price,
            abs(price - fib382) / price
        ]

    near = min(distances) <= 0.025 if distances else False

    return support, fib382, near


# ============================================================
# EXCHANGE MARKET DATA
# ============================================================

def normalize_binance_klines(rows):
    result = []

    for row in rows or []:
        try:
            result.append({
                "time": int(row[0]),
                "open": safe_float(row[1]),
                "high": safe_float(row[2]),
                "low": safe_float(row[3]),
                "close": safe_float(row[4]),
                "volume": safe_float(row[5]),
                "quote_volume": safe_float(row[7])
            })
        except Exception:
            continue

    return result


def normalize_gate_klines(rows):
    result = []

    for row in rows or []:
        try:
            result.append({
                "time": int(row[0]),
                "open": safe_float(row[5]),
                "high": safe_float(row[3]),
                "low": safe_float(row[4]),
                "close": safe_float(row[2]),
                "volume": safe_float(row[6]),
                "quote_volume": safe_float(row[1])
            })
        except Exception:
            continue

    return sorted(result, key=lambda x: x["time"])


def interval_seconds(interval):
    mapping = {
        "5m": 300,
        "15m": 900,
        "1h": 3600,
        "4h": 14400,
        "1d": 86400
    }

    return mapping.get(interval, 0)


def get_klines(exchange, symbol, interval, limit=100):
    if exchange == "BINANCE":
        rows = http_get(
            f"{BINANCE_BASE}/api/v3/klines",
            {
                "symbol": symbol,
                "interval": interval,
                "limit": limit
            }
        )

        candles = normalize_binance_klines(rows)

    else:
        rows = http_get(
            f"{GATE_BASE}/spot/candlesticks",
            {
                "currency_pair": symbol,
                "interval": interval,
                "limit": limit
            }
        )

        candles = normalize_gate_klines(rows)

    seconds = interval_seconds(interval)

    if not seconds:
        return candles

    now = int(time.time())

    # Exclude the currently forming candle.
    return [
        candle for candle in candles
        if candle["time"] + seconds <= now
    ]


def get_tickers(exchange):
    if exchange == "BINANCE":
        data = http_get(
            f"{BINANCE_BASE}/api/v3/ticker/24hr"
        )

        result = {}

        for item in data or []:
            symbol = item.get("symbol", "")

            if symbol.endswith("USDT"):
                result[symbol] = {
                    "last": safe_float(item.get("lastPrice")),
                    "change24": safe_float(
                        item.get("priceChangePercent")
                    ),
                    "quote_volume": safe_float(
                        item.get("quoteVolume")
                    )
                }

        return result

    data = http_get(
        f"{GATE_BASE}/spot/tickers"
    )

    result = {}

    for item in data or []:
        symbol = item.get("currency_pair", "")

        if symbol.endswith("_USDT"):
            result[symbol] = {
                "last": safe_float(item.get("last")),
                "change24": safe_float(
                    item.get("change_percentage")
                ),
                "quote_volume": safe_float(
                    item.get("quote_volume")
                )
            }

    return result


def get_exchange_universe(exchange):
    if exchange == "BINANCE":
        data = http_get(
            f"{BINANCE_BASE}/api/v3/exchangeInfo"
        )

        valid = set()

        for item in (data or {}).get("symbols", []):
            if (
                item.get("status") == "TRADING"
                and item.get("quoteAsset") == "USDT"
                and item.get("isSpotTradingAllowed", True)
            ):
                valid.add(item.get("symbol"))

        return valid

    data = http_get(
        f"{GATE_BASE}/spot/currency_pairs"
    )

    valid = set()

    for item in data or []:
        if (
            item.get("quote") == "USDT"
            and item.get("trade_status") == "tradable"
        ):
            valid.add(item.get("id"))

    return valid


def build_ranked_markets(assets, exchange, valid_pairs, tickers):
    counts = {}

    for asset in assets:
        symbol = asset["symbol"]
        counts[symbol] = counts.get(symbol, 0) + 1

    markets = []

    for asset in assets:
        symbol = asset["symbol"]

        # Skip ambiguous CMC symbols.
        if not symbol or counts.get(symbol) != 1:
            continue

        pair = (
            f"{symbol}USDT"
            if exchange == "BINANCE"
            else f"{symbol}_USDT"
        )

        if pair not in valid_pairs or pair not in tickers:
            continue

        ticker = tickers[pair]

        if ticker["last"] <= 0:
            continue

        if ticker["quote_volume"] < 100_000:
            continue

        markets.append({
            "asset": asset,
            "pair": pair,
            "ticker": ticker
        })

    return markets


# ============================================================
# BTC MARKET FILTER
# ============================================================

def get_btc_market():
    k1 = get_klines("BINANCE", "BTCUSDT", "1h", 100)
    k4 = get_klines("BINANCE", "BTCUSDT", "4h", 100)

    if len(k1) < 60 or len(k4) < 60:
        return "UNKNOWN", 0.0

    c1 = [x["close"] for x in k1]
    c4 = [x["close"] for x in k4]

    e1 = ema(c1, 50)
    e4 = ema(c4, 50)

    if e1 is None or e4 is None:
        return "UNKNOWN", 0.0

    bull = c1[-1] > e1 and c4[-1] > e4
    bear = c1[-1] < e1 and c4[-1] < e4

    change = (
        (c1[-1] / c1[-25] - 1) * 100
        if c1[-25] else 0
    )

    if bull:
        return "BULLISH", change

    if bear:
        return "BEARISH", change

    return "NEUTRAL", change


# ============================================================
# ORDER BOOK / CVD / LARGE TRADE PROXY
# ============================================================

def orderbook_and_flow(exchange, pair):
    bids = []
    asks = []
    values = []

    buy_volume = 0.0
    sell_volume = 0.0

    large_buys = 0
    large_sells = 0

    if exchange == "BINANCE":
        ob = http_get(
            f"{BINANCE_BASE}/api/v3/depth",
            {"symbol": pair, "limit": 100}
        )

        if ob:
            bids = [
                (safe_float(x[0]), safe_float(x[1]))
                for x in ob.get("bids", [])
            ]
            asks = [
                (safe_float(x[0]), safe_float(x[1]))
                for x in ob.get("asks", [])
            ]

        trades = http_get(
            f"{BINANCE_BASE}/api/v3/aggTrades",
            {"symbol": pair, "limit": 1000}
        )

        for trade in trades or []:
            qty = safe_float(trade.get("q"))
            price = safe_float(trade.get("p"))
            side = "sell" if trade.get("m") else "buy"
            values.append((side, qty * price))

    else:
        ob = http_get(
            f"{GATE_BASE}/spot/order_book",
            {
                "currency_pair": pair,
                "limit": 100
            }
        )

        if ob:
            bids = [
                (safe_float(x[0]), safe_float(x[1]))
                for x in ob.get("bids", [])
            ]
            asks = [
                (safe_float(x[0]), safe_float(x[1]))
                for x in ob.get("asks", [])
            ]

        trades = http_get(
            f"{GATE_BASE}/spot/trades",
            {
                "currency_pair": pair,
                "limit": 1000
            }
        )

        for trade in trades or []:
            qty = safe_float(trade.get("amount"))
            price = safe_float(trade.get("price"))
            side = str(trade.get("side", "")).lower()
            values.append((side, qty * price))

    for side, value in values:
        if side == "buy":
            buy_volume += value
        elif side == "sell":
            sell_volume += value

    total = buy_volume + sell_volume

    cvd = (
        (buy_volume - sell_volume) / total
        if total > 0 else 0
    )

    bid_value = sum(p * q for p, q in bids)
    ask_value = sum(p * q for p, q in asks)

    book = (
        bid_value / (bid_value + ask_value)
        if bid_value + ask_value > 0 else 0
    )

    notionals = sorted(
        value for _, value in values if value > 0
    )

    threshold = (
        notionals[int(0.95 * (len(notionals) - 1))]
        if len(notionals) >= 20
        else float("inf")
    )

    for side, value in values:
        if value >= threshold:
            if side == "buy":
                large_buys += 1
            elif side == "sell":
                large_sells += 1

    if cvd >= 0.12 and book >= MIN_BOOK_RATIO:
        pressure = "STRONG"
    elif cvd > 0:
        pressure = "MODERATE"
    else:
        pressure = "WEAK"

    return {
        "cvd": cvd,
        "book": book,
        "large_buys": large_buys,
        "large_sells": large_sells,
        "pressure": pressure
    }


# ============================================================
# SIGNAL SCORING
# ============================================================

def smart_buy_score(d):
    score = 0

    if d["mtf"]:
        score += 20

    if d["vr15"] >= MIN_VOLUME_RATIO:
        score += 15

    if d["reversal"]:
        score += 12

    if d["structure"]:
        score += 12

    if d["near_zone"]:
        score += 8

    if (
        d["rsi15"] is not None
        and MIN_RSI <= d["rsi15"] <= MAX_RSI
    ):
        score += 10

    score += round(d["fundamentals"] * 0.10)

    if d["flow"]["cvd"] >= MIN_CVD_RATIO:
        score += 10

    if d["flow"]["book"] >= MIN_BOOK_RATIO:
        score += 5

    if (
        d["flow"]["large_buys"] > d["flow"]["large_sells"]
        and d["flow"]["large_buys"] >= 1
    ):
        score += 8

    if d["ema15_bull"]:
        score += 5

    return min(120, score)


def bottom_score(d):
    checks = [
        d["change7"] <= BR_MIN_7D_CHANGE,
        d["change1h"] >= BR_MIN_1H_CHANGE,
        d["vr1"] >= BR_MIN_1H_RVOL,
        d["vr4"] >= BR_MIN_4H_RVOL,
        d["vr1d"] >= 1.0,
        d["ema15_bull"],
        d["macd1_rising"],
        d["lower_wick"] >= BR_MIN_LOWER_WICK,
        d["rsi1"] is not None and d["rsi1"] <= BR_MAX_RSI_1H,
        d["rsi4"] is not None and d["rsi4"] <= BR_MAX_RSI_4H,
        d["btc_rs"] >= BR_MIN_BTC_RS,
        d["flow"]["cvd"] > 0
    ]

    return sum(checks), checks


# ============================================================
# FULL MARKET ANALYSIS
# ============================================================

def analyze_market(exchange, market, btc_state, btc_change, btc_dominance):
    asset = market["asset"]
    pair = market["pair"]
    ticker = market["ticker"]

    c5 = get_klines(exchange, pair, "5m", 80)
    c15 = get_klines(exchange, pair, "15m", 80)
    c1 = get_klines(exchange, pair, "1h", 80)
    c4 = get_klines(exchange, pair, "4h", 80)
    c1d = get_klines(exchange, pair, "1d", 40)

    if min(len(c5), len(c15), len(c1), len(c4), len(c1d)) < 35:
        return None

    price = ticker["last"]

    close5 = [x["close"] for x in c5]
    close15 = [x["close"] for x in c15]
    close1 = [x["close"] for x in c1]
    close4 = [x["close"] for x in c4]
    close1d = [x["close"] for x in c1d]

    rsi5 = rsi(close5)
    rsi15 = rsi(close15)
    rsi1 = rsi(close1)
    rsi4 = rsi(close4)
    rsi1d = rsi(close1d)

    ema15_20 = ema(close15, 20)
    ema1_20 = ema(close1, 20)
    ema1_50 = ema(close1, 50)
    ema4_50 = ema(close4, 50)

    ema15_bull = bool(
        ema15_20 is not None and close15[-1] > ema15_20
    )

    mtf = bool(
        ema1_50 is not None
        and ema4_50 is not None
        and ema15_20 is not None
        and close1[-1] > ema1_50
        and close4[-1] > ema4_50
        and close15[-1] > ema15_20
    )

    # RVOL uses only completed candles.
    vr5 = volume_ratio(c5)
    vr15 = volume_ratio(c15)
    vr1 = volume_ratio(c1)
    vr4 = volume_ratio(c4)
    vr1d = volume_ratio(c1d)

    reversal = (
        candle_lower_wick(c5[-1]) >= 0.25
        and c5[-1]["close"] > c5[-1]["open"]
    )

    reversal = reversal or (
        c15[-1]["close"] > c15[-1]["open"]
        and candle_lower_wick(c15[-1]) >= 0.25
    )

    structure = market_structure(c15)

    support, fib382, near_zone = find_support_and_fib(
        c15, price
    )

    flow = orderbook_and_flow(exchange, pair)
    fundamentals = fundamental_score(asset)

    change7 = (
        (close1d[-1] / close1d[-8] - 1) * 100
        if close1d[-8]
        else safe_float(asset.get("percent_7d"))
    )

    change1h = (
        (close1[-1] / close1[-2] - 1) * 100
        if close1[-2] else 0
    )

    change5 = (
        (close5[-1] / close5[-2] - 1) * 100
        if close5[-2] else 0
    )

    macd1_above, macd1_rising = macd_state(close1)
    macdD_above, macdD_rising = macd_state(close1d)

    btc_rs = ticker["change24"] - btc_change

    lower_wick = max(
        candle_lower_wick(c5[-1]),
        candle_lower_wick(c15[-1])
    )

    # Risk calculation
    ranges = [
        x["high"] - x["low"]
        for x in c15[-14:]
    ]

    atr = sum(ranges) / len(ranges) if ranges else price * 0.02

    entry = price
    stop = min(support, entry - 1.5 * atr)

    if stop <= 0 or stop >= entry:
        stop = entry - 1.5 * atr

    risk = (
        ((entry - stop) / entry) * 100
        if entry > 0 else 99
    )

    tp1 = entry + (entry - stop) * 2
    tp2 = entry + (entry - stop) * 3

    data = {
        "exchange": exchange,
        "pair": pair,
        "asset": asset,
        "price": price,
        "change5": change5,
        "change1h": change1h,
        "change24": ticker["change24"],
        "change7": change7,
        "vr5": vr5,
        "vr15": vr15,
        "vr1": vr1,
        "vr4": vr4,
        "vr1d": vr1d,
        "rsi5": rsi5,
        "rsi15": rsi15,
        "rsi1": rsi1,
        "rsi4": rsi4,
        "rsi1d": rsi1d,
        "ema15_bull": ema15_bull,
        "mtf": mtf,
        "structure": structure,
        "reversal": reversal,
        "near_zone": near_zone,
        "macd1_above": macd1_above,
        "macd1_rising": macd1_rising,
        "macdD_above": macdD_above,
        "macdD_rising": macdD_rising,
        "lower_wick": lower_wick,
        "btc_rs": btc_rs,
        "btc_state": btc_state,
        "btc_dominance": btc_dominance,
        "fundamentals": fundamentals,
        "flow": flow,
        "support": support,
        "fib382": fib382,
        "entry": entry,
        "stop": stop,
        "tp1": tp1,
        "tp2": tp2,
        "risk": risk
    }

    # SMART BUY
    data["score"] = smart_buy_score(data)

    smart_checks = {
        "Score >=78": data["score"] >= SMART_MIN_SCORE,
        "15m volume >=1.10x": vr15 >= MIN_VOLUME_RATIO,
        "Bullish structure or reversal": structure or reversal,
        "Positive CVD": flow["cvd"] >= MIN_CVD_RATIO,
        "Book ratio >=0.50": flow["book"] >= MIN_BOOK_RATIO,
        "BTC not bearish": btc_state in ("BULLISH", "NEUTRAL"),
        "RSI acceptable": (
            rsi15 is not None
            and MIN_RSI <= rsi15 <= MAX_RSI
        ),
        "Stop risk <=4%": risk <= MAX_RISK_PERCENT,
        "15m EMA bullish": ema15_bull
    }

    data["smart_checks"] = smart_checks
    data["smart_pass"] = all(smart_checks.values())

    # BOTTOM REVERSAL
    data["br_score"], data["br_checks"] = bottom_score(data)

    br_momentum = (
        macd1_rising
        or (ema1_20 is not None and close1[-1] > ema1_20)
    )

    br_candle = (
        lower_wick >= BR_MIN_LOWER_WICK
        or reversal
    )

    # In bearish BTC conditions, require stronger relative strength.
    br_btc_ok = (
        btc_state != "BEARISH"
        or btc_rs >= 1.0
    )

    data["br_pass"] = (
        change7 <= BR_MIN_7D_CHANGE
        and change1h >= BR_MIN_1H_CHANGE
        and vr1 >= BR_MIN_1H_RVOL
        and vr4 >= BR_MIN_4H_RVOL
        and ema15_bull
        and br_momentum
        and br_candle
        and rsi1 is not None
        and rsi1 <= BR_MAX_RSI_1H
        and rsi4 is not None
        and rsi4 <= BR_MAX_RSI_4H
        and br_btc_ok
        and flow["cvd"] > 0
        and risk <= MAX_RISK_PERCENT
        and data["br_score"] >= BR_MIN_SCORE
    )

    data["br_btc_ok"] = br_btc_ok
    data["br_momentum"] = br_momentum

    return data


# ============================================================
# TELEGRAM MESSAGES
# ============================================================

def strict_message(d):
    a = d["asset"]
    f = d["flow"]

    return (
        f"🟢 ALPHA PRO SCANNER V{VERSION}\n"
        f"🚨 SMART BUY SIGNAL\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"Exchange: {d['exchange']} SPOT\n"
        f"🪙 {a['name']} ({d['pair']})\n"
        f"CMC Rank: #{a['rank']}\n"
        f"💰 Price: {fmt_price(d['price'])}\n"
        f"📊 Smart Score: {d['score']}/120\n"
        f"🏛 Fundamentals: {d['fundamentals']}/100\n"
        f"🧠 Order Book Ratio: {f['book']:.2f}\n"
        f"📈 Spot CVD Proxy: {f['cvd']:+.2f}\n"
        f"🐋 Large Trades: Buy {f['large_buys']} / "
        f"Sell {f['large_sells']}\n"
        f"💹 Buying Pressure: {f['pressure']}\n"
        f"📊 Volume 5m/15m: "
        f"{d['vr5']:.2f}x / {d['vr15']:.2f}x\n"
        f"📉 RSI 15m: {fmt_indicator(d['rsi15'])}\n"
        f"BTC Market: {d['btc_state']}\n"
        f"Market Structure: "
        f"{'Bullish' if d['structure'] else 'Not confirmed'}\n"
        f"📍 Support: {fmt_price(d['support'])}\n"
        f"🌀 Fib 0.382: {fmt_price(d['fib382'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Entry: {fmt_price(d['entry'])}\n"
        f"🛑 Stop Loss: {fmt_price(d['stop'])}\n"
        f"Risk: {d['risk']:.2f}%\n"
        f"🎯 TP1 (2R): {fmt_price(d['tp1'])}\n"
        f"🎯 TP2 (3R): {fmt_price(d['tp2'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"✅ Smart BUY confirmations passed.\n"
        f"⚠️ Public-market estimates only. "
        f"Not verified institutional activity."
    )


def bottom_message(d):
    a = d["asset"]

    btc_dom = (
        f"{d['btc_dominance']:.2f}%"
        if d["btc_dominance"] is not None
        else "Unavailable"
    )

    return (
        f"🔻 ALPHA PRO SCANNER V{VERSION}\n"
        f"🚨 BOTTOM REVERSAL SIGNAL\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"Exchange: {d['exchange']} SPOT\n"
        f"🪙 {a['name']} ({d['pair']})\n"
        f"CMC Rank: #{a['rank']}\n"
        f"💰 Price: {fmt_price(d['price'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"PRICE CHANGE\n"
        f"5M: {d['change5']:+.2f}%\n"
        f"1H: {d['change1h']:+.2f}%\n"
        f"24H: {d['change24']:+.2f}%\n"
        f"7D: {d['change7']:+.2f}%\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"RELATIVE VOLUME\n"
        f"1H: {d['vr1']:.2f}x\n"
        f"4H: {d['vr4']:.2f}x\n"
        f"1D: {d['vr1d']:.2f}x\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"INDICATORS\n"
        f"EMA 15m: "
        f"{'Bullish' if d['ema15_bull'] else 'Bearish'}\n"
        f"RSI 1H/4H/1D: "
        f"{fmt_indicator(d['rsi1'])}/"
        f"{fmt_indicator(d['rsi4'])}/"
        f"{fmt_indicator(d['rsi1d'])}\n"
        f"MACD 1H: "
        f"{'Above zero' if d['macd1_above'] else 'Below zero'} | "
        f"{'Rising' if d['macd1_rising'] else 'Falling'}\n"
        f"MACD 1D: "
        f"{'Above zero' if d['macdD_above'] else 'Below zero'} | "
        f"{'Rising' if d['macdD_rising'] else 'Falling'}\n"
        f"Lower Wick: {d['lower_wick']*100:.1f}%\n"
        f"BTC Relative Strength: {d['btc_rs']:+.2f}%\n"
        f"BTC Market: {d['btc_state']}\n"
        f"BTC Dominance: {btc_dom}\n"
        f"Confirmation Score: {d['br_score']}/12\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Entry: {fmt_price(d['entry'])}\n"
        f"🛑 Stop Loss: {fmt_price(d['stop'])}\n"
        f"Risk: {d['risk']:.2f}%\n"
        f"🎯 TP1 (2R): {fmt_price(d['tp1'])}\n"
        f"🎯 TP2 (3R): {fmt_price(d['tp2'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ সম্ভাব্য Bottom Reversal; "
        f"নিশ্চিত Bottom নয়। নিজে Chart Confirmation নাও।"
    )


# ============================================================
# ALERT COOLDOWN
# ============================================================

def can_alert(state, key):
    last = safe_float(
        state.get("alerts", {}).get(key), 0
    )

    return (
        time.time() - last
        >= COOLDOWN_HOURS * 3600
    )


def mark_alert(state, key):
    state.setdefault("alerts", {})[key] = int(time.time())


# ============================================================
# MAIN SCANNER
# ============================================================

def main():
    log(f"ALPHA PRO SCANNER V{VERSION} starting...")

    assets = get_cmc_assets()

    if not assets:
        log("No CMC assets. Stopping.")
        return

    btc_state, btc_change = get_btc_market()
    btc_dominance = get_btc_dominance()

    log(
        f"CMC assets={len(assets)} | "
        f"BTC={btc_state} ({btc_change:+.2f}%) | "
        f"BTC dominance={btc_dominance}"
    )

    state = load_json(STATE_FILE, {})
    state.setdefault("alerts", {})
    state.setdefault("offsets", {})

    stats = {
        "scanned": 0,
        "errors": 0,
        "smart": 0,
        "bottom": 0,
        "cooldown": 0
    }

    smart_failures = {}
    bottom_failures = {}

    for exchange in ("BINANCE", "GATE"):
        log(f"Loading {exchange} markets...")

        valid_pairs = get_exchange_universe(exchange)
        tickers = get_tickers(exchange)

        markets = build_ranked_markets(
            assets, exchange, valid_pairs, tickers
        )

        if not markets:
            log(f"No eligible {exchange} markets.")
            continue

        offset = (
            int(state["offsets"].get(exchange, 0))
            % len(markets)
        )

        batch = []

        for i in range(min(BATCH_SIZE_PER_EXCHANGE, len(markets))):
            batch.append(
                markets[(offset + i) % len(markets)]
            )

        state["offsets"][exchange] = (
            offset + len(batch)
        ) % len(markets)

        log(
            f"{exchange}: eligible={len(markets)}, "
            f"batch={len(batch)}, offset={offset}"
        )

        for market in batch:
            stats["scanned"] += 1

            try:
                d = analyze_market(
                    exchange,
                    market,
                    btc_state,
                    btc_change,
                    btc_dominance
                )

                if not d:
                    stats["errors"] += 1
                    continue

                for name, passed in d["smart_checks"].items():
                    if not passed:
                        smart_failures[name] = (
                            smart_failures.get(name, 0) + 1
                        )

                br_names = [
                    "7D pullback",
                    "1H momentum",
                    "1H volume",
                    "4H volume",
                    "1D volume",
                    "15M EMA bullish",
                    "1H MACD rising",
                    "Lower wick",
                    "1H RSI",
                    "4H RSI",
                    "BTC relative strength",
                    "Positive CVD"
                ]

                for name, passed in zip(
                    br_names, d["br_checks"]
                ):
                    if not passed:
                        bottom_failures[name] = (
                            bottom_failures.get(name, 0) + 1
                        )

                # SMART BUY
                smart_key = f"SMART:{exchange}:{d['pair']}"

                if d["smart_pass"]:
                    if can_alert(state, smart_key):
                        if send_telegram(strict_message(d)):
                            mark_alert(state, smart_key)
                            stats["smart"] += 1
                            log(
                                f"SMART BUY SENT: "
                                f"{exchange} {d['pair']}"
                            )
                    else:
                        stats["cooldown"] += 1

                # BOTTOM REVERSAL
                bottom_key = f"BOTTOM:{exchange}:{d['pair']}"

                if d["br_pass"]:
                    if can_alert(state, bottom_key):
                        if send_telegram(bottom_message(d)):
                            mark_alert(state, bottom_key)
                            stats["bottom"] += 1
                            log(
                                f"BOTTOM REVERSAL SENT: "
                                f"{exchange} {d['pair']}"
                            )
                    else:
                        stats["cooldown"] += 1

            except Exception as exc:
                stats["errors"] += 1
                log(
                    f"Scan error {exchange} "
                    f"{market.get('pair')}: {exc}"
                )

    save_json(STATE_FILE, state)

    log(
        "RUN SUMMARY | "
        f"scanned={stats['scanned']} "
        f"errors={stats['errors']} "
        f"smart_buy={stats['smart']} "
        f"bottom_reversal={stats['bottom']} "
        f"cooldown_blocked={stats['cooldown']}"
    )

    if smart_failures:
        top = sorted(
            smart_failures.items(),
            key=lambda x: x[1],
            reverse=True
        )[:12]

        log(
            "SMART BUY FILTER FAILURES | "
            + " | ".join(f"{k}={v}" for k, v in top)
        )

    if bottom_failures:
        top = sorted(
            bottom_failures.items(),
            key=lambda x: x[1],
            reverse=True
        )[:12]

        log(
            "BOTTOM FILTER FAILURES | "
            + " | ".join(f"{k}={v}" for k, v in top)
        )


if __name__ == "__main__":
    main()

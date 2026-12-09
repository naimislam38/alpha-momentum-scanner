
import os
import json
import time
import requests
from statistics import mean, median
from collections import Counter

# ==========================================================
# ALPHA PRO SCANNER V5.5
# BALANCED MTF + STRICT BUY + FILTER ANALYTICS
# CMC RANK 1-800 | BINANCE USDT SPOT
# NO EARLY WATCH | NO SEPARATE WHALE ALERT
# ==========================================================

VERSION = "V5.5 BALANCED STRICT BUY"

BINANCE_BASE = "https://data-api.binance.vision"
CMC_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"

CMC_LIMIT = 800
BATCH_SIZE = 80

MIN_VOLUME_RATIO = 1.10
MIN_BUY_SCORE = 82
MAX_RISK_PERCENT = 4.0

REWARD_RISK_1 = 2.0
REWARD_RISK_2 = 3.0

COOLDOWN_SECONDS = 6 * 60 * 60
REQUEST_DELAY = 0.04
TIMEOUT = 15

# Strict filters
RSI_MIN = 45.0
RSI_MAX = 70.0

MIN_LARGE_BUYS = 1
MIN_VALIDATED_15M_VOLUME = 1.10
MIN_RECENT_15M_CANDLE_RATIO = 0.80
MIN_RECENT_15M_CANDLES_PASS = 2

MAX_SUPPORT_FIB_DISTANCE = 0.025

# Balanced smart-money proxy thresholds.
# These are public order-book/trade estimates, not verified institutions.
MIN_BOOK_RATIO = 0.55
MIN_CVD_RATIO = 0.05

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
CMC_API_KEY = os.getenv("CMC_API_KEY", "").strip()

STATE_FILE = "alert_history.json"
CMC_CACHE_FILE = "cmc_cache.json"
CMC_REFRESH_SECONDS = 60 * 60

session = requests.Session()
session.headers.update({"User-Agent": "AlphaProScanner/5.5"})


# ==========================================================
# API
# ==========================================================

def api_get(url, params=None, headers=None):
    try:
        response = session.get(
            url,
            params=params,
            headers=headers,
            timeout=TIMEOUT
        )
        response.raise_for_status()
        return response.json()

    except Exception as exc:
        print(f"API ERROR {url}: {exc}")
        return None


def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram credentials missing.")
        return False

    try:
        response = session.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=TIMEOUT
        )

        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            print(f"TELEGRAM API ERROR: {result}")
            return False

        return True

    except Exception as exc:
        print(f"TELEGRAM ERROR: {exc}")
        return False


# ==========================================================
# STATE
# ==========================================================

def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        if isinstance(data, dict):
            data.setdefault("alerts", {})
            data.setdefault("batch_offset", 0)
            return data

    except Exception:
        pass

    return {
        "alerts": {},
        "batch_offset": 0
    }


def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as exc:
        print(f"STATE SAVE ERROR: {exc}")


def alert_allowed(key, state):
    previous = state.get("alerts", {}).get(key, {})

    try:
        return (
            time.time() - float(previous.get("time", 0))
            >= COOLDOWN_SECONDS
        )
    except (TypeError, ValueError):
        return True


def mark_alert(key, state):
    state.setdefault("alerts", {})[key] = {
        "time": time.time(),
        "status": "STRICT BUY"
    }


# ==========================================================
# COINMARKETCAP
# ==========================================================

def get_cmc_listings():
    cached = []
    cached_time = 0

    try:
        with open(CMC_CACHE_FILE, "r", encoding="utf-8") as f:
            cache = json.load(f)

        cached = cache.get("data", [])
        cached_time = float(cache.get("updated_at", 0))

    except Exception:
        pass

    if cached and time.time() - cached_time < CMC_REFRESH_SECONDS:
        print(f"Using hourly CMC cache: {len(cached)} assets")
        return cached

    if not CMC_API_KEY:
        print("ERROR: CMC_API_KEY secret is missing.")
        return cached

    params = {
        "start": 1,
        "limit": CMC_LIMIT,
        "convert": "USD",
        "sort": "market_cap",
        "sort_dir": "desc",
        "cryptocurrency_type": "all"
    }

    result = api_get(
        CMC_URL,
        params=params,
        headers={"X-CMC_PRO_API_KEY": CMC_API_KEY}
    )

    if not result or "data" not in result:
        print("CMC unavailable; using saved cache if present.")
        return cached

    listings = []

    for coin in result["data"]:
        rank = coin.get("cmc_rank")
        symbol = str(coin.get("symbol", "")).upper()

        if rank and 1 <= int(rank) <= CMC_LIMIT and symbol:
            listings.append(coin)

    try:
        with open(CMC_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "updated_at": time.time(),
                "data": listings
            }, f)

    except Exception as exc:
        print(f"CMC cache save error: {exc}")

    return listings


# ==========================================================
# BINANCE SPOT MARKETS
# ==========================================================

def get_binance_spot_data():
    info = api_get(
        f"{BINANCE_BASE}/api/v3/exchangeInfo"
    )

    tickers = api_get(
        f"{BINANCE_BASE}/api/v3/ticker/24hr"
    )

    if not info or not tickers:
        return {}

    allowed = {}

    for item in info.get("symbols", []):
        if (
            item.get("status") == "TRADING"
            and item.get("isSpotTradingAllowed")
            and item.get("quoteAsset") == "USDT"
        ):
            allowed[item["symbol"]] = (
                item.get("baseAsset", "").upper()
            )

    ticker_map = {}

    for ticker in tickers:
        symbol = ticker.get("symbol")

        if symbol not in allowed:
            continue

        try:
            ticker_map[symbol] = {
                "base": allowed[symbol],
                "quote_volume": float(
                    ticker.get("quoteVolume", 0)
                ),
                "change_24h": float(
                    ticker.get("priceChangePercent", 0)
                ),
                "last_price": float(
                    ticker.get("lastPrice", 0)
                )
            }

        except (TypeError, ValueError):
            continue

    return ticker_map


def build_ranked_markets(cmc_listings, ticker_map):
    counts = {}

    for coin in cmc_listings:
        symbol = str(coin.get("symbol", "")).upper()
        counts[symbol] = counts.get(symbol, 0) + 1

    by_base = {}

    for symbol, market in ticker_map.items():
        by_base.setdefault(
            market["base"], []
        ).append((symbol, market))

    candidates = []

    for coin in cmc_listings:
        base = str(coin.get("symbol", "")).upper()

        # Avoid ambiguous duplicate CMC symbols.
        if counts.get(base, 0) > 1:
            continue

        matches = by_base.get(base, [])

        if not matches:
            continue

        symbol, market = max(
            matches,
            key=lambda x: x[1]["quote_volume"]
        )

        quote = coin.get("quote", {}).get("USD", {})

        candidates.append({
            "symbol": symbol,
            "rank": int(coin["cmc_rank"]),
            "name": coin.get("name", base),
            "base": base,
            "market": market,
            "cmc": {
                "market_cap": float(
                    quote.get("market_cap") or 0
                ),
                "volume_24h": float(
                    quote.get("volume_24h") or 0
                ),
                "change_24h": float(
                    quote.get("percent_change_24h") or 0
                ),
                "circulating": float(
                    coin.get("circulating_supply") or 0
                ),
                "total": float(
                    coin.get("total_supply") or 0
                ),
                "max": float(
                    coin.get("max_supply") or 0
                )
            }
        })

    return sorted(
        candidates,
        key=lambda x: x["rank"]
    )


# ==========================================================
# TECHNICAL INDICATORS
# ==========================================================

def get_klines(symbol, interval, limit=100):
    data = api_get(
        f"{BINANCE_BASE}/api/v3/klines",
        params={
            "symbol": symbol,
            "interval": interval,
            "limit": limit
        }
    )

    if not data or len(data) < 55:
        return []

    # Exclude currently forming candle.
    return data[:-1]


def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    result = mean(values[:period])

    for value in values[period:]:
        result = (
            value * multiplier
            + result * (1 - multiplier)
        )

    return result


def rsi(values, period=14):
    if len(values) <= period:
        return 50.0

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    avg_gain = mean(gains[:period])
    avg_loss = mean(losses[:period])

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
    return 100 - 100 / (1 + rs)


def volume_ratio(candles):
    if len(candles) < 22:
        return 0.0

    volumes = [
        float(row[5]) for row in candles
    ]

    baseline = mean(volumes[-21:-1])

    return (
        volumes[-1] / baseline
        if baseline > 0 else 0.0
    )


def validated_15m_volume(candles):
    if len(candles) < 25:
        return 0.0, 0

    volumes = [
        float(row[5]) for row in candles
    ]

    baseline_values = volumes[-23:-3]
    baseline = (
        mean(baseline_values)
        if baseline_values else 0.0
    )

    if baseline <= 0:
        return 0.0, 0

    recent = volumes[-3:]
    ratio = mean(recent) / baseline

    passed = sum(
        1 for value in recent
        if value / baseline >= MIN_RECENT_15M_CANDLE_RATIO
    )

    return ratio, passed


def candle_reversal(candles):
    if len(candles) < 3:
        return False

    prev = candles[-2]
    cur = candles[-1]

    po, pc = float(prev[1]), float(prev[4])
    op, cl = float(cur[1]), float(cur[4])

    high = float(cur[2])
    low = float(cur[3])

    body = abs(cl - op)
    lower_wick = min(op, cl) - low

    bullish_engulf = (
        pc < po
        and cl > op
        and op <= pc
        and cl >= po
    )

    pin_bar = (
        cl > op
        and lower_wick > max(
            body * 1.5,
            (high - low) * 0.35
        )
    )

    return bullish_engulf or pin_bar


def support_level(candles):
    lows = [
        float(row[3])
        for row in candles[-40:]
    ]

    return min(lows) if lows else 0.0


def fibonacci_level(candles, price):
    if len(candles) < 20:
        return 0.0, "Unavailable"

    recent = candles[-100:]

    high = max(
        float(row[2]) for row in recent
    )

    low = min(
        float(row[3]) for row in recent
    )

    if high <= low:
        return 0.0, "Unavailable"

    levels = {
        "0.382": high - (high - low) * 0.382,
        "0.500": high - (high - low) * 0.500,
        "0.618": high - (high - low) * 0.618,
        "0.786": high - (high - low) * 0.786
    }

    name, value = min(
        levels.items(),
        key=lambda x: abs(x[1] - price)
    )

    distance = (
        abs(value - price) / price
        if price else 1
    )

    if distance <= MAX_SUPPORT_FIB_DISTANCE:
        return value, name

    return value, f"{name} (not nearby)"


def market_structure(candles):
    if len(candles) < 12:
        return "Unavailable"

    highs = [
        float(row[2])
        for row in candles[-12:]
    ]

    lows = [
        float(row[3])
        for row in candles[-12:]
    ]

    if (
        highs[-1] > max(highs[:6])
        and lows[-1] > min(lows[:6])
    ):
        return "Bullish"

    if (
        highs[-1] < max(highs[:6])
        and lows[-1] < min(lows[:6])
    ):
        return "Bearish"

    return "Sideways"


# ==========================================================
# FUNDAMENTAL SCORE
# ==========================================================

def fundamental_score(cmc):
    score = 35

    cap = cmc["market_cap"]
    vol = cmc["volume_24h"]

    circ = cmc["circulating"]
    total = cmc["total"]
    maximum = cmc["max"]

    if cap >= 1_000_000_000:
        score += 25
    elif cap >= 250_000_000:
        score += 19
    elif cap >= 50_000_000:
        score += 12
    elif cap >= 10_000_000:
        score += 6

    ratio = vol / cap if cap > 0 else 0

    if 0.03 <= ratio <= 0.35:
        score += 20
    elif (
        0.01 <= ratio < 0.03
        or 0.35 < ratio <= 0.70
    ):
        score += 12
    elif ratio > 0.70:
        score += 5

    if maximum > 0 and circ > 0:
        score += (
            15 if circ / maximum >= 0.70
            else 9 if circ / maximum >= 0.40
            else 3
        )

    elif total > 0 and circ > 0:
        score += (
            12 if circ / total >= 0.70
            else 6
        )

    else:
        score += 5

    if cmc["change_24h"] > 0:
        score += 5

    return max(0, min(100, int(score)))


# ==========================================================
# SMART MONEY / PUBLIC TRADE PROXY
# ==========================================================

def get_smart_money_data(symbol):
    depth = api_get(
        f"{BINANCE_BASE}/api/v3/depth",
        params={
            "symbol": symbol,
            "limit": 20
        }
    )

    trades = api_get(
        f"{BINANCE_BASE}/api/v3/aggTrades",
        params={
            "symbol": symbol,
            "limit": 1000
        }
    )

    bid_value = 0.0
    ask_value = 0.0

    if depth:
        bid_value = sum(
            float(p) * float(q)
            for p, q in depth.get("bids", [])
        )

        ask_value = sum(
            float(p) * float(q)
            for p, q in depth.get("asks", [])
        )

    book_total = bid_value + ask_value

    book_ratio = (
        bid_value / book_total
        if book_total else 0.5
    )

    buy_quote = 0.0
    sell_quote = 0.0

    trade_values = []
    parsed = []

    if trades:
        for trade in trades:
            try:
                value = (
                    float(trade["p"])
                    * float(trade["q"])
                )

                buyer_maker = bool(trade["m"])

                parsed.append((value, buyer_maker))
                trade_values.append(value)

                if buyer_maker:
                    sell_quote += value
                else:
                    buy_quote += value

            except (
                KeyError,
                TypeError,
                ValueError
            ):
                continue

    total = buy_quote + sell_quote

    cvd_ratio = (
        (buy_quote - sell_quote) / total
        if total else 0.0
    )

    cvd = (
        "Positive" if cvd_ratio > MIN_CVD_RATIO
        else "Negative" if cvd_ratio < -MIN_CVD_RATIO
        else "Neutral"
    )

    large_buy = 0
    large_sell = 0

    if trade_values:
        threshold = max(
            10000.0,
            median(trade_values) * 10
        )

        for value, buyer_maker in parsed:
            if value >= threshold:
                if buyer_maker:
                    large_sell += 1
                else:
                    large_buy += 1

    score = (
        50
        + int((book_ratio - 0.5) * 60)
        + int(cvd_ratio * 35)
    )

    score += (
        10 if large_buy > large_sell
        else -10 if large_sell > large_buy
        else 0
    )

    score = max(0, min(100, score))

    if (
        book_ratio >= MIN_BOOK_RATIO
        and cvd_ratio >= MIN_CVD_RATIO
    ):
        pressure = "Strong"

    elif (
        book_ratio >= 0.52
        or cvd_ratio > 0.03
    ):
        pressure = "Moderate"

    else:
        pressure = "Weak"

    return {
        "score": score,
        "pressure": pressure,
        "cvd": cvd,
        "cvd_ratio": cvd_ratio,
        "large_buy": large_buy,
        "large_sell": large_sell,
        "book_ratio": book_ratio
    }


# ==========================================================
# BTC MARKET FILTER
# ==========================================================

def btc_market_filter():
    candles = get_klines(
        "BTCUSDT",
        "1h",
        100
    )

    if len(candles) < 55:
        return "Unavailable"

    closes = [
        float(row[4])
        for row in candles
    ]

    e20 = ema(closes, 20)
    e50 = ema(closes, 50)

    if (
        e20 and e50
        and closes[-1] > e20 > e50
    ):
        return "Bullish"

    if (
        e20 and e50
        and closes[-1] < e20 < e50
    ):
        return "Bearish"

    return "Neutral"


# ==========================================================
# COIN ANALYSIS
# ==========================================================

def analyze_coin(item, btc_filter):
    symbol = item["symbol"]

    candles = {}

    for tf in ("5m", "15m", "1h", "4h"):
        candles[tf] = get_klines(
            symbol,
            tf,
            100
        )

        time.sleep(REQUEST_DELAY)

        if len(candles[tf]) < 55:
            return None

    closes = {
        tf: [
            float(row[4])
            for row in rows
        ]
        for tf, rows in candles.items()
    }

    price = closes["5m"][-1]

    # EMA
    e20_15 = ema(closes["15m"], 20)
    e50_15 = ema(closes["15m"], 50)

    e20_1h = ema(closes["1h"], 20)
    e50_1h = ema(closes["1h"], 50)

    e20_4h = ema(closes["4h"], 20)
    e50_4h = ema(closes["4h"], 50)

    # V5.5 BALANCED MTF
    # 4H: Close above EMA50 (major trend)
    # 1H: Close above EMA50 (trend confirmation)
    # 15M: Close above EMA20 (entry momentum)

    mtf_4h = bool(
        e50_4h
        and closes["4h"][-1] > e50_4h
    )

    mtf_1h = bool(
        e50_1h
        and closes["1h"][-1] > e50_1h
    )

    mtf_15m = bool(
        e20_15
        and closes["15m"][-1] > e20_15
    )

    mtf_bullish = (
        mtf_4h
        and mtf_1h
        and mtf_15m
    )

    # RSI
    rsi_value = rsi(closes["1h"])

    # Volume
    vol5 = volume_ratio(candles["5m"])
    vol15 = volume_ratio(candles["15m"])

    vol15_valid, vol15_passed = (
        validated_15m_volume(candles["15m"])
    )

    volume_ok = (
        vol15_valid >= MIN_VALIDATED_15M_VOLUME
        and vol15_passed >= MIN_RECENT_15M_CANDLES_PASS
    )

    # Reversal
    reversal_5m = candle_reversal(candles["5m"])
    reversal_15m = candle_reversal(candles["15m"])
    reversal = reversal_5m or reversal_15m

    # Support and Fibonacci
    support = support_level(candles["1h"])

    fib, fib_name = fibonacci_level(
        candles["4h"],
        price
    )

    structure = market_structure(candles["1h"])

    near_support = (
        support > 0
        and abs(price - support) / price
        <= MAX_SUPPORT_FIB_DISTANCE
    )

    near_fib = (
        fib > 0
        and abs(price - fib) / price
        <= MAX_SUPPORT_FIB_DISTANCE
    )

    near_zone = near_support or near_fib

    # Fundamental
    fundamental = fundamental_score(item["cmc"])

    # Smart Money proxy
    smart = get_smart_money_data(symbol)

    time.sleep(REQUEST_DELAY)

    # Strict confirmations
    btc_ok = btc_filter == "Bullish"

    rsi_ok = (
        RSI_MIN <= rsi_value <= RSI_MAX
    )

    whale_ok = (
        smart["large_buy"] >= MIN_LARGE_BUYS
        and smart["large_buy"] > smart["large_sell"]
    )

    pressure_ok = (
        smart["pressure"] == "Strong"
    )

    cvd_ok = (
        smart["cvd"] == "Positive"
    )

    structure_ok = (
        structure == "Bullish"
    )

    # Score: maximum 120
    score = 0

    score += 20 if mtf_bullish else 0
    score += 15 if volume_ok else 0
    score += 12 if reversal else 0
    score += 10 if structure_ok else 0
    score += 8 if near_zone else 0
    score += 10 if rsi_ok else 0

    score += int(fundamental * 0.15)
    score += int(smart["score"] * 0.20)

    score += (
        10 if whale_ok and cvd_ok and pressure_ok
        else 0
    )

    score = min(120, score)

    # Confirmation list
    confirmations = {
        "MTF bullish (4H/1H/15M)": mtf_bullish,
        "Validated 15m volume >= 1.10x": volume_ok,
        "Bullish reversal (5m or 15m)": reversal,
        "Strong buying pressure": pressure_ok,
        "Positive Spot CVD": cvd_ok,
        "Large buys > large sells": whale_ok,
        "Bullish market structure": structure_ok,
        "Near support or Fibonacci": near_zone,
        "BTC market Bullish": btc_ok,
        "RSI within 45-70": rsi_ok,
        "Score >= 82": score >= MIN_BUY_SCORE
    }

    # Stop loss only from nearby support/Fibonacci
    stop_candidates = []

    if near_support and 0 < support < price:
        stop_candidates.append(support)

    if near_fib and 0 < fib < price:
        stop_candidates.append(fib)

    stop = (
        max(stop_candidates) * 0.995
        if stop_candidates else 0
    )

    risk_pct = (
        ((price - stop) / price) * 100
        if stop > 0 and price > stop
        else 99
    )

    risk_ok = (
        0 < risk_pct <= MAX_RISK_PERCENT
    )

    confirmations["Stop risk <= 4%"] = risk_ok

    all_pass = all(confirmations.values())

    passed_count = sum(
        1 for value in confirmations.values()
        if value
    )

    total_count = len(confirmations)

    if not all_pass:
        failed = [
            name
            for name, passed in confirmations.items()
            if not passed
        ]

        return {
            "symbol": symbol,
            "rank": item["rank"],
            "score": score,
            "passed_count": passed_count,
            "total_count": total_count,
            "failed": failed
        }

    # Entry and targets
    risk_per_unit = price - stop

    return {
        "symbol": symbol,
        "name": item["name"],
        "rank": item["rank"],
        "price": price,
        "score": score,
        "fundamental": fundamental,
        "smart": smart,
        "structure": structure,
        "rsi": rsi_value,
        "vol5": vol5,
        "vol15": vol15,
        "vol15_valid": vol15_valid,
        "vol15_passed": vol15_passed,
        "support": support,
        "near_support": near_support,
        "fib": fib,
        "fib_name": fib_name,
        "entry": price,
        "sl": stop,
        "tp1": price + risk_per_unit * REWARD_RISK_1,
        "tp2": price + risk_per_unit * REWARD_RISK_2,
        "risk_pct": risk_pct,
        "btc": btc_filter,
        "confirmations": confirmations
    }


# ==========================================================
# PRICE FORMAT
# ==========================================================

def fmt_price(value):
    if value >= 1000:
        return f"{value:.2f}"

    if value >= 1:
        return f"{value:.5f}"

    if value >= 0.01:
        return f"{value:.6f}"

    return f"{value:.8f}"


# ==========================================================
# TELEGRAM SIGNAL FORMAT
# ==========================================================

def format_signal(result):
    smart = result["smart"]

    lines = [
        f"🚀 ALPHA PRO SCANNER {VERSION}",
        "━━━━━━━━━━━━━━━━━━",
        f"🪙 {result['symbol']} | CMC Rank #{result['rank']}",
        "📌 Status: STRICT CONFIRMED SPOT BUY",
        f"📊 Score: {result['score']}/120",
        f"🏛 CMC Market Fundamentals: {result['fundamental']}/100",
        f"🧠 Smart Money Proxy Score: {smart['score']}/100",
        f"💹 Buying Pressure: {smart['pressure']}",
        f"🐋 Large Buy/Sell Trades: {smart['large_buy']} / {smart['large_sell']}",
        f"📈 Binance Spot CVD: {smart['cvd']}",
        f"🏗 Market Structure: {result['structure']}",
        f"📉 RSI (1H): {result['rsi']:.1f}",
        f"🔊 Volume 5m/15m raw: {result['vol5']:.2f}x / {result['vol15']:.2f}x",
        f"🔊 15m validated volume: {result['vol15_valid']:.2f}x ({result['vol15_passed']}/3 candles passed)",
        f"🟦 BTC Market: {result['btc']}",
        f"📍 Support: {fmt_price(result['support'])}",
        f"📐 Fibonacci: {result['fib_name']} | {fmt_price(result['fib'])}",
        "━━━━━━━━━━━━━━━━━━",
        f"🟢 Reference Entry: {fmt_price(result['entry'])}",
        f"🔴 Reference SL: {fmt_price(result['sl'])}",
        f"🎯 TP1 (2R): {fmt_price(result['tp1'])}",
        f"🎯 TP2 (3R): {fmt_price(result['tp2'])}",
        f"⚠️ Estimated Risk: {result['risk_pct']:.2f}%",
        "━━━━━━━━━━━━━━━━━━",
        "✅ All strict confirmation conditions passed.",
        "ℹ️ Public exchange data are estimates, not verified institutional identity.",
        "⚠️ Not financial advice. Verify the chart before trading."
    ]

    return "\n".join(lines)


# ==========================================================
# FILTER FAILURE ANALYTICS
# ==========================================================

def print_analytics(
    individual_failures,
    primary_failures,
    near_misses,
    scanned,
    unavailable,
    errors,
    sent,
    cooldown
):
    print("\n")
    print("=" * 55)
    print("       ALPHA PRO V5.5 FILTER ANALYTICS")
    print("=" * 55)

    print(f"Coins scanned: {scanned}")
    print(f"Data unavailable: {unavailable}")
    print(f"Scan errors: {errors}")
    print(f"Strict Buy signals: {sent}")
    print(f"Cooldown blocked: {cooldown}")

    print("\n--- INDIVIDUAL FILTER FAILURE COUNT ---")

    if individual_failures:
        for name, count in individual_failures.most_common():
            print(f"{name}: {count}")
    else:
        print("No filter failures recorded.")

    print("\n--- PRIMARY FAILURE COUNT ---")

    if primary_failures:
        for name, count in primary_failures.most_common():
            print(f"{name}: {count}")
    else:
        print("No primary failures recorded.")

    print("\n--- NEAR-MISS COINS ---")

    if near_misses:
        for item in sorted(
            near_misses,
            key=lambda x: (
                x["passed_count"],
                x["score"]
            ),
            reverse=True
        )[:10]:
            print(
                f"{item['symbol']} | "
                f"CMC #{item['rank']} | "
                f"Score {item['score']}/120 | "
                f"Passed {item['passed_count']}/"
                f"{item['total_count']} | "
                f"Failed: {', '.join(item['failed'])}"
            )
    else:
        print("No near-miss coins.")

    print("=" * 55)
    print("END FILTER ANALYTICS")
    print("=" * 55)


# ==========================================================
# MAIN
# ==========================================================

def main():
    print("=" * 55)
    print(f"STARTING ALPHA PRO SCANNER {VERSION}")
    print("=" * 55)

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("ERROR: Telegram secrets missing.")
        return

    if not CMC_API_KEY:
        print("ERROR: CMC_API_KEY secret missing.")
        return

    state = load_state()

    listings = get_cmc_listings()

    if not listings:
        print("CMC listings unavailable.")
        return

    ticker_map = get_binance_spot_data()

    if not ticker_map:
        print("Binance Spot market data unavailable.")
        return

    markets = build_ranked_markets(
        listings,
        ticker_map
    )

    if not markets:
        print("No unambiguous CMC-ranked Binance USDT Spot pairs.")
        return

    # Rotating batch
    offset = (
        int(state.get("batch_offset", 0))
        % len(markets)
    )

    batch = markets[
        offset:offset + BATCH_SIZE
    ]

    if len(batch) < BATCH_SIZE:
        batch += markets[
            :BATCH_SIZE - len(batch)
        ]

    state["batch_offset"] = (
        offset + BATCH_SIZE
    ) % len(markets)

    btc_filter = btc_market_filter()

    print(f"CMC assets received: {len(listings)}")
    print(f"Binance USDT Spot matches: {len(markets)}")
    print(f"Deep scan this run: {len(batch)}")
    print(f"BTC Market: {btc_filter}")

    sent = 0
    errors = 0
    unavailable = 0
    passed_but_cooldown = 0

    individual_failures = Counter()
    primary_failures = Counter()
    near_misses = []

    scanned = 0

    for index, item in enumerate(batch, 1):
        scanned += 1

        print(
            f"\n[{index}/{len(batch)}] "
            f"{item['symbol']} CMC #{item['rank']}"
        )

        try:
            result = analyze_coin(
                item,
                btc_filter
            )

            if result is None:
                unavailable += 1
                print(f"DATA UNAVAILABLE: {item['symbol']}")
                continue

            if "failed" in result:
                failed = result["failed"]

                for name in failed:
                    individual_failures[name] += 1

                if failed:
                    primary_failures[failed[0]] += 1

                near_misses.append(result)

                print(
                    f"NO SIGNAL {result['symbol']}: "
                    f"Passed {result['passed_count']}/"
                    f"{result['total_count']} | "
                    f"Score {result['score']}/120"
                )

                print("Failed: " + ", ".join(failed))
                continue

            # All strict conditions passed.
            key = "STRICT_BUY:" + result["symbol"]

            if not alert_allowed(key, state):
                passed_but_cooldown += 1

                print(
                    f"BUY conditions passed but cooldown active: "
                    f"{result['symbol']}"
                )
                continue

            if telegram_send(format_signal(result)):
                mark_alert(key, state)
                sent += 1

                print(
                    f"STRICT BUY ALERT SENT: {result['symbol']}"
                )
            else:
                print(
                    f"Telegram delivery failed: {result['symbol']}"
                )

            time.sleep(REQUEST_DELAY)

        except Exception as exc:
            errors += 1
            print(f"SCAN ERROR {item['symbol']}: {exc}")

    # Analytics in GitHub Actions logs.
    print_analytics(
        individual_failures=individual_failures,
        primary_failures=primary_failures,
        near_misses=near_misses,
        scanned=scanned,
        unavailable=unavailable,
        errors=errors,
        sent=sent,
        cooldown=passed_but_cooldown
    )

    save_state(state)

    summary = (
        f"🔒 ALPHA PRO SCANNER {VERSION}\n"
        f"CMC rank coverage: 1-{CMC_LIMIT}\n"
        f"CMC assets received: {len(listings)}\n"
        f"Binance USDT Spot matches: {len(markets)}\n"
        f"Deep scan this run: {len(batch)} coins\n"
        f"BTC Market: {btc_filter}\n"
        f"Strict Buy alerts sent: {sent}\n"
        f"Passed but cooldown active: {passed_but_cooldown}\n"
        f"Data unavailable: {unavailable}\n"
        f"Errors: {errors}\n"
        "Early Watch: OFF | Separate Whale Watch: OFF\n"
        "Telegram summary: OFF\n"
        "Filter Analytics: GitHub Actions Logs"
    )

    print("\n" + summary)


if __name__ == "__main__":
    main()

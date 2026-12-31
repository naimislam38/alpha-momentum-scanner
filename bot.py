import os
import io
import json
import time
import math
import requests
from datetime import datetime, timezone, timedelta

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

# ============================================================
# ALPHA PRO SCANNER V7.1 - FOUR ENGINE EDITION
# BINANCE SPOT + GATE SPOT | ALL ELIGIBLE USDT SPOT PAIRS
# ENGINE 1: CMC TOP 800 STRONG BUY
# ENGINE 2: CMC TOP 800 BOTTOM REVERSAL
# ENGINE 3: ALL-MARKET ALTCOIN SMART BUY
# ENGINE 4: EARLY PRE-PUMP (GREEN 9/12+) + 4H CHART IMAGE
# ============================================================

VERSION = "7.1"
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

# Existing Strong BUY / Bottom Reversal settings (V7.0 retained)
SMART_MIN_SCORE = 75
MIN_VOLUME_RATIO = 1.10
MAX_RISK_PERCENT = 4.0
MIN_RSI = 40
MAX_RSI = 75
MIN_CVD_RATIO = 0.05
MIN_BOOK_RATIO = 0.45

BR_MIN_SCORE = 7
BR_MIN_7D_CHANGE = -8.0
BR_MIN_1H_CHANGE = 0.20
BR_MIN_1H_RVOL = 1.20
BR_MIN_4H_RVOL = 1.10
BR_MIN_1D_RVOL = 1.00
BR_MIN_LOWER_WICK = 0.15
BR_MAX_RSI_1H = 75
BR_MAX_RSI_4H = 75
BR_MIN_BTC_RS = 1.00

# Existing All-Market Altcoin Engine settings
ALT_MIN_SCORE = 70
ALT_MIN_QUOTE_VOLUME_24H = 500_000
ALT_MIN_RVOL_15M = 1.20
ALT_MIN_RVOL_1H = 1.30
ALT_MIN_RSI = 40
ALT_MAX_RSI = 75
ALT_MIN_CVD = 0.00
ALT_MIN_BTC_RS = -1.00
ALT_MAX_RISK_PERCENT = 4.0
ALT_COOLDOWN_HOURS = 6

# New Early Pre-Pump Engine settings
PREPUMP_MIN_SCORE = 9                 # GREEN confirmation: 9/12 or higher
PREPUMP_MIN_QUOTE_VOLUME_24H = 500_000
PREPUMP_MIN_CHANGE_5M = 0.20
PREPUMP_MIN_CHANGE_1H = 0.20
PREPUMP_MIN_RVOL_5M = 1.50
PREPUMP_MIN_RVOL_5M_TREND = 1.20
PREPUMP_MIN_RSI = 40
PREPUMP_MAX_RSI = 85                  # Allows strong momentum; overbought is separately warned
PREPUMP_SMC_MIN_LEVELS = 2            # At least 2 of PDH / PDL / Equilibrium above
PREPUMP_COOLDOWN_HOURS = 6
PREPUMP_MACD_LOOKBACK = 3

# Avoid stablecoins, fiat pairs and common leveraged wrappers.
EXCLUDED_BASES = {
    "USDT", "USDC", "BUSD", "FDUSD", "TUSD", "USDP", "DAI", "USDE",
    "USDS", "UST", "USTC", "USDD", "EUR", "EURC", "TRY", "BRL", "BIDR",
    "IDRT", "UAH", "ZAR", "GBP", "AUD", "JPY", "RUB", "PLN", "RON"
}
LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR", "2L", "2S", "3L", "3S", "5L", "5S")

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": f"AlphaProScanner/{VERSION}"})


# -------------------------- UTILITIES --------------------------

def log(message):
    print(f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] {message}", flush=True)


def safe_float(value, default=0.0):
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def http_get(url, params=None, headers=None):
    try:
        response = SESSION.get(url, params=params, headers=headers, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        time.sleep(REQUEST_DELAY)
        return data
    except Exception as exc:
        log(f"API ERROR: {url} | {exc}")
        return None


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except Exception:
        return default


def save_json(path, data):
    try:
        with open(path, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
    except Exception as exc:
        log(f"SAVE ERROR {path}: {exc}")


def send_telegram(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        log("Telegram secrets missing.")
        return False
    try:
        response = SESSION.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat_id, "text": message, "disable_web_page_preview": True},
            timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            log(f"TELEGRAM ERROR: {result}")
            return False
        return True
    except Exception as exc:
        log(f"TELEGRAM SEND FAILED: {exc}")
        return False


def fmt_price(value):
    value = safe_float(value)
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:.5f}".rstrip("0").rstrip(".")
    if value >= 0.01:
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return f"{value:.8f}".rstrip("0").rstrip(".")


def fmt_indicator(value):
    return f"{value:.1f}" if value is not None else "N/A"


def is_leveraged_or_excluded(symbol):
    symbol = str(symbol or "").upper()
    if symbol in EXCLUDED_BASES:
        return True
    return any(symbol.endswith(suffix) for suffix in LEVERAGED_SUFFIXES)


def pass_text(value):
    return "PASS" if value else "FAIL"


def local_time_text():
    return (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%m/%d %H:%M (UTC+6)")


# -------------------------- CMC --------------------------

def get_cmc_assets():
    api_key = os.getenv("CMC_API_KEY", "").strip()
    if not api_key:
        log("CMC_API_KEY missing; CMC engines unavailable, all-market engines can still scan.")
        return []

    cache = load_json(CACHE_FILE, {})
    now = int(time.time())
    if cache.get("timestamp", 0) + 3600 > now and cache.get("assets"):
        log("Using cached CMC assets.")
        return cache["assets"]

    data = http_get(
        f"{CMC_BASE}/v1/cryptocurrency/listings/latest",
        params={"start": 1, "limit": CMC_LIMIT, "convert": "USD", "sort": "market_cap", "sort_dir": "desc"},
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
            "percent_7d": safe_float(quote.get("percent_change_7d")),
            "percent_30d": safe_float(quote.get("percent_change_30d"))
        })
    save_json(CACHE_FILE, {"timestamp": now, "assets": assets})
    return assets


def build_cmc_map(assets):
    counts = {}
    for asset in assets:
        symbol = asset.get("symbol", "")
        counts[symbol] = counts.get(symbol, 0) + 1
    return {a["symbol"]: a for a in assets if a.get("symbol") and counts.get(a["symbol"]) == 1}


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
    if not asset or asset.get("rank") is None:
        return 0
    rank = safe_float(asset.get("rank"), 1000)
    cap = safe_float(asset.get("market_cap"))
    volume = safe_float(asset.get("volume_24h"))
    score = 0
    if rank <= 50:
        score += 40
    elif rank <= 200:
        score += 32
    elif rank <= 500:
        score += 24
    elif rank <= 800:
        score += 16
    turnover = volume / cap if cap > 0 else 0
    if cap > 5_000_000_000:
        score += 25
    elif cap > 1_000_000_000:
        score += 20
    elif cap > 100_000_000:
        score += 14
    elif cap > 20_000_000:
        score += 8
    if turnover >= 0.10:
        score += 20
    elif turnover >= 0.04:
        score += 15
    elif turnover >= 0.01:
        score += 10
    if safe_float(asset.get("percent_30d")) > -20:
        score += 15
    return min(100, score)


# -------------------------- INDICATORS --------------------------

def ema(values, period):
    if len(values) < period:
        return None
    multiplier = 2.0 / (period + 1)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = item * multiplier + value * (1 - multiplier)
    return value


def ema_series(values, period):
    if len(values) < period:
        return [None] * len(values)
    result = [None] * (period - 1)
    current = sum(values[:period]) / period
    result.append(current)
    multiplier = 2.0 / (period + 1)
    for item in values[period:]:
        current = item * multiplier + current * (1 - multiplier)
        result.append(current)
    return result


def rsi(values, period=14):
    if len(values) < period + 1:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for index in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[index]) / period
        avg_loss = (avg_loss * (period - 1) + losses[index]) / period
    if avg_loss == 0:
        return 100.0
    return 100 - (100 / (1 + avg_gain / avg_loss))


def macd_state(values):
    if len(values) < 40:
        return False, False
    fast = ema_series(values, 12)
    slow = ema_series(values, 26)
    line = [None if a is None or b is None else a - b for a, b in zip(fast, slow)]
    valid = [item for item in line if item is not None]
    if len(valid) < 2:
        return False, False
    return valid[-1] > 0, valid[-1] > valid[-2]


def macd_bullish_cross(values, lookback=3):
    """True when MACD line crosses above its 9-period signal in recent closed candles."""
    if len(values) < 45:
        return False
    fast = ema_series(values, 12)
    slow = ema_series(values, 26)
    macd_line = [None if a is None or b is None else a - b for a, b in zip(fast, slow)]
    start = next((i for i, item in enumerate(macd_line) if item is not None), len(macd_line))
    valid_line = [item for item in macd_line[start:] if item is not None]
    if len(valid_line) < 12:
        return False
    signal_valid = ema_series(valid_line, 9)
    pairs = []
    for line_value, signal_value in zip(valid_line, signal_valid):
        if signal_value is not None:
            pairs.append((line_value, signal_value))
    if len(pairs) < 2:
        return False
    recent = pairs[-(lookback + 1):]
    for previous, current in zip(recent, recent[1:]):
        if previous[0] <= previous[1] and current[0] > current[1]:
            return True
    return False


def obv_rising(candles, lookback=5):
    if len(candles) < lookback + 2:
        return False
    obv_values = [0.0]
    for previous, current in zip(candles, candles[1:]):
        value = obv_values[-1]
        if current["close"] > previous["close"]:
            value += current["volume"]
        elif current["close"] < previous["close"]:
            value -= current["volume"]
        obv_values.append(value)
    return obv_values[-1] > obv_values[-1 - lookback]


def volume_ratio(candles, period=20):
    if len(candles) < period + 1:
        return 0.0
    previous = candles[-period-1:-1]
    average = sum(safe_float(item.get("quote_volume")) for item in previous) / period
    current = safe_float(candles[-1].get("quote_volume"))
    return current / average if average > 0 else 0.0


def five_min_volume_trend(candles, period=20):
    """Compare the last three completed 5m quote-volume bars with prior 20-bar mean."""
    if len(candles) < period + 3:
        return False, 0.0
    baseline_rows = candles[-(period + 3):-3]
    last_three = candles[-3:]
    baseline = sum(x["quote_volume"] for x in baseline_rows) / len(baseline_rows)
    recent_average = sum(x["quote_volume"] for x in last_three) / 3
    ratio = recent_average / baseline if baseline > 0 else 0.0
    above_count = sum(1 for x in last_three if x["quote_volume"] >= baseline)
    return ratio >= PREPUMP_MIN_RVOL_5M_TREND and above_count >= 2, ratio


def candle_lower_wick(candle):
    span = candle["high"] - candle["low"]
    if span <= 0:
        return 0.0
    body_low = min(candle["open"], candle["close"])
    return max(0.0, (body_low - candle["low"]) / span)


def market_structure(candles):
    if len(candles) < 12:
        return False
    highs = [item["high"] for item in candles[-12:]]
    lows = [item["low"] for item in candles[-12:]]
    return highs[-1] > max(highs[-6:-1]) and lows[-1] > min(lows[-6:-1])


def find_support_and_fib(candles, price):
    recent = candles[-50:]
    lows = [item["low"] for item in recent]
    highs = [item["high"] for item in recent]
    support = min(lows) if lows else price
    swing_high = max(highs) if highs else price
    fib382 = swing_high - (swing_high - support) * 0.382
    distances = [abs(price - support) / price, abs(price - fib382) / price] if price > 0 else []
    near = min(distances) <= 0.025 if distances else False
    return support, fib382, near


# -------------------------- EXCHANGE DATA --------------------------

def normalize_binance_klines(rows):
    result = []
    for row in rows or []:
        try:
            result.append({
                "time": int(row[0]) // 1000,
                "open": safe_float(row[1]), "high": safe_float(row[2]),
                "low": safe_float(row[3]), "close": safe_float(row[4]),
                "volume": safe_float(row[5]), "quote_volume": safe_float(row[7])
            })
        except Exception:
            continue
    return result


def normalize_gate_klines(rows):
    result = []
    for row in rows or []:
        try:
            # Gate candle fields: timestamp, quote volume, close, high, low, open, base volume.
            result.append({
                "time": int(row[0]), "open": safe_float(row[5]),
                "high": safe_float(row[3]), "low": safe_float(row[4]),
                "close": safe_float(row[2]), "volume": safe_float(row[6]),
                "quote_volume": safe_float(row[1])
            })
        except Exception:
            continue
    return sorted(result, key=lambda item: item["time"])


def interval_seconds(interval):
    return {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}.get(interval, 0)


def get_klines(exchange, symbol, interval, limit=100):
    if exchange == "BINANCE":
        rows = http_get(f"{BINANCE_BASE}/api/v3/klines", {"symbol": symbol, "interval": interval, "limit": limit})
        candles = normalize_binance_klines(rows)
    else:
        rows = http_get(f"{GATE_BASE}/spot/candlesticks", {"currency_pair": symbol, "interval": interval, "limit": limit})
        candles = normalize_gate_klines(rows)
    seconds = interval_seconds(interval)
    if not seconds:
        return candles
    now = int(time.time())
    return [item for item in candles if item["time"] + seconds <= now]


def get_tickers(exchange):
    if exchange == "BINANCE":
        data = http_get(f"{BINANCE_BASE}/api/v3/ticker/24hr")
        result = {}
        for item in data or []:
            symbol = item.get("symbol", "")
            if symbol.endswith("USDT"):
                result[symbol] = {
                    "last": safe_float(item.get("lastPrice")),
                    "change24": safe_float(item.get("priceChangePercent")),
                    "quote_volume": safe_float(item.get("quoteVolume"))
                }
        return result

    data = http_get(f"{GATE_BASE}/spot/tickers")
    result = {}
    for item in data or []:
        symbol = item.get("currency_pair", "")
        if symbol.endswith("_USDT"):
            result[symbol] = {
                "last": safe_float(item.get("last")),
                "change24": safe_float(item.get("change_percentage")),
                "quote_volume": safe_float(item.get("quote_volume"))
            }
    return result


def get_exchange_universe(exchange):
    if exchange == "BINANCE":
        data = http_get(f"{BINANCE_BASE}/api/v3/exchangeInfo")
        valid = set()
        for item in (data or {}).get("symbols", []):
            if (item.get("status") == "TRADING" and item.get("quoteAsset") == "USDT"
                    and item.get("isSpotTradingAllowed", True)):
                valid.add(item.get("symbol"))
        return valid

    data = http_get(f"{GATE_BASE}/spot/currency_pairs")
    return {
        item.get("id") for item in (data or [])
        if item.get("quote") == "USDT" and item.get("trade_status") == "tradable"
    }


def build_all_markets(exchange, valid_pairs, tickers, cmc_map):
    markets = []
    for pair in valid_pairs:
        ticker = tickers.get(pair)
        if not ticker or ticker["last"] <= 0:
            continue
        base = pair[:-4] if exchange == "BINANCE" else pair[:-5]
        if not base or is_leveraged_or_excluded(base):
            continue
        asset = cmc_map.get(base)
        markets.append({"asset": asset or {
            "rank": None, "name": base, "symbol": base, "market_cap": 0,
            "volume_24h": ticker["quote_volume"], "percent_7d": 0, "percent_30d": 0
        }, "pair": pair, "ticker": ticker, "cmc_listed": asset is not None})
    markets.sort(key=lambda market: market["ticker"]["quote_volume"], reverse=True)
    return markets


# -------------------------- BTC REGIME --------------------------

def get_btc_market():
    candles_1h = get_klines("BINANCE", "BTCUSDT", "1h", 100)
    candles_4h = get_klines("BINANCE", "BTCUSDT", "4h", 100)
    if len(candles_1h) < 60 or len(candles_4h) < 60:
        log(f"BTC DATA WARNING | 1h={len(candles_1h)} 4h={len(candles_4h)} | required=60")
        return "UNKNOWN", 0.0
    closes_1h = [item["close"] for item in candles_1h]
    closes_4h = [item["close"] for item in candles_4h]
    ema_1h, ema_4h = ema(closes_1h, 50), ema(closes_4h, 50)
    if ema_1h is None or ema_4h is None:
        return "UNKNOWN", 0.0
    bullish = closes_1h[-1] > ema_1h and closes_4h[-1] > ema_4h
    bearish = closes_1h[-1] < ema_1h and closes_4h[-1] < ema_4h
    change = (closes_1h[-1] / closes_1h[-25] - 1) * 100 if closes_1h[-25] else 0.0
    if bullish:
        return "BULLISH", change
    if bearish:
        return "BEARISH", change
    return "NEUTRAL", change


# -------------------------- ORDER BOOK / FLOW --------------------------

def orderbook_and_flow(exchange, pair):
    bids, asks, trades_data = [], [], []
    buy_volume = sell_volume = 0.0
    if exchange == "BINANCE":
        orderbook = http_get(f"{BINANCE_BASE}/api/v3/depth", {"symbol": pair, "limit": 100})
        if orderbook:
            bids = [(safe_float(row[0]), safe_float(row[1])) for row in orderbook.get("bids", [])]
            asks = [(safe_float(row[0]), safe_float(row[1])) for row in orderbook.get("asks", [])]
        trades = http_get(f"{BINANCE_BASE}/api/v3/aggTrades", {"symbol": pair, "limit": 1000})
        for trade in trades or []:
            notional = safe_float(trade.get("q")) * safe_float(trade.get("p"))
            trades_data.append(("sell" if trade.get("m") else "buy", notional))
    else:
        orderbook = http_get(f"{GATE_BASE}/spot/order_book", {"currency_pair": pair, "limit": 100})
        if orderbook:
            bids = [(safe_float(row[0]), safe_float(row[1])) for row in orderbook.get("bids", [])]
            asks = [(safe_float(row[0]), safe_float(row[1])) for row in orderbook.get("asks", [])]
        trades = http_get(f"{GATE_BASE}/spot/trades", {"currency_pair": pair, "limit": 1000})
        for trade in trades or []:
            notional = safe_float(trade.get("amount")) * safe_float(trade.get("price"))
            trades_data.append((str(trade.get("side", "")).lower(), notional))

    for side, value in trades_data:
        if side == "buy":
            buy_volume += value
        elif side == "sell":
            sell_volume += value
    total = buy_volume + sell_volume
    cvd = (buy_volume - sell_volume) / total if total > 0 else 0.0
    bid_value = sum(price * qty for price, qty in bids)
    ask_value = sum(price * qty for price, qty in asks)
    book = bid_value / (bid_value + ask_value) if bid_value + ask_value > 0 else 0.0
    notionals = sorted(value for _, value in trades_data if value > 0)
    threshold = notionals[int(0.95 * (len(notionals) - 1))] if len(notionals) >= 20 else float("inf")
    large_buys = sum(1 for side, value in trades_data if side == "buy" and value >= threshold)
    large_sells = sum(1 for side, value in trades_data if side == "sell" and value >= threshold)
    if cvd >= 0.12 and book >= MIN_BOOK_RATIO:
        pressure = "STRONG"
    elif cvd > 0:
        pressure = "MODERATE"
    else:
        pressure = "WEAK"
    return {"cvd": cvd, "book": book, "large_buys": large_buys,
            "large_sells": large_sells, "pressure": pressure}


# -------------------------- SCORING --------------------------

def smart_buy_score(data):
    score = 0
    if data["mtf"]: score += 20
    if data["vr15"] >= MIN_VOLUME_RATIO: score += 15
    if data["reversal"]: score += 12
    if data["structure"]: score += 12
    if data["near_zone"]: score += 8
    if data["rsi15"] is not None and MIN_RSI <= data["rsi15"] <= MAX_RSI: score += 10
    score += round(data["fundamentals"] * 0.10)
    if data["flow"]["cvd"] >= MIN_CVD_RATIO: score += 10
    if data["flow"]["book"] >= MIN_BOOK_RATIO: score += 5
    if data["flow"]["large_buys"] > data["flow"]["large_sells"] and data["flow"]["large_buys"] >= 1: score += 8
    if data["ema15_bull"]: score += 5
    return min(120, score)


def bottom_checks(data):
    momentum_ok = data["macd1_rising"] or data["close1_above_ema20"]
    candle_ok = data["lower_wick"] >= BR_MIN_LOWER_WICK or data["reversal"]
    btc_ok = (data["btc_state"] in ("BULLISH", "NEUTRAL") or
              (data["btc_state"] == "BEARISH" and data["btc_rs"] >= BR_MIN_BTC_RS))
    return {
        "7D pullback": data["change7"] <= BR_MIN_7D_CHANGE,
        "1H momentum": data["change1h"] >= BR_MIN_1H_CHANGE,
        "1H volume": data["vr1"] >= BR_MIN_1H_RVOL,
        "4H volume": data["vr4"] >= BR_MIN_4H_RVOL,
        "1D volume": data["vr1d"] >= BR_MIN_1D_RVOL,
        "15M EMA bullish": data["ema15_bull"],
        "Momentum confirmation": momentum_ok,
        "Reversal candle/wick": candle_ok,
        "1H RSI": data["rsi1"] is not None and data["rsi1"] <= BR_MAX_RSI_1H,
        "4H RSI": data["rsi4"] is not None and data["rsi4"] <= BR_MAX_RSI_4H,
        "BTC relative strength": btc_ok,
        "Positive CVD": data["flow"]["cvd"] > 0,
        "Stop risk <=4%": data["risk"] <= MAX_RISK_PERCENT
    }


def altcoin_score(data):
    score = 0
    if data["vr15"] >= ALT_MIN_RVOL_15M: score += 15
    if data["vr1"] >= ALT_MIN_RVOL_1H: score += 15
    if data["ema15_bull"]: score += 10
    if data["mtf"]: score += 10
    if data["structure"]: score += 10
    if data["reversal"]: score += 8
    if data["rsi15"] is not None and ALT_MIN_RSI <= data["rsi15"] <= ALT_MAX_RSI: score += 10
    if data["flow"]["cvd"] > ALT_MIN_CVD: score += 10
    if data["flow"]["book"] >= MIN_BOOK_RATIO: score += 5
    if data["btc_rs"] >= ALT_MIN_BTC_RS: score += 5
    if data["macd1_rising"]: score += 2
    return min(100, score)


# -------------------------- EARLY PRE-PUMP ANALYSIS --------------------------

def build_prepump_checks(data):
    smc_count = sum([data["pdh_above"], data["pdl_above"], data["equilibrium_above"]])
    return {
        "5M momentum positive": data["change5"] >= PREPUMP_MIN_CHANGE_5M,
        "1H momentum positive": data["change1h"] >= PREPUMP_MIN_CHANGE_1H,
        "5M volume spike": data["vr5"] >= PREPUMP_MIN_RVOL_5M,
        "MACD bullish cross": data["macd_bull_cross"],
        "OBV rising": data["obv_rising"],
        "RSI 5M / 1H acceptable": (
            data["rsi5"] is not None and data["rsi1"] is not None and
            PREPUMP_MIN_RSI <= data["rsi5"] <= PREPUMP_MAX_RSI and
            PREPUMP_MIN_RSI <= data["rsi1"] <= PREPUMP_MAX_RSI
        ),
        "EMA 15M bullish": data["ema15_bull"],
        "EMA 1H bullish": data["ema1_bull"],
        "EMA 20 (4H) above": data["ema4_20_above"],
        "Previous 2 completed 15M candles positive": data["two_15m_positive"],
        "5M quote-volume trend": data["vol5_trend_pass"],
        "SMC: 2 of 3 levels above": smc_count >= PREPUMP_SMC_MIN_LEVELS
    }


def analyze_market(exchange, market, btc_state, btc_change, btc_dominance):
    asset, pair, ticker = market["asset"], market["pair"], market["ticker"]
    candles = {
        "5m": get_klines(exchange, pair, "5m", 80),
        "15m": get_klines(exchange, pair, "15m", 80),
        "1h": get_klines(exchange, pair, "1h", 80),
        "4h": get_klines(exchange, pair, "4h", 80),
        "1d": get_klines(exchange, pair, "1d", 40)
    }
    required = {"5m": 35, "15m": 35, "1h": 35, "4h": 35, "1d": 20}
    insufficient = {tf: len(items) for tf, items in candles.items() if len(items) < required[tf]}
    if insufficient:
        log(f"INSUFFICIENT CANDLES | {exchange} {pair} | {insufficient}")
        return None

    c5, c15, c1, c4, c1d = candles["5m"], candles["15m"], candles["1h"], candles["4h"], candles["1d"]
    close5 = [x["close"] for x in c5]
    close15 = [x["close"] for x in c15]
    close1 = [x["close"] for x in c1]
    close4 = [x["close"] for x in c4]
    close1d = [x["close"] for x in c1d]

    rsi5, rsi15, rsi1, rsi4, rsi1d = rsi(close5), rsi(close15), rsi(close1), rsi(close4), rsi(close1d)
    ema15_20 = ema(close15, 20)
    ema1_20 = ema(close1, 20)
    ema1_50 = ema(close1, 50)
    ema4_20 = ema(close4, 20)
    ema4_50 = ema(close4, 50)

    ema15_bull = ema15_20 is not None and close15[-1] > ema15_20
    ema1_bull = ema1_20 is not None and close1[-1] > ema1_20
    ema4_20_above = ema4_20 is not None and ticker["last"] > ema4_20
    mtf = (ema1_50 is not None and ema4_50 is not None and ema15_20 is not None
           and close1[-1] > ema1_50 and close4[-1] > ema4_50 and close15[-1] > ema15_20)

    vr5, vr15, vr1, vr4, vr1d = (volume_ratio(c5), volume_ratio(c15), volume_ratio(c1),
                                  volume_ratio(c4), volume_ratio(c1d))
    vol5_trend_pass, vol5_trend_ratio = five_min_volume_trend(c5)

    reversal = ((c5[-1]["close"] > c5[-1]["open"] and candle_lower_wick(c5[-1]) >= 0.25)
                or (c15[-1]["close"] > c15[-1]["open"] and candle_lower_wick(c15[-1]) >= 0.25))
    structure = market_structure(c15)
    support, fib382, near_zone = find_support_and_fib(c15, ticker["last"])
    flow = orderbook_and_flow(exchange, pair)
    fundamentals = fundamental_score(asset) if market["cmc_listed"] else 0

    change7 = (close1d[-1] / close1d[-8] - 1) * 100 if len(close1d) >= 8 and close1d[-8] else safe_float(asset.get("percent_7d"))
    change1h = (close1[-1] / close1[-2] - 1) * 100 if close1[-2] else 0.0
    change5 = (close5[-1] / close5[-2] - 1) * 100 if close5[-2] else 0.0
    macd1_above, macd1_rising = macd_state(close1)
    macdD_above, macdD_rising = macd_state(close1d)
    macd_bull_cross = macd_bullish_cross(close15, PREPUMP_MACD_LOOKBACK)
    obv_is_up = obv_rising(c15, 5)
    btc_rs = ticker["change24"] - btc_change
    lower_wick = max(candle_lower_wick(c5[-1]), candle_lower_wick(c15[-1]))

    # Previous 24h range from six completed 4H candles, excluding the latest closed 4H candle.
    previous_24h = c4[-7:-1]
    pdh = max(item["high"] for item in previous_24h)
    pdl = min(item["low"] for item in previous_24h)
    equilibrium = (pdh + pdl) / 2.0
    pdh_above = ticker["last"] > pdh
    pdl_above = ticker["last"] > pdl
    equilibrium_above = ticker["last"] > equilibrium

    # Break of the highest high of the last seven completed daily candles.
    seven_day_high = max(item["high"] for item in c1d[-7:])
    breaking_7d_high = ticker["last"] > seven_day_high
    two_15m_positive = all(item["close"] > item["open"] for item in c15[-2:])

    ranges = [item["high"] - item["low"] for item in c15[-14:]]
    atr = sum(ranges) / len(ranges) if ranges else ticker["last"] * 0.02
    entry = ticker["last"]
    stop = min(support, entry - 1.5 * atr)
    if stop <= 0 or stop >= entry:
        stop = entry - 1.5 * atr
    risk = ((entry - stop) / entry) * 100 if entry > 0 else 99.0
    tp1, tp2 = entry + (entry - stop) * 2, entry + (entry - stop) * 3

    data = {
        "exchange": exchange, "pair": pair, "asset": asset, "cmc_listed": market["cmc_listed"],
        "quote_volume": ticker["quote_volume"], "price": ticker["last"],
        "change5": change5, "change1h": change1h, "change24": ticker["change24"], "change7": change7,
        "vr5": vr5, "vr15": vr15, "vr1": vr1, "vr4": vr4, "vr1d": vr1d,
        "rsi5": rsi5, "rsi15": rsi15, "rsi1": rsi1, "rsi4": rsi4, "rsi1d": rsi1d,
        "ema15_bull": ema15_bull, "ema1_bull": ema1_bull, "ema4_20_above": ema4_20_above,
        "mtf": mtf, "structure": structure, "reversal": reversal,
        "near_zone": near_zone, "macd1_above": macd1_above, "macd1_rising": macd1_rising,
        "macdD_above": macdD_above, "macdD_rising": macdD_rising,
        "macd_bull_cross": macd_bull_cross, "obv_rising": obv_is_up,
        "lower_wick": lower_wick, "btc_rs": btc_rs, "btc_state": btc_state,
        "btc_dominance": btc_dominance, "fundamentals": fundamentals, "flow": flow,
        "support": support, "fib382": fib382, "entry": entry, "stop": stop,
        "tp1": tp1, "tp2": tp2, "risk": risk,
        "close1_above_ema20": ema1_20 is not None and close1[-1] > ema1_20,
        "pdh": pdh, "pdl": pdl, "equilibrium": equilibrium,
        "pdh_above": pdh_above, "pdl_above": pdl_above, "equilibrium_above": equilibrium_above,
        "seven_day_high": seven_day_high, "breaking_7d_high": breaking_7d_high,
        "two_15m_positive": two_15m_positive,
        "vol5_trend_pass": vol5_trend_pass, "vol5_trend_ratio": vol5_trend_ratio,
        "chart_candles_4h": c4[-50:]
    }

    # Engine 1: CMC Top 800 Strong BUY.
    data["score"] = smart_buy_score(data)
    btc_smart_ok = (btc_state in ("BULLISH", "NEUTRAL") or
                    (btc_state == "BEARISH" and btc_rs >= BR_MIN_BTC_RS))
    data["smart_checks"] = {
        "Score >=75": data["score"] >= SMART_MIN_SCORE,
        "15m volume >=1.10x": vr15 >= MIN_VOLUME_RATIO,
        "Bullish structure or reversal": structure or reversal,
        "Positive CVD": flow["cvd"] >= MIN_CVD_RATIO,
        "Book ratio >=0.45": flow["book"] >= MIN_BOOK_RATIO,
        "BTC regime / altcoin relative strength": btc_smart_ok,
        "RSI acceptable": rsi15 is not None and MIN_RSI <= rsi15 <= MAX_RSI,
        "Stop risk <=4%": risk <= MAX_RISK_PERCENT,
        "15m EMA bullish": ema15_bull
    }
    data["smart_pass"] = market["cmc_listed"] and all(data["smart_checks"].values())

    # Engine 2: CMC Top 800 Bottom Reversal.
    data["br_score"] = sum([
        change7 <= BR_MIN_7D_CHANGE, change1h >= BR_MIN_1H_CHANGE,
        vr1 >= BR_MIN_1H_RVOL, vr4 >= BR_MIN_4H_RVOL, vr1d >= BR_MIN_1D_RVOL,
        ema15_bull, macd1_rising or data["close1_above_ema20"],
        lower_wick >= BR_MIN_LOWER_WICK or reversal,
        rsi1 is not None and rsi1 <= BR_MAX_RSI_1H,
        rsi4 is not None and rsi4 <= BR_MAX_RSI_4H,
        (btc_state in ("BULLISH", "NEUTRAL") or (btc_state == "BEARISH" and btc_rs >= BR_MIN_BTC_RS)),
        flow["cvd"] > 0
    ])
    data["br_checks"] = bottom_checks(data)
    data["br_pass"] = market["cmc_listed"] and all(data["br_checks"].values()) and data["br_score"] >= BR_MIN_SCORE

    # Engine 3: all eligible exchange USDT pairs, independent of CMC rank.
    data["alt_score"] = altcoin_score(data)
    data["alt_checks"] = {
        "Score >=70": data["alt_score"] >= ALT_MIN_SCORE,
        "24h quote volume >=$500K": data["quote_volume"] >= ALT_MIN_QUOTE_VOLUME_24H,
        "15m relative volume >=1.20x": vr15 >= ALT_MIN_RVOL_15M,
        "1h relative volume >=1.30x": vr1 >= ALT_MIN_RVOL_1H,
        "RSI 40-75": rsi15 is not None and ALT_MIN_RSI <= rsi15 <= ALT_MAX_RSI,
        "Positive CVD": flow["cvd"] > ALT_MIN_CVD,
        "BTC relative strength >=-1%": btc_rs >= ALT_MIN_BTC_RS,
        "Risk <=4%": risk <= ALT_MAX_RISK_PERCENT,
        "Trend / structure confirmation": ema15_bull or structure or reversal,
        "BTC data available": btc_state != "UNKNOWN"
    }
    data["alt_pass"] = all(data["alt_checks"].values())

    # Engine 4: Early Pre-Pump. Exactly 12 scored checks; 9/12+ is GREEN.
    data["prepump_checks"] = build_prepump_checks(data)
    data["prepump_score"] = sum(1 for passed in data["prepump_checks"].values() if passed)
    data["prepump_pass"] = (
        data["prepump_score"] >= PREPUMP_MIN_SCORE and
        data["quote_volume"] >= PREPUMP_MIN_QUOTE_VOLUME_24H and
        btc_state != "UNKNOWN"
    )
    return data


# -------------------------- TELEGRAM FORMATS --------------------------

def rank_text(asset):
    return f"#{asset['rank']}" if asset.get("rank") is not None else "Outside CMC Top 800 / Unranked"


def strict_message(data):
    asset, flow = data["asset"], data["flow"]
    return (
        f"🟢 ALPHA PRO SCANNER V{VERSION}\n🚨 STRONG BUY SIGNAL\n"
        f"━━━━━━━━━━━━━━━━━━\nExchange: {data['exchange']} SPOT\n"
        f"🪙 {asset['name']} ({data['pair']})\nCMC Rank: {rank_text(asset)}\n"
        f"💰 Price: {fmt_price(data['price'])}\n📊 Smart Score: {data['score']}/120\n"
        f"🏛 Fundamentals: {data['fundamentals']}/100\n"
        f"🧠 Order Book Ratio: {flow['book']:.2f}\n📈 Spot CVD Proxy: {flow['cvd']:+.2f}\n"
        f"🐋 Large Trades: Buy {flow['large_buys']} / Sell {flow['large_sells']}\n"
        f"💹 Buying Pressure: {flow['pressure']}\n"
        f"📊 Volume 5m/15m: {data['vr5']:.2f}x / {data['vr15']:.2f}x\n"
        f"📉 RSI 15m: {fmt_indicator(data['rsi15'])}\nBTC: {data['btc_state']} | Alt/BTC RS: {data['btc_rs']:+.2f}%\n"
        f"Market Structure: {'Bullish' if data['structure'] else 'Not confirmed'}\n"
        f"📍 Support: {fmt_price(data['support'])}\n🌀 Fib 0.382: {fmt_price(data['fib382'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n🎯 Entry: {fmt_price(data['entry'])}\n"
        f"🛑 Stop Loss: {fmt_price(data['stop'])}\nRisk: {data['risk']:.2f}%\n"
        f"🎯 TP1 (2R): {fmt_price(data['tp1'])}\n🎯 TP2 (3R): {fmt_price(data['tp2'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n✅ All Strong BUY checks passed.\n"
        f"⚠️ Public-market estimates only; institutional identity is not verified."
    )


def bottom_message(data):
    asset = data["asset"]
    dominance = f"{data['btc_dominance']:.2f}%" if data["btc_dominance"] is not None else "Unavailable"
    return (
        f"🔻 ALPHA PRO SCANNER V{VERSION}\n🚨 BOTTOM REVERSAL SIGNAL\n"
        f"━━━━━━━━━━━━━━━━━━\nExchange: {data['exchange']} SPOT\n"
        f"🪙 {asset['name']} ({data['pair']})\nCMC Rank: {rank_text(asset)}\n"
        f"💰 Price: {fmt_price(data['price'])}\n━━━━━━━━━━━━━━━━━━\nPRICE CHANGE\n"
        f"5M: {data['change5']:+.2f}%\n1H: {data['change1h']:+.2f}%\n"
        f"24H: {data['change24']:+.2f}%\n7D: {data['change7']:+.2f}%\n"
        f"━━━━━━━━━━━━━━━━━━\nRELATIVE VOLUME\n1H: {data['vr1']:.2f}x\n"
        f"4H: {data['vr4']:.2f}x\n1D: {data['vr1d']:.2f}x\n"
        f"━━━━━━━━━━━━━━━━━━\nINDICATORS\nEMA 15m: {'Bullish' if data['ema15_bull'] else 'Bearish'}\n"
        f"RSI 1H/4H/1D: {fmt_indicator(data['rsi1'])}/{fmt_indicator(data['rsi4'])}/{fmt_indicator(data['rsi1d'])}\n"
        f"MACD 1H: {'Above zero' if data['macd1_above'] else 'Below zero'} | {'Rising' if data['macd1_rising'] else 'Falling'}\n"
        f"Lower Wick: {data['lower_wick']*100:.1f}%\nBTC RS: {data['btc_rs']:+.2f}% | BTC: {data['btc_state']}\n"
        f"BTC Dominance: {dominance}\nConfirmation Score: {data['br_score']}/12\n━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Entry: {fmt_price(data['entry'])}\n🛑 Stop Loss: {fmt_price(data['stop'])}\n"
        f"Risk: {data['risk']:.2f}%\n🎯 TP1 (2R): {fmt_price(data['tp1'])}\n"
        f"🎯 TP2 (3R): {fmt_price(data['tp2'])}\n━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ সম্ভাব্য Bottom Reversal; নিশ্চিত Bottom নয়। Chart confirmation নিন।"
    )


def altcoin_message(data):
    asset, flow = data["asset"], data["flow"]
    return (
        f"🔵 ALPHA PRO SCANNER V{VERSION}\n🚨 ALTCOIN SMART BUY SIGNAL\n"
        f"━━━━━━━━━━━━━━━━━━\nExchange: {data['exchange']} SPOT\n"
        f"🪙 {asset['name']} ({data['pair']})\nCMC Rank: {rank_text(asset)}\n"
        f"💰 Price: {fmt_price(data['price'])}\n⭐ Altcoin Score: {data['alt_score']}/100\n"
        f"💵 24H Quote Volume: ${data['quote_volume']:,.0f}\n"
        f"📊 Relative Volume 15m/1h: {data['vr15']:.2f}x / {data['vr1']:.2f}x\n"
        f"📉 RSI 15m: {fmt_indicator(data['rsi15'])}\n"
        f"📈 CVD Proxy: {flow['cvd']:+.2f} | Order Book: {flow['book']:.2f}\n"
        f"🐋 Large Trades: Buy {flow['large_buys']} / Sell {flow['large_sells']}\n"
        f"BTC: {data['btc_state']} | Alt/BTC RS: {data['btc_rs']:+.2f}%\n"
        f"━━━━━━━━━━━━━━━━━━\n🎯 Entry: {fmt_price(data['entry'])}\n"
        f"🛑 Stop Loss: {fmt_price(data['stop'])}\nRisk: {data['risk']:.2f}%\n"
        f"🎯 TP1 (2R): {fmt_price(data['tp1'])}\n🎯 TP2 (3R): {fmt_price(data['tp2'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n✅ All Altcoin BUY checks passed.\n"
        f"⚠️ CVD/order-book are public-market proxies, not verified whale identities."
    )


def prepump_message(data):
    checks = data["prepump_checks"]
    smc_count = sum([data["pdh_above"], data["pdl_above"], data["equilibrium_above"]])
    breakout_text = "Breaking 7D High" if data["breaking_7d_high"] else "7D High not broken"
    rsi_warning = "⚠️ RSI elevated; avoid chasing an extended candle.\n" if (data["rsi5"] or 0) >= 75 or (data["rsi1"] or 0) >= 75 else ""
    lines = [
        f"🎯 Confirmation: 🟢 GREEN — STRONG BULLISH ({data['prepump_score']}/12)",
        "🚀 EARLY PRE-PUMP",
        f"{data['pair']} {data['change24']:+.2f}% (24H)",
        "━━━━━━━━━━━━━━━━━━",
        f"📈 Early Momentum · Potential Pre-Pump · {breakout_text}",
        f"5m {data['change5']:+.2f}% | 1h {data['change1h']:+.2f}% | Vol {data['vr5']:.2f}x",
        f"📐 MACD {'Bullish Cross' if data['macd_bull_cross'] else 'No recent cross'} | OBV {'Rising' if data['obv_rising'] else 'Not rising'}",
        f"📊 RSI {fmt_indicator(data['rsi5'])} | RSI 1H {fmt_indicator(data['rsi1'])}",
        f"📈 EMA 15m {'Bullish' if data['ema15_bull'] else 'Not bullish'} | EMA 1h {'Bullish' if data['ema1_bull'] else 'Not bullish'}",
        f"📈 EMA 20 (4H): {'ABOVE' if data['ema4_20_above'] else 'BELOW'}",
        "🧪 TWO MOMENTUM CHECKS",
        f"• Previous 2 completed 15M positive close: {pass_text(data['two_15m_positive'])}",
        f"• 5M quote-volume trend (3 completed candles): {pass_text(data['vol5_trend_pass'])} ({data['vol5_trend_ratio']:.2f}x)",
        "🧭 SMC CONFIRMATION",
        f"• PDH (4H): {'ABOVE' if data['pdh_above'] else 'BELOW'}",
        f"• PDL (4H): {'ABOVE' if data['pdl_above'] else 'BELOW'}",
        f"• EQUILIBRIUM (4H): {'ABOVE' if data['equilibrium_above'] else 'BELOW'} ({smc_count}/3)",
        f"🧭 7D High: {breakout_text}",
        f"📉 Long Lower Wick: {data['lower_wick']*100:.1f}%",
        "━━━━━━━━━━━━━━━━━━",
        "🧾 12-CHECK BREAKDOWN"
    ]
    for name, passed in checks.items():
        lines.append(f"{'✅' if passed else '▫️'} {name}: {pass_text(passed)}")
    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        f"💰 Price: {fmt_price(data['price'])} | 24H Volume: ${data['quote_volume']:,.0f}",
        f"🏦 Exchange: {data['exchange']} Spot | BTC: {data['btc_state']}",
        rsi_warning.rstrip(),
        "🤖 Early screening conditions detected. Wait for price action and resistance confirmation.",
        "⚠️ Informational only. Manage entry and stop-loss risk.",
        f"⏱ {local_time_text()}"
    ])
    return "\n".join(line for line in lines if line)


def prepump_photo_caption(data):
    breakout_text = "Breaking 7D High" if data["breaking_7d_high"] else "7D High not broken"
    return (
        f"🟢 GREEN — STRONG BULLISH ({data['prepump_score']}/12)\n"
        f"🚀 EARLY PRE-PUMP | {data['pair']}\n"
        f"{data['change24']:+.2f}% (24H) | 5M {data['change5']:+.2f}% | 1H {data['change1h']:+.2f}%\n"
        f"Volume {data['vr5']:.2f}x | MACD {'Bullish Cross' if data['macd_bull_cross'] else 'No cross'} | OBV {'Rising' if data['obv_rising'] else 'Flat'}\n"
        f"{breakout_text} | {data['exchange']} Spot | 4H Chart"
    )[:1024]


# -------------------------- CHART IMAGE --------------------------

def create_4h_chart(data):
    candles = data.get("chart_candles_4h", [])
    if len(candles) < 25:
        raise ValueError("Not enough 4H candles to render chart")

    closes = [item["close"] for item in candles]
    ema_values = ema_series(closes, 20)
    x_values = list(range(len(candles)))

    fig, (ax_price, ax_volume) = plt.subplots(
        2, 1, figsize=(13, 8), sharex=True,
        gridspec_kw={"height_ratios": [4, 1]},
        facecolor="#07111f"
    )
    for axis in (ax_price, ax_volume):
        axis.set_facecolor("#07111f")
        axis.tick_params(colors="#cbd5e1", labelsize=8)
        for spine in axis.spines.values():
            spine.set_color("#233247")
        axis.grid(True, color="#263548", alpha=0.55, linewidth=0.6)

    for index, candle in enumerate(candles):
        rising = candle["close"] >= candle["open"]
        color = "#16c784" if rising else "#ea3943"
        ax_price.vlines(index, candle["low"], candle["high"], color=color, linewidth=1.2, zorder=2)
        body_low = min(candle["open"], candle["close"])
        body_height = abs(candle["close"] - candle["open"])
        min_height = max(abs(candle["close"]) * 0.00002, 1e-10)
        rect = Rectangle(
            (index - 0.31, body_low), 0.62, max(body_height, min_height),
            facecolor=color, edgecolor=color, linewidth=0.7, zorder=3
        )
        ax_price.add_patch(rect)
        ax_volume.bar(index, candle["quote_volume"], color=color, width=0.68, alpha=0.95)

    ema_x = [x for x, value in zip(x_values, ema_values) if value is not None]
    ema_y = [value for value in ema_values if value is not None]
    if ema_x:
        ax_price.plot(ema_x, ema_y, color="#f5d442", linewidth=2.0, label="EMA 20", zorder=4)
        ax_price.legend(loc="upper left", facecolor="#101d2d", edgecolor="#34445a", labelcolor="white", fontsize=8)

    ax_price.set_title(
        f"{data['pair']}  |  {data['exchange']}  |  4H\nCANDLESTICK + EMA 20 + VOLUME",
        color="white", fontsize=11, fontweight="bold", loc="left", pad=12
    )
    ax_price.set_ylabel("Price", color="#cbd5e1", fontsize=8)
    ax_volume.set_ylabel("Volume", color="#cbd5e1", fontsize=8)
    ax_volume.set_xlabel("Last 50 completed 4H candles", color="#cbd5e1", fontsize=8)
    ax_volume.set_xlim(-0.8, len(candles) - 0.2)
    ax_price.margins(y=0.12)
    ax_volume.margins(y=0.15)
    fig.tight_layout(pad=2.0)

    output = io.BytesIO()
    fig.savefig(output, format="png", dpi=150, facecolor=fig.get_facecolor(), bbox_inches="tight")
    plt.close(fig)
    output.seek(0)
    return output


def send_prepump_alert(data):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        log("Telegram secrets missing; cannot send Early Pre-Pump alert.")
        return False

    photo_sent = False
    try:
        chart = create_4h_chart(data)
        response = SESSION.post(
            f"https://api.telegram.org/bot{token}/sendPhoto",
            data={"chat_id": chat_id, "caption": prepump_photo_caption(data)},
            files={"photo": (f"{data['pair']}_4h.png", chart.getvalue(), "image/png")},
            timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        result = response.json()
        photo_sent = bool(result.get("ok"))
        if not photo_sent:
            log(f"TELEGRAM PHOTO ERROR: {result}")
    except Exception as exc:
        log(f"CHART / PHOTO SEND FAILED | {data['pair']} | {exc}")

    # Full details are sent as a separate message to avoid Telegram photo-caption length limits.
    text_sent = send_telegram(prepump_message(data))
    return photo_sent or text_sent


# -------------------------- ALERT STATE --------------------------

def can_alert(state, key, cooldown_hours=COOLDOWN_HOURS):
    last = safe_float(state.get("alerts", {}).get(key), 0)
    return time.time() - last >= cooldown_hours * 3600


def mark_alert(state, key):
    state.setdefault("alerts", {})[key] = int(time.time())


# -------------------------- MAIN --------------------------

def main():
    log(f"ALPHA PRO SCANNER V{VERSION} starting | FOUR ENGINES")
    cmc_assets = get_cmc_assets()
    cmc_map = build_cmc_map(cmc_assets)

    btc_state, btc_change = get_btc_market()
    btc_dominance = get_btc_dominance()
    log(f"CMC assets={len(cmc_assets)} | BTC={btc_state} ({btc_change:+.2f}%) | BTC dominance={btc_dominance}")

    state = load_json(STATE_FILE, {})
    state.setdefault("alerts", {})
    state.setdefault("offsets", {})
    stats = {"scanned": 0, "errors": 0, "strong": 0, "bottom": 0, "altcoin": 0,
             "prepump": 0, "cooldown": 0}
    errors_by_exchange = {"BINANCE": 0, "GATE": 0}
    smart_failures, bottom_failures, alt_failures, prepump_failures = {}, {}, {}, {}

    for exchange in ("BINANCE", "GATE"):
        log(f"Loading {exchange} complete USDT Spot universe...")
        valid_pairs = get_exchange_universe(exchange)
        tickers = get_tickers(exchange)
        markets = build_all_markets(exchange, valid_pairs, tickers, cmc_map)
        if not markets:
            log(f"No eligible {exchange} markets.")
            continue

        offset = int(state["offsets"].get(exchange, 0)) % len(markets)
        batch_size = min(BATCH_SIZE_PER_EXCHANGE, len(markets))
        batch = [markets[(offset + index) % len(markets)] for index in range(batch_size)]
        state["offsets"][exchange] = (offset + len(batch)) % len(markets)
        cmc_count = sum(1 for item in markets if item["cmc_listed"])
        alt_liquid_count = sum(1 for item in markets if item["ticker"]["quote_volume"] >= ALT_MIN_QUOTE_VOLUME_24H)
        log(f"{exchange}: eligible_all={len(markets)} | CMC_matched={cmc_count} | 24h_volume_ge_500k={alt_liquid_count} | batch={len(batch)} | offset={offset}")

        for market in batch:
            stats["scanned"] += 1
            try:
                data = analyze_market(exchange, market, btc_state, btc_change, btc_dominance)
                if data is None:
                    stats["errors"] += 1
                    errors_by_exchange[exchange] += 1
                    continue

                if data["cmc_listed"]:
                    for name, passed in data["smart_checks"].items():
                        if not passed:
                            smart_failures[name] = smart_failures.get(name, 0) + 1
                    for name, passed in data["br_checks"].items():
                        if not passed:
                            bottom_failures[name] = bottom_failures.get(name, 0) + 1

                for name, passed in data["alt_checks"].items():
                    if not passed:
                        alt_failures[name] = alt_failures.get(name, 0) + 1
                for name, passed in data["prepump_checks"].items():
                    if not passed:
                        prepump_failures[name] = prepump_failures.get(name, 0) + 1

                if data["smart_pass"]:
                    key = f"STRONG:{exchange}:{data['pair']}"
                    if can_alert(state, key):
                        if send_telegram(strict_message(data)):
                            mark_alert(state, key)
                            stats["strong"] += 1
                            log(f"STRONG BUY SENT: {exchange} {data['pair']}")
                    else:
                        stats["cooldown"] += 1

                if data["br_pass"]:
                    key = f"BOTTOM:{exchange}:{data['pair']}"
                    if can_alert(state, key):
                        if send_telegram(bottom_message(data)):
                            mark_alert(state, key)
                            stats["bottom"] += 1
                            log(f"BOTTOM REVERSAL SENT: {exchange} {data['pair']}")
                    else:
                        stats["cooldown"] += 1

                if data["alt_pass"]:
                    key = f"ALT:{exchange}:{data['pair']}"
                    if can_alert(state, key, ALT_COOLDOWN_HOURS):
                        if send_telegram(altcoin_message(data)):
                            mark_alert(state, key)
                            stats["altcoin"] += 1
                            log(f"ALTCOIN BUY SENT: {exchange} {data['pair']} score={data['alt_score']}")
                    else:
                        stats["cooldown"] += 1

                if data["prepump_pass"]:
                    key = f"PREPUMP:{exchange}:{data['pair']}"
                    if can_alert(state, key, PREPUMP_COOLDOWN_HOURS):
                        if send_prepump_alert(data):
                            mark_alert(state, key)
                            stats["prepump"] += 1
                            log(f"EARLY PRE-PUMP GREEN SENT: {exchange} {data['pair']} score={data['prepump_score']}/12")
                    else:
                        stats["cooldown"] += 1

            except Exception as exc:
                stats["errors"] += 1
                errors_by_exchange[exchange] += 1
                log(f"SCAN ERROR | {exchange} {market.get('pair')} | {type(exc).__name__}: {exc}")

    save_json(STATE_FILE, state)
    log(
        f"RUN SUMMARY | scanned={stats['scanned']} errors={stats['errors']} "
        f"strong_buy={stats['strong']} bottom_reversal={stats['bottom']} "
        f"altcoin_buy={stats['altcoin']} early_prepump={stats['prepump']} "
        f"cooldown_blocked={stats['cooldown']}"
    )
    log(f"EXCHANGE ERRORS | BINANCE={errors_by_exchange['BINANCE']} GATE={errors_by_exchange['GATE']}")
    if smart_failures:
        top = sorted(smart_failures.items(), key=lambda item: item[1], reverse=True)[:12]
        log("STRONG BUY FILTER FAILURES | " + " | ".join(f"{name}={count}" for name, count in top))
    if bottom_failures:
        top = sorted(bottom_failures.items(), key=lambda item: item[1], reverse=True)[:13]
        log("BOTTOM FILTER FAILURES | " + " | ".join(f"{name}={count}" for name, count in top))
    if alt_failures:
        top = sorted(alt_failures.items(), key=lambda item: item[1], reverse=True)[:12]
        log("ALTCOIN FILTER FAILURES | " + " | ".join(f"{name}={count}" for name, count in top))
    if prepump_failures:
        top = sorted(prepump_failures.items(), key=lambda item: item[1], reverse=True)[:12]
        log("PRE-PUMP FILTER FAILURES | " + " | ".join(f"{name}={count}" for name, count in top))


if __name__ == "__main__":
    main()

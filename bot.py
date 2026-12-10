import os
import json
import time
import math
import requests
from datetime import datetime, timezone

# ============================================================
# ALPHA PRO SCANNER V6.3 - PRACTICAL SIGNAL EDITION
# BINANCE SPOT + GATE SPOT | CMC TOP 800
# NO EARLY WATCH | BTC-BEARISH ALTCOIN RELATIVE-STRENGTH FILTER | SMART BUY + BOTTOM REVERSAL
# ============================================================

VERSION = "6.4"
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

# Practical but still confirmation-based settings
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
BR_MIN_BTC_RS = 1.00  # Altcoin must outperform BTC by at least 1% when BTC is bearish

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


# -------------------------- CMC --------------------------

def get_cmc_assets():
    api_key = os.getenv("CMC_API_KEY", "").strip()
    if not api_key:
        log("CMC_API_KEY missing.")
        return []

    cache = load_json(CACHE_FILE, {})
    now = int(time.time())
    if cache.get("timestamp", 0) + 3600 > now and cache.get("assets"):
        log("Using cached CMC assets.")
        return cache["assets"]

    data = http_get(
        f"{CMC_BASE}/v1/cryptocurrency/listings/latest",
        params={"start": 1, "limit": CMC_LIMIT, "convert": "USD",
                "sort": "market_cap", "sort_dir": "desc"},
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
    if cap > 5_000_000_000:
        score += 25
    elif cap > 1_000_000_000:
        score += 20
    elif cap > 100_000_000:
        score += 14
    elif cap > 20_000_000:
        score += 8
    turnover = volume / cap if cap > 0 else 0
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
    relative_strength = avg_gain / avg_loss
    return 100 - (100 / (1 + relative_strength))


def macd_state(values):
    if len(values) < 40:
        return False, False

    def ema_series(sequence, period):
        result = [None] * (period - 1)
        current = sum(sequence[:period]) / period
        result.append(current)
        multiplier = 2 / (period + 1)
        for item in sequence[period:]:
            current = item * multiplier + current * (1 - multiplier)
            result.append(current)
        return result

    fast = ema_series(values, 12)
    slow = ema_series(values, 26)
    line = [None if a is None or b is None else a - b for a, b in zip(fast, slow)]
    valid = [item for item in line if item is not None]
    if len(valid) < 2:
        return False, False
    return valid[-1] > 0, valid[-1] > valid[-2]


def volume_ratio(candles, period=20):
    if len(candles) < period + 1:
        return 0.0
    previous = candles[-period-1:-1]
    average = sum(safe_float(item.get("quote_volume")) for item in previous) / period
    current = safe_float(candles[-1].get("quote_volume"))
    return current / average if average > 0 else 0.0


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
                # Binance returns milliseconds; scanner uses seconds.
                "time": int(row[0]) // 1000,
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
                # Gate candle timestamps are already seconds.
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
    return sorted(result, key=lambda item: item["time"])


def interval_seconds(interval):
    return {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}.get(interval, 0)


def get_klines(exchange, symbol, interval, limit=100):
    if exchange == "BINANCE":
        rows = http_get(
            f"{BINANCE_BASE}/api/v3/klines",
            {"symbol": symbol, "interval": interval, "limit": limit}
        )
        candles = normalize_binance_klines(rows)
    else:
        rows = http_get(
            f"{GATE_BASE}/spot/candlesticks",
            {"currency_pair": symbol, "interval": interval, "limit": limit}
        )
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


def build_ranked_markets(assets, exchange, valid_pairs, tickers):
    symbol_counts = {}
    for asset in assets:
        symbol = asset["symbol"]
        symbol_counts[symbol] = symbol_counts.get(symbol, 0) + 1

    markets = []
    for asset in assets:
        symbol = asset["symbol"]
        if not symbol or symbol_counts.get(symbol) != 1:
            continue
        pair = f"{symbol}USDT" if exchange == "BINANCE" else f"{symbol}_USDT"
        if pair not in valid_pairs or pair not in tickers:
            continue
        ticker = tickers[pair]
        if ticker["last"] <= 0 or ticker["quote_volume"] < 100_000:
            continue
        markets.append({"asset": asset, "pair": pair, "ticker": ticker})
    return markets


# -------------------------- BTC REGIME --------------------------

def get_btc_market():
    # Fetch Binance BTC candles first; return UNKNOWN if either timeframe fails.
    candles_1h = get_klines("BINANCE", "BTCUSDT", "1h", 100)
    candles_4h = get_klines("BINANCE", "BTCUSDT", "4h", 100)

    if len(candles_1h) < 60 or len(candles_4h) < 60:
        log(
            f"BTC DATA WARNING | 1h candles={len(candles_1h)} "
            f"| 4h candles={len(candles_4h)} | required=60"
        )
        return "UNKNOWN", 0.0

    closes_1h = [item["close"] for item in candles_1h]
    closes_4h = [item["close"] for item in candles_4h]
    ema_1h = ema(closes_1h, 50)
    ema_4h = ema(closes_4h, 50)

    if ema_1h is None or ema_4h is None:
        log("BTC DATA WARNING | EMA calculation unavailable.")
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
            side = "sell" if trade.get("m") else "buy"
            trades_data.append((side, notional))
    else:
        orderbook = http_get(f"{GATE_BASE}/spot/order_book", {"currency_pair": pair, "limit": 100})
        if orderbook:
            bids = [(safe_float(row[0]), safe_float(row[1])) for row in orderbook.get("bids", [])]
            asks = [(safe_float(row[0]), safe_float(row[1])) for row in orderbook.get("asks", [])]
        trades = http_get(f"{GATE_BASE}/spot/trades", {"currency_pair": pair, "limit": 1000})
        for trade in trades or []:
            notional = safe_float(trade.get("amount")) * safe_float(trade.get("price"))
            side = str(trade.get("side", "")).lower()
            trades_data.append((side, notional))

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

    return {
        "cvd": cvd, "book": book,
        "large_buys": large_buys, "large_sells": large_sells,
        "pressure": pressure
    }


# -------------------------- SCORING --------------------------

def smart_buy_score(data):
    score = 0
    if data["mtf"]:
        score += 20
    if data["vr15"] >= MIN_VOLUME_RATIO:
        score += 15
    if data["reversal"]:
        score += 12
    if data["structure"]:
        score += 12
    if data["near_zone"]:
        score += 8
    if data["rsi15"] is not None and MIN_RSI <= data["rsi15"] <= MAX_RSI:
        score += 10
    score += round(data["fundamentals"] * 0.10)
    if data["flow"]["cvd"] >= MIN_CVD_RATIO:
        score += 10
    if data["flow"]["book"] >= MIN_BOOK_RATIO:
        score += 5
    if data["flow"]["large_buys"] > data["flow"]["large_sells"] and data["flow"]["large_buys"] >= 1:
        score += 8
    if data["ema15_bull"]:
        score += 5
    return min(120, score)


def bottom_checks(data):
    # These are the actual gates used by br_pass, so analytics match decisions.
    momentum_ok = data["macd1_rising"] or data["close1_above_ema20"]
    candle_ok = data["lower_wick"] >= BR_MIN_LOWER_WICK or data["reversal"]
    btc_ok = (data["btc_state"] in ("BULLISH", "NEUTRAL") or
               (data["btc_state"] == "BEARISH" and data["btc_rs"] >= BR_MIN_BTC_RS))

    checks = {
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
    return checks


# -------------------------- MARKET ANALYSIS --------------------------

def analyze_market(exchange, market, btc_state, btc_change, btc_dominance):
    asset, pair, ticker = market["asset"], market["pair"], market["ticker"]
    candles = {
        "5m": get_klines(exchange, pair, "5m", 80),
        "15m": get_klines(exchange, pair, "15m", 80),
        "1h": get_klines(exchange, pair, "1h", 80),
        "4h": get_klines(exchange, pair, "4h", 80),
        "1d": get_klines(exchange, pair, "1d", 40)
    }

    insufficient = {tf: len(items) for tf, items in candles.items() if len(items) < 35}
    if insufficient:
        log(f"INSUFFICIENT CANDLES | {exchange} {pair} | {insufficient}")
        return None

    c5, c15, c1, c4, c1d = candles["5m"], candles["15m"], candles["1h"], candles["4h"], candles["1d"]
    close5 = [item["close"] for item in c5]
    close15 = [item["close"] for item in c15]
    close1 = [item["close"] for item in c1]
    close4 = [item["close"] for item in c4]
    close1d = [item["close"] for item in c1d]

    rsi5, rsi15, rsi1, rsi4, rsi1d = rsi(close5), rsi(close15), rsi(close1), rsi(close4), rsi(close1d)
    ema15_20, ema1_20 = ema(close15, 20), ema(close1, 20)
    ema1_50, ema4_50 = ema(close1, 50), ema(close4, 50)

    ema15_bull = ema15_20 is not None and close15[-1] > ema15_20
    mtf = (ema1_50 is not None and ema4_50 is not None and ema15_20 is not None
           and close1[-1] > ema1_50 and close4[-1] > ema4_50 and close15[-1] > ema15_20)

    vr5, vr15, vr1, vr4, vr1d = (volume_ratio(c5), volume_ratio(c15), volume_ratio(c1),
                                  volume_ratio(c4), volume_ratio(c1d))

    reversal = ((c5[-1]["close"] > c5[-1]["open"] and candle_lower_wick(c5[-1]) >= 0.25)
                or (c15[-1]["close"] > c15[-1]["open"] and candle_lower_wick(c15[-1]) >= 0.25))
    structure = market_structure(c15)
    support, fib382, near_zone = find_support_and_fib(c15, ticker["last"])
    flow = orderbook_and_flow(exchange, pair)
    fundamentals = fundamental_score(asset)

    change7 = (close1d[-1] / close1d[-8] - 1) * 100 if close1d[-8] else safe_float(asset.get("percent_7d"))
    change1h = (close1[-1] / close1[-2] - 1) * 100 if close1[-2] else 0.0
    change5 = (close5[-1] / close5[-2] - 1) * 100 if close5[-2] else 0.0
    macd1_above, macd1_rising = macd_state(close1)
    macdD_above, macdD_rising = macd_state(close1d)
    btc_rs = ticker["change24"] - btc_change
    lower_wick = max(candle_lower_wick(c5[-1]), candle_lower_wick(c15[-1]))

    ranges = [item["high"] - item["low"] for item in c15[-14:]]
    atr = sum(ranges) / len(ranges) if ranges else ticker["last"] * 0.02
    entry = ticker["last"]
    stop = min(support, entry - 1.5 * atr)
    if stop <= 0 or stop >= entry:
        stop = entry - 1.5 * atr
    risk = ((entry - stop) / entry) * 100 if entry > 0 else 99.0
    tp1, tp2 = entry + (entry - stop) * 2, entry + (entry - stop) * 3

    data = {
        "exchange": exchange, "pair": pair, "asset": asset, "price": ticker["last"],
        "change5": change5, "change1h": change1h, "change24": ticker["change24"], "change7": change7,
        "vr5": vr5, "vr15": vr15, "vr1": vr1, "vr4": vr4, "vr1d": vr1d,
        "rsi5": rsi5, "rsi15": rsi15, "rsi1": rsi1, "rsi4": rsi4, "rsi1d": rsi1d,
        "ema15_bull": ema15_bull, "mtf": mtf, "structure": structure, "reversal": reversal,
        "near_zone": near_zone, "macd1_above": macd1_above, "macd1_rising": macd1_rising,
        "macdD_above": macdD_above, "macdD_rising": macdD_rising,
        "lower_wick": lower_wick, "btc_rs": btc_rs, "btc_state": btc_state,
        "btc_dominance": btc_dominance, "fundamentals": fundamentals, "flow": flow,
        "support": support, "fib382": fib382, "entry": entry, "stop": stop,
        "tp1": tp1, "tp2": tp2, "risk": risk,
        "close1_above_ema20": ema1_20 is not None and close1[-1] > ema1_20
    }

    data["score"] = smart_buy_score(data)
    data["smart_checks"] = {
        "Score >=75": data["score"] >= SMART_MIN_SCORE,
        "15m volume >=1.10x": vr15 >= MIN_VOLUME_RATIO,
        "Bullish structure or reversal": structure or reversal,
        "Positive CVD": flow["cvd"] >= MIN_CVD_RATIO,
        "Book ratio >=0.45": flow["book"] >= MIN_BOOK_RATIO,
        "BTC regime / altcoin relative strength": (
            btc_state in ("BULLISH", "NEUTRAL") or
            (btc_state == "BEARISH" and btc_rs >= BR_MIN_BTC_RS)
        ),
        "RSI acceptable": rsi15 is not None and MIN_RSI <= rsi15 <= MAX_RSI,
        "Stop risk <=4%": risk <= MAX_RISK_PERCENT,
        "15m EMA bullish": ema15_bull
    }
    data["smart_pass"] = all(data["smart_checks"].values())

    data["br_score"] = sum([
        change7 <= BR_MIN_7D_CHANGE,
        change1h >= BR_MIN_1H_CHANGE,
        vr1 >= BR_MIN_1H_RVOL,
        vr4 >= BR_MIN_4H_RVOL,
        vr1d >= BR_MIN_1D_RVOL,
        ema15_bull,
        macd1_rising or data["close1_above_ema20"],
        lower_wick >= BR_MIN_LOWER_WICK or reversal,
        rsi1 is not None and rsi1 <= BR_MAX_RSI_1H,
        rsi4 is not None and rsi4 <= BR_MAX_RSI_4H,
        (btc_state in ("BULLISH", "NEUTRAL") or
         (btc_state == "BEARISH" and btc_rs >= BR_MIN_BTC_RS)),
        flow["cvd"] > 0
    ])
    data["br_checks"] = bottom_checks(data)
    data["br_pass"] = all(data["br_checks"].values()) and data["br_score"] >= BR_MIN_SCORE
    return data


# -------------------------- TELEGRAM FORMATS --------------------------

def strict_message(data):
    asset, flow = data["asset"], data["flow"]
    return (
        f"🟢 ALPHA PRO SCANNER V{VERSION}\n🚨 SMART BUY SIGNAL\n"
        f"━━━━━━━━━━━━━━━━━━\nExchange: {data['exchange']} SPOT\n"
        f"🪙 {asset['name']} ({data['pair']})\nCMC Rank: #{asset['rank']}\n"
        f"💰 Price: {fmt_price(data['price'])}\n📊 Smart Score: {data['score']}/120\n"
        f"🏛 Fundamentals: {data['fundamentals']}/100\n"
        f"🧠 Order Book Ratio: {flow['book']:.2f}\n📈 Spot CVD Proxy: {flow['cvd']:+.2f}\n"
        f"🐋 Large Trades: Buy {flow['large_buys']} / Sell {flow['large_sells']}\n"
        f"💹 Buying Pressure: {flow['pressure']}\n"
        f"📊 Volume 5m/15m: {data['vr5']:.2f}x / {data['vr15']:.2f}x\n"
        f"📉 RSI 15m: {fmt_indicator(data['rsi15'])}\nBTC Market: {data['btc_state']} | Alt/BTC RS: {data['btc_rs']:+.2f}%\n"
        f"Market Structure: {'Bullish' if data['structure'] else 'Not confirmed'}\n"
        f"📍 Support: {fmt_price(data['support'])}\n🌀 Fib 0.382: {fmt_price(data['fib382'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n🎯 Entry: {fmt_price(data['entry'])}\n"
        f"🛑 Stop Loss: {fmt_price(data['stop'])}\nRisk: {data['risk']:.2f}%\n"
        f"🎯 TP1 (2R): {fmt_price(data['tp1'])}\n🎯 TP2 (3R): {fmt_price(data['tp2'])}\n"
        f"━━━━━━━━━━━━━━━━━━\n✅ All Smart BUY checks passed.\n"
        f"⚠️ Public-market estimates only; institutional identity is not verified."
    )


def bottom_message(data):
    asset = data["asset"]
    dominance = f"{data['btc_dominance']:.2f}%" if data["btc_dominance"] is not None else "Unavailable"
    return (
        f"🔻 ALPHA PRO SCANNER V{VERSION}\n🚨 BOTTOM REVERSAL SIGNAL\n"
        f"━━━━━━━━━━━━━━━━━━\nExchange: {data['exchange']} SPOT\n"
        f"🪙 {asset['name']} ({data['pair']})\nCMC Rank: #{asset['rank']}\n"
        f"💰 Price: {fmt_price(data['price'])}\n━━━━━━━━━━━━━━━━━━\nPRICE CHANGE\n"
        f"5M: {data['change5']:+.2f}%\n1H: {data['change1h']:+.2f}%\n"
        f"24H: {data['change24']:+.2f}%\n7D: {data['change7']:+.2f}%\n"
        f"━━━━━━━━━━━━━━━━━━\nRELATIVE VOLUME\n1H: {data['vr1']:.2f}x\n"
        f"4H: {data['vr4']:.2f}x\n1D: {data['vr1d']:.2f}x\n"
        f"━━━━━━━━━━━━━━━━━━\nINDICATORS\nEMA 15m: {'Bullish' if data['ema15_bull'] else 'Bearish'}\n"
        f"RSI 1H/4H/1D: {fmt_indicator(data['rsi1'])}/{fmt_indicator(data['rsi4'])}/{fmt_indicator(data['rsi1d'])}\n"
        f"MACD 1H: {'Above zero' if data['macd1_above'] else 'Below zero'} | "
        f"{'Rising' if data['macd1_rising'] else 'Falling'}\n"
        f"Lower Wick: {data['lower_wick']*100:.1f}%\nBTC Relative Strength: {data['btc_rs']:+.2f}%\n"
        f"BTC Market: {data['btc_state']}\nBTC Relative Strength: {data['btc_rs']:+.2f}%\nBTC Dominance: {dominance}\n"
        f"Confirmation Score: {data['br_score']}/12\n━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Entry: {fmt_price(data['entry'])}\n🛑 Stop Loss: {fmt_price(data['stop'])}\n"
        f"Risk: {data['risk']:.2f}%\n🎯 TP1 (2R): {fmt_price(data['tp1'])}\n"
        f"🎯 TP2 (3R): {fmt_price(data['tp2'])}\n━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ সম্ভাব্য Bottom Reversal; নিশ্চিত Bottom নয়। Chart confirmation নিন।"
    )


# -------------------------- ALERT STATE --------------------------

def can_alert(state, key):
    last = safe_float(state.get("alerts", {}).get(key), 0)
    return time.time() - last >= COOLDOWN_HOURS * 3600


def mark_alert(state, key):
    state.setdefault("alerts", {})[key] = int(time.time())


# -------------------------- MAIN --------------------------

def main():
    log(f"ALPHA PRO SCANNER V{VERSION} starting...")
    assets = get_cmc_assets()
    if not assets:
        log("No CMC assets. Stopping.")
        return

    btc_state, btc_change = get_btc_market()
    btc_dominance = get_btc_dominance()
    log(f"CMC assets={len(assets)} | BTC={btc_state} ({btc_change:+.2f}%) | BTC dominance={btc_dominance}")

    state = load_json(STATE_FILE, {})
    state.setdefault("alerts", {})
    state.setdefault("offsets", {})
    stats = {"scanned": 0, "errors": 0, "smart": 0, "bottom": 0, "cooldown": 0}
    errors_by_exchange = {"BINANCE": 0, "GATE": 0}
    smart_failures, bottom_failures = {}, {}

    for exchange in ("BINANCE", "GATE"):
        log(f"Loading {exchange} markets...")
        valid_pairs = get_exchange_universe(exchange)
        tickers = get_tickers(exchange)
        markets = build_ranked_markets(assets, exchange, valid_pairs, tickers)

        if not markets:
            log(f"No eligible {exchange} markets.")
            continue

        offset = int(state["offsets"].get(exchange, 0)) % len(markets)
        batch = [markets[(offset + index) % len(markets)]
                 for index in range(min(BATCH_SIZE_PER_EXCHANGE, len(markets)))]
        state["offsets"][exchange] = (offset + len(batch)) % len(markets)
        log(f"{exchange}: eligible={len(markets)}, batch={len(batch)}, offset={offset}")

        for market in batch:
            stats["scanned"] += 1
            try:
                data = analyze_market(exchange, market, btc_state, btc_change, btc_dominance)
                if data is None:
                    stats["errors"] += 1
                    errors_by_exchange[exchange] += 1
                    continue

                for name, passed in data["smart_checks"].items():
                    if not passed:
                        smart_failures[name] = smart_failures.get(name, 0) + 1

                for name, passed in data["br_checks"].items():
                    if not passed:
                        bottom_failures[name] = bottom_failures.get(name, 0) + 1

                smart_key = f"SMART:{exchange}:{data['pair']}"
                if data["smart_pass"]:
                    if can_alert(state, smart_key):
                        if send_telegram(strict_message(data)):
                            mark_alert(state, smart_key)
                            stats["smart"] += 1
                            log(f"SMART BUY SENT: {exchange} {data['pair']}")
                    else:
                        stats["cooldown"] += 1

                bottom_key = f"BOTTOM:{exchange}:{data['pair']}"
                if data["br_pass"]:
                    if can_alert(state, bottom_key):
                        if send_telegram(bottom_message(data)):
                            mark_alert(state, bottom_key)
                            stats["bottom"] += 1
                            log(f"BOTTOM REVERSAL SENT: {exchange} {data['pair']}")
                    else:
                        stats["cooldown"] += 1

            except Exception as exc:
                stats["errors"] += 1
                errors_by_exchange[exchange] += 1
                log(f"SCAN ERROR | {exchange} {market.get('pair')} | {type(exc).__name__}: {exc}")

    save_json(STATE_FILE, state)
    log(
        f"RUN SUMMARY | scanned={stats['scanned']} errors={stats['errors']} "
        f"smart_buy={stats['smart']} bottom_reversal={stats['bottom']} "
        f"cooldown_blocked={stats['cooldown']}"
    )
    log(f"EXCHANGE ERRORS | BINANCE={errors_by_exchange['BINANCE']} GATE={errors_by_exchange['GATE']}")

    if smart_failures:
        top = sorted(smart_failures.items(), key=lambda item: item[1], reverse=True)[:12]
        log("SMART BUY FILTER FAILURES | " + " | ".join(f"{name}={count}" for name, count in top))
    if bottom_failures:
        top = sorted(bottom_failures.items(), key=lambda item: item[1], reverse=True)[:13]
        log("BOTTOM FILTER FAILURES | " + " | ".join(f"{name}={count}" for name, count in top))


if __name__ == "__main__":
    main()

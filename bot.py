import os
import json
import time
import math
import requests
from datetime import datetime, timezone

# ============================================================
# ALPHA PRO SCANNER V6.0 - DUAL EXCHANGE / DUAL SIGNAL
# Binance Spot + Gate Spot | CMC Rank 1-800
# Signal A: STRICT BUY (all mandatory checks must pass)
# Signal B: BOTTOM REVERSAL (separate, independent checks)
#
# GitHub Secrets required:
# TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, CMC_API_KEY
#
# Public market-data endpoints only. No exchange API keys needed.
# Smart-money / whale-like data are public-market proxies only.
# This bot sends alerts; it does NOT place trades.
# ============================================================

VERSION = "6.0"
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

# Strict Buy thresholds (intentionally conservative)
MIN_BUY_SCORE = 82
MIN_VOLUME_RATIO = 1.10
MAX_RISK_PERCENT = 4.0
MIN_RSI = 45
MAX_RSI = 70
MIN_BOOK_RATIO = 0.55
MIN_CVD_RATIO = 0.05
MIN_LARGE_BUYS = 1
MIN_SUPPORT_FIB_DISTANCE = 0.025

# Bottom Reversal thresholds (heuristic; not a guaranteed bottom)
BR_MIN_7D_CHANGE = -10.0       # must have fallen at least 10% over 7 days
BR_MIN_1H_CHANGE = 0.50
BR_MIN_24H_RVOL = 1.50
BR_MIN_1H_RVOL = 1.50
BR_MIN_4H_RVOL = 1.30
BR_MIN_LOWER_WICK = 0.15
BR_MAX_RSI_1H = 78
BR_MAX_RSI_4H = 75
BR_MIN_BTC_RS = -2.0
BR_MIN_SCORE = 7               # out of 10

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "AlphaProScanner/6.0"})


def log(message):
    print(f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] {message}", flush=True)


def safe_float(value, default=0.0):
    try:
        x = float(value)
        return x if math.isfinite(x) else default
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
        log(f"API error {url}: {exc}")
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
        log(f"Could not save {path}: {exc}")


def send_telegram(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        log("Telegram secrets missing; alert not sent.")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        r = SESSION.post(url, data={
            "chat_id": chat_id,
            "text": message,
            "disable_web_page_preview": True
        }, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        result = r.json()
        if not result.get("ok"):
            log(f"Telegram response not OK: {result}")
            return False
        return True
    except Exception as exc:
        log(f"Telegram send failed: {exc}")
        return False


def get_cmc_assets():
    api_key = os.getenv("CMC_API_KEY", "").strip()
    if not api_key:
        log("CMC_API_KEY missing.")
        return []
    cache = load_json(CACHE_FILE, {})
    now = int(time.time())
    if cache.get("timestamp", 0) + 3600 > now and cache.get("assets"):
        log("Using cached CMC listings.")
        return cache["assets"]

    data = http_get(
        f"{CMC_BASE}/v1/cryptocurrency/listings/latest",
        params={
            "start": 1, "limit": CMC_LIMIT, "convert": "USD",
            "sort": "market_cap", "sort_dir": "desc"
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
    vol = safe_float(asset.get("volume_24h"))
    score = 0
    if rank <= 50: score += 40
    elif rank <= 200: score += 32
    elif rank <= 500: score += 24
    elif rank <= 800: score += 16
    if cap > 5_000_000_000: score += 25
    elif cap > 1_000_000_000: score += 20
    elif cap > 100_000_000: score += 14
    elif cap > 20_000_000: score += 8
    turnover = vol / cap if cap > 0 else 0
    if turnover >= 0.10: score += 20
    elif turnover >= 0.04: score += 15
    elif turnover >= 0.01: score += 10
    if safe_float(asset.get("percent_30d")) > -20: score += 15
    return min(100, score)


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
    gains, losses = [], []
    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    return 100 - (100 / (1 + avg_gain / avg_loss))


def macd_state(values):
    if len(values) < 35:
        return False, False
    # MACD line and signal line using EMA series
    def ema_series(seq, period):
        out = []
        k = 2 / (period + 1)
        cur = sum(seq[:period]) / period
        out.extend([None] * (period - 1))
        out.append(cur)
        for v in seq[period:]:
            cur = v * k + cur * (1-k)
            out.append(cur)
        return out
    e12, e26 = ema_series(values, 12), ema_series(values, 26)
    line = [None if a is None or b is None else a-b for a,b in zip(e12,e26)]
    valid = [x for x in line if x is not None]
    if len(valid) < 10:
        return False, False
    signal = ema(valid, 9)
    rising = len(valid) >= 2 and valid[-1] > valid[-2]
    above_zero = valid[-1] > 0
    return above_zero, rising


def normalize_binance_klines(rows):
    out = []
    for r in rows or []:
        try:
            out.append({
                "time": int(r[0]), "open": safe_float(r[1]),
                "high": safe_float(r[2]), "low": safe_float(r[3]),
                "close": safe_float(r[4]), "volume": safe_float(r[5]),
                "quote_volume": safe_float(r[7]) if len(r) > 7 else safe_float(r[5])
            })
        except Exception:
            continue
    return out


def normalize_gate_klines(rows):
    # Gate row: [timestamp, quote_volume, close, high, low, open, base_volume, closed]
    out = []
    for r in rows or []:
        try:
            out.append({
                "time": int(r[0]), "open": safe_float(r[5]),
                "high": safe_float(r[3]), "low": safe_float(r[4]),
                "close": safe_float(r[2]), "volume": safe_float(r[6]),
                "quote_volume": safe_float(r[1])
            })
        except Exception:
            continue
    return sorted(out, key=lambda x: x["time"])


def get_klines(exchange, symbol, interval, limit=100):
    if exchange == "BINANCE":
        rows = http_get(f"{BINANCE_BASE}/api/v3/klines",
                        {"symbol": symbol, "interval": interval, "limit": limit})
        return normalize_binance_klines(rows)
    rows = http_get(f"{GATE_BASE}/spot/candlesticks",
                    {"currency_pair": symbol, "interval": interval, "limit": limit})
    return normalize_gate_klines(rows)


def get_tickers(exchange):
    if exchange == "BINANCE":
        data = http_get(f"{BINANCE_BASE}/api/v3/ticker/24hr")
        result = {}
        for x in data or []:
            sym = x.get("symbol", "")
            if sym.endswith("USDT"):
                result[sym] = {
                    "last": safe_float(x.get("lastPrice")),
                    "change24": safe_float(x.get("priceChangePercent")),
                    "quote_volume": safe_float(x.get("quoteVolume"))
                }
        return result
    data = http_get(f"{GATE_BASE}/spot/tickers")
    result = {}
    for x in data or []:
        sym = x.get("currency_pair", "")
        if sym.endswith("_USDT"):
            result[sym] = {
                "last": safe_float(x.get("last")),
                "change24": safe_float(x.get("change_percentage")),
                "quote_volume": safe_float(x.get("quote_volume"))
            }
    return result


def get_exchange_universe(exchange):
    if exchange == "BINANCE":
        data = http_get(f"{BINANCE_BASE}/api/v3/exchangeInfo")
        valid = set()
        for x in (data or {}).get("symbols", []):
            if x.get("status") == "TRADING" and x.get("quoteAsset") == "USDT" and x.get("isSpotTradingAllowed", True):
                valid.add(x.get("symbol"))
        return valid
    data = http_get(f"{GATE_BASE}/spot/currency_pairs")
    valid = set()
    for x in data or []:
        if x.get("quote") == "USDT" and x.get("trade_status") == "tradable":
            valid.add(x.get("id"))
    return valid


def build_ranked_markets(assets, exchange, valid_pairs, tickers):
    # Exclude ambiguous CMC symbols to avoid mapping the wrong asset.
    counts = {}
    for a in assets:
        counts[a["symbol"]] = counts.get(a["symbol"], 0) + 1
    markets = []
    for a in assets:
        sym = a["symbol"]
        if not sym or counts.get(sym) != 1:
            continue
        pair = f"{sym}USDT" if exchange == "BINANCE" else f"{sym}_USDT"
        if pair not in valid_pairs or pair not in tickers:
            continue
        if tickers[pair]["last"] <= 0 or tickers[pair]["quote_volume"] < 100_000:
            continue
        markets.append({"asset": a, "pair": pair, "ticker": tickers[pair]})
    return markets


def get_btc_market():
    k1 = get_klines("BINANCE", "BTCUSDT", "1h", 100)
    k4 = get_klines("BINANCE", "BTCUSDT", "4h", 100)
    if len(k1) < 60 or len(k4) < 60:
        return "UNKNOWN", 0.0
    c1 = [x["close"] for x in k1]
    c4 = [x["close"] for x in k4]
    bull = c1[-1] > (ema(c1, 50) or c1[-1]) and c4[-1] > (ema(c4, 50) or c4[-1])
    bear = c1[-1] < (ema(c1, 50) or c1[-1]) and c4[-1] < (ema(c4, 50) or c4[-1])
    change = ((c1[-1] / c1[-25]) - 1) * 100 if len(c1) >= 25 and c1[-25] else 0
    return ("BULLISH" if bull else "BEARISH" if bear else "NEUTRAL"), change


def orderbook_and_flow(exchange, pair):
    bids, asks = [], []
    buy_volume = sell_volume = 0.0
    large_buys = large_sells = 0
    if exchange == "BINANCE":
        ob = http_get(f"{BINANCE_BASE}/api/v3/depth", {"symbol": pair, "limit": 100})
        if ob:
            bids = [(safe_float(x[0]), safe_float(x[1])) for x in ob.get("bids", [])]
            asks = [(safe_float(x[0]), safe_float(x[1])) for x in ob.get("asks", [])]
        trades = http_get(f"{BINANCE_BASE}/api/v3/aggTrades", {"symbol": pair, "limit": 1000})
        vals = []
        for t in trades or []:
            qty = safe_float(t.get("q"))
            price = safe_float(t.get("p"))
            is_buyer_maker = bool(t.get("m"))
            side = "sell" if is_buyer_maker else "buy"
            vals.append((side, qty * price))
    else:
        ob = http_get(f"{GATE_BASE}/spot/order_book", {"currency_pair": pair, "limit": 100})
        if ob:
            bids = [(safe_float(x[0]), safe_float(x[1])) for x in ob.get("bids", [])]
            asks = [(safe_float(x[0]), safe_float(x[1])) for x in ob.get("asks", [])]
        trades = http_get(f"{GATE_BASE}/spot/trades", {"currency_pair": pair, "limit": 1000})
        vals = []
        for t in trades or []:
            qty = safe_float(t.get("amount"))
            price = safe_float(t.get("price"))
            side = str(t.get("side", "")).lower()
            vals.append((side, qty * price))
    for side, value in vals:
        if side == "buy":
            buy_volume += value
        elif side == "sell":
            sell_volume += value
    total = buy_volume + sell_volume
    cvd_ratio = (buy_volume - sell_volume) / total if total > 0 else 0
    bid_value = sum(p*q for p,q in bids)
    ask_value = sum(p*q for p,q in asks)
    book_ratio = bid_value / (bid_value + ask_value) if bid_value + ask_value > 0 else 0
    # "Large" means >= 95th percentile of sampled trade notional, not a known whale.
    notionals = sorted(v for _,v in vals if v > 0)
    threshold = notionals[int(0.95*(len(notionals)-1))] if len(notionals) >= 20 else float("inf")
    for side, value in vals:
        if value >= threshold:
            if side == "buy": large_buys += 1
            elif side == "sell": large_sells += 1
    pressure = "STRONG" if cvd_ratio >= 0.12 and book_ratio >= MIN_BOOK_RATIO else "MODERATE" if cvd_ratio > 0 else "WEAK"
    return {
        "cvd": cvd_ratio, "book": book_ratio,
        "large_buys": large_buys, "large_sells": large_sells,
        "pressure": pressure
    }


def candle_lower_wick(c):
    span = c["high"] - c["low"]
    if span <= 0:
        return 0.0
    body_low = min(c["open"], c["close"])
    return max(0.0, (body_low - c["low"]) / span)


def market_structure(candles):
    if len(candles) < 12:
        return False
    highs = [x["high"] for x in candles[-12:]]
    lows = [x["low"] for x in candles[-12:]]
    return highs[-1] > max(highs[-6:-1]) and lows[-1] > min(lows[-6:-1])


def volume_ratio(candles, period=20):
    if len(candles) < period + 1:
        return 0.0
    base = sum(x["quote_volume"] for x in candles[-period-1:-1]) / period
    return candles[-1]["quote_volume"] / base if base > 0 else 0.0


def find_support_and_fib(candles, price):
    lows = [x["low"] for x in candles[-50:]]
    highs = [x["high"] for x in candles[-50:]]
    support = min(lows) if lows else price
    swing_high = max(highs) if highs else price
    swing_low = support
    fib382 = swing_high - (swing_high - swing_low) * 0.382
    distances = []
    if price > 0:
        distances = [abs(price-support)/price, abs(price-fib382)/price]
    near = min(distances) <= MIN_SUPPORT_FIB_DISTANCE if distances else False
    return support, fib382, near


def score_strict(mtf, vol15, reversal, structure, near_zone, rsi15, fundamentals, flow):
    score = 0
    if mtf: score += 20
    if vol15 >= MIN_VOLUME_RATIO: score += 15
    if reversal: score += 12
    if structure: score += 10
    if near_zone: score += 8
    if rsi15 is not None and MIN_RSI <= rsi15 <= MAX_RSI: score += 10
    score += round(fundamentals * 0.15)
    smart = 0
    if flow["book"] >= MIN_BOOK_RATIO: smart += 10
    if flow["cvd"] >= MIN_CVD_RATIO: smart += 10
    score += smart
    if flow["large_buys"] > flow["large_sells"] and flow["cvd"] > 0 and flow["pressure"] == "STRONG":
        score += 10
    return min(120, score)


def analyze_market(exchange, market, btc_state, btc_change, btc_dominance):
    asset, pair, ticker = market["asset"], market["pair"], market["ticker"]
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

    rsi5, rsi15 = rsi(close5), rsi(close15)
    rsi1, rsi4, rsi1d = rsi(close1), rsi(close4), rsi(close1d)
    ema15_20, ema1_50, ema4_50 = ema(close15,20), ema(close1,50), ema(close4,50)
    ema15_bull = bool(ema15_20 and price > ema15_20)
    mtf = bool(ema1_50 and ema4_50 and ema15_20 and close1[-1] > ema1_50 and close4[-1] > ema4_50 and close15[-1] > ema15_20)

    vr5, vr15 = volume_ratio(c5), volume_ratio(c15)
    vr1, vr4, vr1d = volume_ratio(c1), volume_ratio(c4), volume_ratio(c1d)
    reversal = candle_lower_wick(c5[-1]) >= 0.25 and c5[-1]["close"] > c5[-1]["open"]
    reversal = reversal or (c15[-1]["close"] > c15[-1]["open"] and candle_lower_wick(c15[-1]) >= 0.25)
    structure = market_structure(c15)
    support, fib382, near_zone = find_support_and_fib(c15, price)

    flow = orderbook_and_flow(exchange, pair)
    fundamentals = fundamental_score(asset)
    score = score_strict(mtf, vr15, reversal, structure, near_zone, rsi15, fundamentals, flow)

    # ATR approximation and risk calculation
    ranges = [x["high"] - x["low"] for x in c15[-14:]]
    atr = sum(ranges)/len(ranges) if ranges else price*0.02
    entry = price
    stop = min(support, entry - 1.5*atr)
    if stop <= 0 or stop >= entry:
        stop = entry - 1.5*atr
    risk = ((entry-stop)/entry)*100 if entry > 0 else 99
    tp1, tp2 = entry + (entry-stop)*2, entry + (entry-stop)*3

    checks = {
        "MTF bullish": mtf,
        "15m volume >=1.10x": vr15 >= MIN_VOLUME_RATIO,
        "Bullish reversal candle": reversal,
        "Strong buying pressure": flow["pressure"] == "STRONG",
        "Positive Spot CVD": flow["cvd"] >= MIN_CVD_RATIO,
        "Large buys > sells": flow["large_buys"] >= MIN_LARGE_BUYS and flow["large_buys"] > flow["large_sells"],
        "Bullish market structure": structure,
        "Near support/Fibonacci": near_zone,
        "BTC market bullish": btc_state == "BULLISH",
        "RSI 45-70": rsi15 is not None and MIN_RSI <= rsi15 <= MAX_RSI,
        f"Score >={MIN_BUY_SCORE}": score >= MIN_BUY_SCORE,
        f"Stop risk <={MAX_RISK_PERCENT}%": risk <= MAX_RISK_PERCENT
    }
    strict_pass = all(checks.values())

    # Bottom reversal signal: pullback + fresh momentum/volume turn.
    change7 = ((close1d[-1] / close1d[-8]) - 1) * 100 if len(close1d) >= 8 and close1d[-8] else safe_float(asset.get("percent_7d"))
    change1h = ((close1[-1] / close1[-2]) - 1) * 100 if close1[-2] else 0
    macd1_above, macd1_rising = macd_state(close1)
    macdD_above, macdD_rising = macd_state(close1d)
    btc_rs = safe_float(ticker["change24"]) - btc_change
    lower_wick = max(candle_lower_wick(c5[-1]), candle_lower_wick(c15[-1]))
    br_checks = [
        change7 <= BR_MIN_7D_CHANGE,
        change1h >= BR_MIN_1H_CHANGE,
        ticker["change24"] > 0,
        vr1d >= BR_MIN_24H_RVOL,
        vr1 >= BR_MIN_1H_RVOL,
        vr4 >= BR_MIN_4H_RVOL,
        ema15_bull,
        macd1_rising,
        lower_wick >= BR_MIN_LOWER_WICK,
        rsi1 is not None and rsi1 <= BR_MAX_RSI_1H,
        rsi4 is not None and rsi4 <= BR_MAX_RSI_4H,
        btc_rs >= BR_MIN_BTC_RS
    ]
    br_score = sum(1 for x in br_checks if x)
    br_pass = (change7 <= BR_MIN_7D_CHANGE and change1h >= BR_MIN_1H_CHANGE
               and ticker["change24"] > 0 and ema15_bull and macd1_rising
               and vr1 >= BR_MIN_1H_RVOL and vr4 >= BR_MIN_4H_RVOL
               and lower_wick >= BR_MIN_LOWER_WICK and br_score >= BR_MIN_SCORE)

    return {
        "exchange": exchange, "pair": pair, "asset": asset, "price": price,
        "change5": ((close5[-1]/close5[-2])-1)*100 if close5[-2] else 0,
        "change1h": change1h, "change24": ticker["change24"], "change7": change7,
        "vr5": vr5, "vr15": vr15, "vr1": vr1, "vr4": vr4, "vr1d": vr1d,
        "rsi1": rsi1, "rsi4": rsi4, "rsi1d": rsi1d,
        "ema15_bull": ema15_bull, "macd1_above": macd1_above,
        "macd1_rising": macd1_rising, "macdD_above": macdD_above,
        "macdD_rising": macdD_rising, "lower_wick": lower_wick,
        "btc_rs": btc_rs, "btc_state": btc_state, "btc_dominance": btc_dominance,
        "fundamentals": fundamentals, "flow": flow, "score": score,
        "checks": checks, "strict_pass": strict_pass,
        "support": support, "fib382": fib382, "entry": entry,
        "stop": stop, "tp1": tp1, "tp2": tp2, "risk": risk,
        "br_score": br_score, "br_pass": br_pass
    }


def fmt_price(x):
    if x >= 1000: return f"{x:,.2f}"
    if x >= 1: return f"{x:.5f}".rstrip("0").rstrip(".")
    if x >= 0.01: return f"{x:.6f}".rstrip("0").rstrip(".")
    return f"{x:.8f}".rstrip("0").rstrip(".")


def strict_message(d):
    a, f = d["asset"], d["flow"]
    return (
        f"🟢 ALPHA PRO SCANNER V{VERSION}\\n"
        f"🚨 STRICT BUY SIGNAL\\n"
        f"━━━━━━━━━━━━━━━━━━\\n"
        f"Exchange: {d['exchange']} SPOT\\n"
        f"🪙 {a['name']} ({d['pair']}) | CMC Rank #{a['rank']}\\n"
        f"💰 Price: {fmt_price(d['price'])}\\n"
        f"📊 Score: {d['score']}/120\\n"
        f"🏛 CMC Fundamentals: {d['fundamentals']}/100\\n"
        f"🧠 Smart Money Proxy: Book {f['book']:.2f} | CVD {f['cvd']:+.2f}\\n"
        f"🐋 Large trade proxy: Buy {f['large_buys']} / Sell {f['large_sells']}\\n"
        f"💹 Buying Pressure: {f['pressure']}\\n"
        f"📈 Volume 5m/15m: {d['vr5']:.2f}x / {d['vr15']:.2f}x\\n"
        f"₿ BTC Market: {d['btc_state']}\\n"
        f"📍 Support: {fmt_price(d['support'])}\\n"
        f"🌀 Fib 0.382: {fmt_price(d['fib382'])}\\n"
        f"🎯 Entry: {fmt_price(d['entry'])}\\n"
        f"🛑 Stop Loss: {fmt_price(d['stop'])} (Risk {d['risk']:.2f}%)\\n"
        f"🎯 TP1 (2R): {fmt_price(d['tp1'])}\\n"
        f"🎯 TP2 (3R): {fmt_price(d['tp2'])}\\n"
        f"━━━━━━━━━━━━━━━━━━\\n"
        f"✅ All 12 mandatory checks passed.\\n"
        f"⚠️ Public-data proxies only; not verified institutional activity."
    )


def bottom_message(d):
    a = d["asset"]
    btc_dom = f"{d['btc_dominance']:.2f}%" if d["btc_dominance"] is not None else "Unavailable"
    return (
        f"🚨 BOTTOM REVERSAL WATCH\\n"
        f"━━━━━━━━━━━━━━━━━━\\n"
        f"Exchange: {d['exchange']} SPOT\\n"
        f"Pair: {d['pair']} | CMC #{a['rank']} ({a['name']})\\n"
        f"PRICE CHANGE\\n"
        f"5M: {d['change5']:+.2f}% | 1H: {d['change1h']:+.2f}%\\n"
        f"24H: {d['change24']:+.2f}% | 7D: {d['change7']:+.2f}%\\n"
        f"RELATIVE VOLUME\\n"
        f"1H: {d['vr1']:.2f}x | 4H: {d['vr4']:.2f}x | 1D: {d['vr1d']:.2f}x\\n"
        f"INDICATORS\\n"
        f"EMA 15M: {'Bullish' if d['ema15_bull'] else 'Bearish'}\\n"
        f"RSI 1H/4H/1D: {d['rsi1']:.1f}/{d['rsi4']:.1f}/{d['rsi1d']:.1f}\\n"
        f"MACD 1H: {'Above zero' if d['macd1_above'] else 'Below zero'} + "
        f"{'Rising' if d['macd1_rising'] else 'Falling'}\\n"
        f"MACD 1D: {'Above zero' if d['macdD_above'] else 'Below zero'} + "
        f"{'Rising' if d['macdD_rising'] else 'Falling'}\\n"
        f"BTC Relative Strength: {d['btc_rs']:+.2f}%\\n"
        f"Lower Wick: {d['lower_wick']*100:.1f}%\\n"
        f"BTC Dominance: {btc_dom}\\n"
        f"Confirmation Score: {d['br_score']}/12\\n"
        f"━━━━━━━━━━━━━━━━━━\\n"
        f"⚠️ সম্ভাব্য রিভার্সাল; নিশ্চিত Bottom নয়। Entry নেওয়ার আগে নিজে chart confirmation নাও।"
    )


def can_alert(state, key):
    last = safe_float(state.get("alerts", {}).get(key), 0)
    return time.time() - last >= COOLDOWN_HOURS * 3600


def mark_alert(state, key):
    state.setdefault("alerts", {})[key] = int(time.time())


def main():
    log(f"ALPHA PRO SCANNER V{VERSION} starting...")
    assets = get_cmc_assets()
    if not assets:
        log("No CMC assets; stopping.")
        return
    btc_state, btc_change = get_btc_market()
    btc_dominance = get_btc_dominance()
    log(f"CMC assets={len(assets)} | BTC={btc_state} ({btc_change:+.2f}%) | BTC dominance={btc_dominance}")

    state = load_json(STATE_FILE, {})
    state.setdefault("alerts", {})
    state.setdefault("offsets", {})
    stats = {"scanned": 0, "errors": 0, "strict": 0, "bottom": 0, "cooldown": 0}
    strict_failures = {}
    bottom_failures = {}

    for exchange in ("BINANCE", "GATE"):
        log(f"Loading {exchange} markets...")
        valid_pairs = get_exchange_universe(exchange)
        tickers = get_tickers(exchange)
        markets = build_ranked_markets(assets, exchange, valid_pairs, tickers)
        if not markets:
            log(f"No eligible {exchange} markets.")
            continue

        offset = int(state["offsets"].get(exchange, 0)) % len(markets)
        batch = []
        for i in range(min(BATCH_SIZE_PER_EXCHANGE, len(markets))):
            batch.append(markets[(offset + i) % len(markets)])
        state["offsets"][exchange] = (offset + len(batch)) % len(markets)
        log(f"{exchange}: eligible={len(markets)}, batch={len(batch)}, offset={offset}")

        for market in batch:
            stats["scanned"] += 1
            try:
                d = analyze_market(exchange, market, btc_state, btc_change, btc_dominance)
                if not d:
                    stats["errors"] += 1
                    continue

                # Filter-failure analytics: see what is blocking Strict Buy signals.
                for check_name, passed in d["checks"].items():
                    if not passed:
                        strict_failures[check_name] = strict_failures.get(check_name, 0) + 1
                br_names = [
                    "7D pullback", "1H positive momentum", "24H positive",
                    "1D relative volume", "1H relative volume", "4H relative volume",
                    "15M EMA bullish", "1H MACD rising", "lower-wick confirmation",
                    "1H RSI acceptable", "4H RSI acceptable", "BTC relative strength"
                ]
                br_values = [
                    d["change7"] <= BR_MIN_7D_CHANGE,
                    d["change1h"] >= BR_MIN_1H_CHANGE,
                    d["change24"] > 0,
                    d["vr1d"] >= BR_MIN_24H_RVOL,
                    d["vr1"] >= BR_MIN_1H_RVOL,
                    d["vr4"] >= BR_MIN_4H_RVOL,
                    d["ema15_bull"],
                    d["macd1_rising"],
                    d["lower_wick"] >= BR_MIN_LOWER_WICK,
                    d["rsi1"] is not None and d["rsi1"] <= BR_MAX_RSI_1H,
                    d["rsi4"] is not None and d["rsi4"] <= BR_MAX_RSI_4H,
                    d["btc_rs"] >= BR_MIN_BTC_RS
                ]
                for check_name, passed in zip(br_names, br_values):
                    if not passed:
                        bottom_failures[check_name] = bottom_failures.get(check_name, 0) + 1

                # Each signal type has its own exchange+pair cooldown.
                strict_key = f"STRICT:{exchange}:{d['pair']}"
                bottom_key = f"BOTTOM:{exchange}:{d['pair']}"

                if d["strict_pass"]:
                    if can_alert(state, strict_key):
                        if send_telegram(strict_message(d)):
                            mark_alert(state, strict_key)
                            stats["strict"] += 1
                            log(f"STRICT BUY sent: {exchange} {d['pair']}")
                    else:
                        stats["cooldown"] += 1

                if d["br_pass"]:
                    if can_alert(state, bottom_key):
                        if send_telegram(bottom_message(d)):
                            mark_alert(state, bottom_key)
                            stats["bottom"] += 1
                            log(f"BOTTOM REVERSAL sent: {exchange} {d['pair']}")
                    else:
                        stats["cooldown"] += 1

            except Exception as exc:
                stats["errors"] += 1
                log(f"Scan error {exchange} {market.get('pair')}: {exc}")

    save_json(STATE_FILE, state)
    log(
        "RUN SUMMARY | "
        f"scanned={stats['scanned']} errors={stats['errors']} "
        f"strict_buy={stats['strict']} bottom_reversal={stats['bottom']} "
        f"cooldown_blocked={stats['cooldown']}"
    )
    if strict_failures:
        top = sorted(strict_failures.items(), key=lambda x: x[1], reverse=True)[:12]
        log("STRICT FILTER FAILURES | " + " | ".join(f"{k}={v}" for k, v in top))
    if bottom_failures:
        top = sorted(bottom_failures.items(), key=lambda x: x[1], reverse=True)[:12]
        log("BOTTOM FILTER FAILURES | " + " | ".join(f"{k}={v}" for k, v in top))


if __name__ == "__main__":
    main()

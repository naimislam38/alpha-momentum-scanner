

import os
import time
import requests

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

SPOT_URL = "https://api.binance.com"
FUTURES_URL = "https://fapi.binance.com"

INTERVAL = "15m"
TOP_COINS = 15
MIN_VOLUME = 5_000_000

session = requests.Session()


def get_data(url, params=None):
    response = session.get(url, params=params, timeout=15)
    response.raise_for_status()
    return response.json()


def ema(values, period):
    multiplier = 2 / (period + 1)
    result = values[0]

    for value in values[1:]:
        result = (value * multiplier) + (result * (1 - multiplier))

    return result


def calculate_rsi(closes, period=14):
    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]

    gains = [max(change, 0) for change in changes[-period:]]
    losses = [max(-change, 0) for change in changes[-period:]]

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    if avg_loss == 0:
        return 100

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def scan_market(market, base_url):
    signals = []

    if market == "SPOT":
        tickers = get_data(base_url + "/api/v3/ticker/24hr")
        klines_url = base_url + "/api/v3/klines"
    else:
        tickers = get_data(base_url + "/fapi/v1/ticker/24hr")
        klines_url = base_url + "/fapi/v1/klines"

    candidates = []

    for ticker in tickers:
        symbol = ticker["symbol"]

        if not symbol.endswith("USDT"):
            continue

        if any(x in symbol for x in ["UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT"]):
            continue

        volume = float(ticker.get("quoteVolume", 0))
        change = float(ticker.get("priceChangePercent", 0))

        if volume >= MIN_VOLUME and change >= 1.5:
            candidates.append((symbol, volume, change))

    candidates.sort(key=lambda x: x[1], reverse=True)

    for symbol, volume, change in candidates[:TOP_COINS]:
        try:
            candles = get_data(
                klines_url,
                {
                    "symbol": symbol,
                    "interval": INTERVAL,
                    "limit": 50
                }
            )

            # Ignore the currently forming candle
            candles = candles[:-1]

            if len(candles) < 30:
                continue

            closes = [float(c[4]) for c in candles]
            highs = [float(c[2]) for c in candles]
            volumes = [float(c[5]) for c in candles]

            last_close = closes[-1]
            previous_high = highs[-2]

            ema9 = ema(closes[-30:], 9)
            ema21 = ema(closes[-30:], 21)
            rsi = calculate_rsi(closes)

            average_volume = sum(volumes[-21:-1]) / 20
            current_volume = volumes[-1]

            volume_ratio = (
                current_volume / average_volume
                if average_volume > 0 else 0
            )

            if (
                ema9 > ema21
                and 55 <= rsi <= 72
                and last_close > previous_high
                and volume_ratio >= 1.3
            ):
                signals.append(
                    f"🚀 {market} MOMENTUM ALERT\n"
                    f"Coin: {symbol}\n"
                    f"Price: {last_close:.8g} USDT\n"
                    f"RSI: {rsi:.1f}\n"
                    f"EMA 9: {ema9:.8g}\n"
                    f"EMA 21: {ema21:.8g}\n"
                    f"Volume: {volume_ratio:.2f}x average\n"
                    f"24h Change: {change:.2f}%\n"
                    f"24h Quote Volume: ${volume:,.0f}\n"
                    f"Timeframe: {INTERVAL}"
                )

            time.sleep(0.15)

        except Exception as error:
            print(f"{market} {symbol} error: {error}")

    return signals


def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        raise ValueError("Telegram secrets are missing!")

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    response = session.post(
        url,
        data={
            "chat_id": CHAT_ID,
            "text": message
        },
        timeout=15
    )

    response.raise_for_status()

    if not response.json().get("ok"):
        raise RuntimeError("Telegram could not send the message")


def main():
    print("ALPHA MOMENTUM SCANNER STARTED")

    all_signals = []

    for market, url in [
        ("SPOT", SPOT_URL),
        ("FUTURES", FUTURES_URL)
    ]:
        try:
            print(f"Scanning {market}...")
            all_signals.extend(scan_market(market, url))
        except Exception as error:
            print(f"{market} scan error: {error}")

    if all_signals:
        message = (
            "🔥 ALPHA MOMENTUM SCANNER 🔥\n\n"
            + "\n\n--------------------\n\n".join(all_signals[:10])
            + "\n\n⚠️ Research alert only. Not financial advice."
        )

        send_telegram(message)
        print(f"Sent {min(len(all_signals), 10)} alerts to Telegram.")

    else:
        print("No qualifying momentum signals found.")

    print("SCAN COMPLETED")


if __name__ == "__main__":
    main()

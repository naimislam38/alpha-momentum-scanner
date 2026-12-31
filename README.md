ALPHA PRO SCANNER V7.1

Files:
- bot.py: complete scanner source
- requirements.txt: Python dependencies
- .github/workflows/alpha-pro-scanner.yml: scheduled GitHub Actions workflow

GitHub setup:
1. Replace the repository's bot.py with this bot.py.
2. Replace/update requirements.txt.
3. Add the workflow file at .github/workflows/alpha-pro-scanner.yml.
4. In GitHub repository Settings -> Secrets and variables -> Actions, add:
   TELEGRAM_BOT_TOKEN
   TELEGRAM_CHAT_ID
   CMC_API_KEY
5. Ensure Actions are enabled and the workflow has read/write repository contents permission.
6. Run the workflow manually once using Actions -> Alpha Pro Scanner V7.1 -> Run workflow.

Early Pre-Pump:
- 12 scored checks; GREEN alert at 9/12 or higher only.
- Minimum 24h quote volume: $500,000.
- 6-hour per-pair cooldown.
- Sends a 4H candlestick chart image (last 50 completed 4H candles, EMA20 and volume bars),
  followed by the full Telegram signal text.

Important:
- This is a market scanner, not an execution bot. It does not place trades.
- CVD/order-book data are public-market proxies, not verified institutional/whale identities.
- Chart/indicator confirmation does not guarantee a pump or profitable trade.
- The workflow commits alert_history.json and cmc_cache.json so cooldown and cache state persist.

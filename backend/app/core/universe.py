"""Configured asset universe (single source of truth).

Crypto BTC/ETH/SOL/XRP; stocks AAPL/NVDA/TSLA/MSFT/AMZN/META/QQQ/GOOGL.
QQQ doubles as the labelled index proxy in the overview (no SPX/DJI in
the universe — those are never invented)."""

CRYPTO = ["BTC", "ETH", "SOL", "XRP"]
STOCKS = ["AAPL", "NVDA", "TSLA", "MSFT", "AMZN", "META", "QQQ", "GOOGL"]
DISPLAY = {
    "BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "XRP": "XRP",
    "AAPL": "Apple", "NVDA": "NVIDIA", "TSLA": "Tesla", "MSFT": "Microsoft",
    "AMZN": "Amazon", "META": "Meta", "QQQ": "Invesco QQQ", "GOOGL": "Alphabet",
}

# (symbol, asset_class, display_name) in dashboard order.
ASSETS = (
    [(symbol, "crypto", DISPLAY[symbol]) for symbol in CRYPTO]
    + [(symbol, "stock", DISPLAY[symbol]) for symbol in STOCKS]
)

# IV Surface Studio

Live implied volatility surfaces for NSE and BSE F&O, built on your own Upstox account.

> Work in progress: the project is being rebuilt from a single script into a desktop app.
> This branch currently contains the pricing and surface engine.

## Engine

- Black-76 pricing and a vectorised implied volatility solver (`ivsurface/core/black.py`)
- Forward per expiry from put-call parity, so dividends and futures basis are handled
- Out-of-the-money quotes only, with spread, minimum-price and wing filters
- SVI smile per expiry, weighted by bid/ask width (`ivsurface/core/svi.py`)
- Surface interpolated in total variance across expiries (`ivsurface/core/surface.py`)
- 30-day constant-maturity ATM IV, 25-delta risk reversal and butterfly, plain-language readings

## Roadmap

1. Upstox connection: login, instrument list, option chain, live websocket feed
2. Desktop interface (PySide6) with 3D surface, smiles, term structure and option chain
3. Windows `.exe` that needs no Python install
4. Locally recorded IV history for percentiles

## Development

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

## Disclaimer

For education and research. Nothing here is investment advice, and the author is not
responsible for losses arising from its use.

# IV Surface Studio

Live implied volatility surfaces for NSE and BSE F&O, using your own Upstox or Zerodha (Kite Connect) account.
Pick any F&O index or stock and the app builds the full volatility surface from the
option chain and keeps it updated while the market is open. It runs on Windows as a
single `.exe` with nothing else to install.

![Main window with demo data](Assets/screenshots/overview.png)

*Screenshots use the built-in demo data, not real market prices.*

**[Download the latest version](https://github.com/KapishYadavv/interpolated-volatility-surface/releases/latest)**
(Windows 10 or 11, 64-bit)

---

## What it shows

| Panel | What you see |
|---|---|
| **Implied volatility surface** | IV across strikes and expiries in 3D. Drag to rotate. White dots are the market quotes used; hover over one to see that exact option (expiry, strike, CE/PE, price, IV and bid/ask IV). |
| **Readings** | Plain-language numbers: 30-day ATM IV, IV percentile and IV rank, put/call skew versus its recent average, IV versus 20-session realised volatility, term structure shape, India VIX percentile. |
| **Smile** | IV by strike for one expiry: OTM puts (amber), OTM calls (teal), bid/ask IV range as thin bars, and the fitted curve. The dashed line is the forward. Hover over a dot to see that option's details. |
| **ATM term structure** | ATM IV for each expiry. The diamond marks the interpolated 30-day point. |
| **Expiries** | Forward, ATM IV, 25-delta risk reversal and butterfly, number of quotes used and fit error per expiry. |
| **Option chain** | Calls on the left, puts on the right, IV for each option, ITM rows shaded. |

Readings describe the current state of volatility and how it compares with history. The
app does not suggest trades.

## Getting started

### 1. Download and open

Download `IVSurfaceStudio.exe` from the
[releases page](https://github.com/KapishYadavv/interpolated-volatility-surface/releases/latest)
and double-click it.

The file is not code-signed, so Windows may show **"Windows protected your PC"**. Click
**More info**, then **Run anyway**. The first start takes 10 to 20 seconds while the
program unpacks; later starts are quicker.

### 2. Read the first-launch notice

<img src="Assets/screenshots/first-launch.png" width="460" alt="First-launch notice">

This appears once. Click **I understand** to continue. **Read full disclaimer** shows the
complete text from [disclaimer.md](disclaimer.md).

### 3. Connecting your broker account

<img src="Assets/screenshots/connect.png" width="480" alt="Connect dialog">

Choose your broker in the **Broker** box at the top of the dialog. Either way you need an
API app from the broker. This is a one-time setup and involves no coding.

#### Upstox

1. In the app, click **Open page**. It opens the Upstox developer apps page
   (`account.upstox.com/developer/apps`). Log in with your Upstox account.
2. Create a new app. Give it any name. For **Redirect URL**, enter exactly
   `http://127.0.0.1:5055/callback` (use the **Copy** button in the app).
3. Upstox shows an **API Key** and an **API Secret**. Paste both into the app.
4. Click **Log in with Upstox**. Your browser opens the normal Upstox login page. After
   you log in, the browser shows "Login complete" and the app continues by itself.

Upstox sessions end every day at 3:30 AM.

#### Zerodha (Kite Connect)

Live quotes need Zerodha's paid Kite Connect plan. The free Personal plan does not
include market data, and the app shows a message saying so if your app is on it.

1. Select **Zerodha (Kite Connect)** and click **Open page**. It opens the Kite Connect
   developer console (`developers.kite.trade/apps`). Sign in and create a new app.
2. For **Redirect URL**, enter exactly `http://127.0.0.1:5055/callback` (use the
   **Copy** button in the app).
3. Open the app to see its **API Key** and **API Secret**. Paste both into the app.
4. Click **Log in with Zerodha**. Your browser opens the normal Kite login page. After
   you log in, the browser shows "Login complete" and the app continues by itself.

Zerodha sessions end every day at 6:00 AM.

With either broker you log in once per day. With **Remember on this computer** ticked,
you only re-enter the key and secret if you change them: when the app starts, click
**Log in with Upstox** (or Zerodha) and your browser opens the login page.

No account yet? Click **Try with demo data** to explore the app with synthetic prices.

### 4. Choose what to look at

- **Underlying**: type to search, for example `NIFTY`, `BANKNIFTY`, `SENSEX` or `RELIANCE`.
  Every F&O index and stock on NSE and BSE is listed.
- **Expiries**: tick the expiries to include. The nearest six are selected by default.
- **View > X axis**: show strikes as moneyness (K/F %), absolute strike, or log-moneyness.
- **File > Export**: save the surface grid or the market points as CSV, or the 3D chart as PNG.

![Option chain tab](Assets/screenshots/option-chain.png)

## Live data

The status bar shows where the numbers come from:

- **LIVE**: quotes stream from your broker's market data feed (Upstox Market Data Feed or Kite Ticker). The surface recalculates every second.
- **POLLING**: the live feed is unavailable, so the app refreshes the option chain every few seconds.
- **DEMO**: synthetic prices.

When the market is closed most options have no bid or ask. The app then uses last traded
prices and shows a notice saying so.

### About IV percentile

Neither Upstox nor Zerodha publishes historical implied volatility. The app records the 30-day ATM IV
and skew for each underlying once a day while it is running, and percentiles are
calculated from that record. Until five sessions are recorded the panel shows
"Building history"; the window is shown next to each value (for example
"42 sessions recorded", or "1 year" once a full year exists). The India VIX percentile
uses a year of daily closes from your broker and is available immediately.

## Your data and privacy

- Everything runs on your computer. There is no server run by the author.
- Your API key, API secret and daily login token are stored in
  `%APPDATA%\IVSurfaceStudio`. The secret and token are encrypted with Windows' built-in
  protection for your user account, so the file cannot be read from another account or PC.
- The key and secret are sent only to your broker (Upstox or Zerodha), to log you in.
  Market data requests go only to that broker.
- **Settings > Forget saved login** deletes the stored credentials.

## Troubleshooting

| Problem | Fix |
|---|---|
| "Port 5055 is in use" | Change the port in the redirect URL in both the app and your broker's API app, for example `http://127.0.0.1:5056/callback`. |
| Broker login page shows a redirect error | The redirect URL in your Upstox or Kite Connect app must match the app's exactly, including `/callback`. |
| "Your session has ended" | Upstox sessions expire at 3:30 AM, Zerodha sessions at 6:00 AM. Log in again. |
| "Zerodha refused market data for this app" | Your Kite Connect app is on the free Personal plan. Live quotes need the paid Kite Connect plan. |
| A stock shows few points or no surface | Illiquid contracts may not have enough two-sided quotes. Try fewer, nearer expiries. |
| Status stays on POLLING | The live feed could not connect; the app keeps working on refreshes. Check your firewall allows the app. |

Logs are written to `%APPDATA%\IVSurfaceStudio\app.log`.

## How it is calculated

- **Prices**: bid/ask mid where both sides are quoted, otherwise last traded price (configurable in Settings).
- **Forward** for each expiry from put-call parity on near-the-money strikes, so dividends and futures basis are accounted for.
- **Implied volatility** with Black-76 on out-of-the-money options (puts below the forward, calls above).
- **Filters**: quotes with very wide spreads, prices under Rs 0.10, isolated spikes, and strikes beyond 3.5 standard deviations are left out.
- **Smile fit**: SVI per expiry, weighted by bid/ask width.
- **Surface**: linear interpolation in total variance between expiries at equal moneyness.
- **25-delta risk reversal and butterfly** from the fitted smile; 30-day values interpolated between expiries.

## Building from source

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python -m ivsurface                                  # run the app
.venv\Scripts\pyinstaller packaging\IVSurfaceStudio.spec --noconfirm  # build dist\IVSurfaceStudio.exe
```

Pushing a tag such as `v1.0.1` makes GitHub Actions run the tests, build the executable,
self-test it and attach it to a release.

## Roadmap

1. Delta-based strike axis
2. Surface comparison: save snapshots and compare two times of day
3. Multiple broker support: Dhan, Groww & more (Upstox and Zerodha are supported).  
4. Crypto options support

## Contributing

Fork the repository, create a branch and open a pull request. Please run the tests first.

## Disclaimer

This tool is for analytics and education only. It is not investment advice, and the
author is not SEBI registered. Market data and calculated values may be delayed or
inaccurate. You are responsible for your own trading decisions. See
[disclaimer.md](disclaimer.md) for the full text.

This project is independent and not affiliated with Upstox, Zerodha, NSE or BSE.

Licensed under the [MIT License](LICENSE).

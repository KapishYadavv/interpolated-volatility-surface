Live implied volatility surfaces for NSE and BSE F&O, using your own Upstox or Zerodha (Kite Connect) account.

**New in 1.2.1:**

- **Zerodha (Kite Connect) support.** The connect dialog has a new **Broker** box. Choose Upstox or Zerodha, then enter that broker's API key and secret. Zerodha live quotes need the paid Kite Connect plan; the free Personal plan does not include market data, and the app shows a message saying so.
- Zerodha logins end every day at 6:00 AM (Upstox at 3:30 AM). With **Remember on this computer** ticked, the app opens your broker's login page as soon as it starts.

**Download `IVSurfaceStudio.exe` below and double-click it.** No Python or other install needed (Windows 10/11, 64-bit).

- The file is not code-signed, so Windows SmartScreen may say "Windows protected your PC". Click **More info**, then **Run anyway**.
- First start takes 10 to 20 seconds while the program unpacks; later starts are faster.
- You can compare the file with `SHA256SUMS.txt` to confirm the download is intact.

See the [README](https://github.com/KapishYadavv/interpolated-volatility-surface#readme) for the two-minute Upstox or Zerodha setup.

This tool is for analytics and education only. It is not investment advice, and the author is not SEBI registered. See [disclaimer.md](https://github.com/KapishYadavv/interpolated-volatility-surface/blob/main/disclaimer.md).

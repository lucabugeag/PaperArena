# PaperArena

**Replay a stock portfolio, compare it with buy and hold, and trace every dollar back to a fill.**

PaperArena v1.0.0rc1 is an offline Python simulator. Four strategies each start with $10,000 and trade the same stocks on the same days. Each strategy shares its cash across stocks. The dashboard shows daily profit and loss, stock contributions, fees, closing drawdown and the decisions behind each trade.

![PaperArena showing daily net P&L, fees and stock contributions for a fictional portfolio](docs/dashboard.png)

## Run the demo

Use Python 3.11 or newer in a fresh virtual environment. From the extracted source folder, run

```sh
python -m pip install .
paperarena demo --open
paperarena verify paperarena-demo
```

Building from source needs setuptools. With a downloaded wheel you can install entirely offline using `python -m pip install --no-index --no-deps paperarena-1.0.0rc1-py3-none-any.whl`. PaperArena uses the Python standard library at runtime. You can also invoke the CLI as `python -m paperarena`.

The demo creates **paperarena-demo/dashboard.html** and verifies the saved run. Open the file directly if you skipped `--open`. Select a day to inspect cash and fills, choose **Standings** to compare net results, or use **Replay** to step through the sessions. [See the mobile calendar](docs/mobile.png).

Every bundled price is invented. The demo uses 43 simulated weekdays in March and April 2031. These numbers let you check an installation.

| Strategy | Ending cash | Fees paid | Net vs. holding |
| --- | ---: | ---: | ---: |
| Buy and hold | $9,944.25 | $8 | $0.00 |
| One-day momentum | $10,313.68 | $78 | +$369.43 |
| Five-close average | $11,064.94 | $26 | +$1,120.69 |
| Ten-close breakout | $9,578.99 | $20 | −$365.26 |

Run `paperarena demo --out another-demo` for a second copy. Existing run folders are never reused.

## Use your own prices

Put one CSV per symbol, such as `ALFA.csv` and `BRIX.csv`, directly in a folder named `prices`. Use the following format, in increasing date order.

```csv
Date,Open,Close
2031-02-27,101.20,102.30
2031-02-28,102.40,101.75
2031-03-03,101.60,103.10
```

The excerpt shows the format only. Supply at least 11 earlier sessions for warm-up, both scoring dates and matching sessions across all files. Keep output outside the prices folder.

```sh
mkdir runs
paperarena portfolio --prices prices --start 2031-03-03 --end 2031-04-30 --out runs --name first --open
paperarena verify runs/first
paperarena portfolio --list runs
```

To use the bundled data in the source checkout, replace `--prices prices` with `--prices paperarena/examples/demo --synthetic`. For an extra check against missing sessions, pass `--calendar sessions.csv` with a `Date` column. Without it, a date absent from every file can go unnoticed.

## What the results mean

- Signals use completed closes. Orders execute at the next open. Remaining shares sell at the final close.
- Trades use whole shares, a ten-share cap per stock and a $1 fee per filled order. The benchmark follows the same constraints and may retain cash.
- The portfolio simulator uses supplied prices directly. It does not add spread, slippage, taxes, interest, dividends or split adjustments. Check how your input prices treat corporate actions.
- A replay checks whether the supplied inputs and rules reproduce the saved numbers. It cannot validate a price provider, prove a sample was unseen or predict future returns.

The simulator has no brokerage integration, live feed or account credentials. A saved run includes price data. Keep your own runs and research outside the repository.

[Simulation rules and files](docs/simulator.md) · [Testing and release checks](docs/testing.md) · [Copyright and rights](LICENSE)

## Optional local preview

With Docker installed, build and serve only the generated sample dashboard.

```sh
docker build -t paperarena-preview .
docker run --rm -p 127.0.0.1:8080:8080 paperarena-preview
```

Open [the preview](http://127.0.0.1:8080/) on the same machine. Stop it with Ctrl+C.

## Project

Copyright © 2026 Luca. All rights reserved. See [LICENSE](LICENSE) for the current terms.

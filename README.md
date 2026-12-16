# PaperArena

**Can you beat buy and hold after fees?** Build a strategy without writing code or replay four stock strategies on the same historical prices.

**[Build a strategy](https://lucabugeag.github.io/PaperArena/?view=builder&from=github)** · **[Try the interactive demo](https://lucabugeag.github.io/PaperArena/?strategy=momentum1&date=2017-01-05&from=github)** · [Replay one trading day at a time](https://lucabugeag.github.io/PaperArena/?view=replay&from=github)

No sign-in or installation needed. One-day momentum gained **$133.70** on January 5, 2017. Tap **Vs. buy and hold** to see whether that was enough to win the day. Open **Standings** to compare the full quarter.

PaperArena is an offline paper-trading simulator for Python 3.11+. Each strategy gets its own $10,000 account. Stocks within that account compete for the same cash. Use the dashboard to explore daily profit and loss, unfilled orders, fees and drawdowns. No broker account, API key or live feed is required.

[Quick start](#quick-start) · [Releases](https://github.com/lucabugeag/PaperArena/releases) · [Simulation rules](docs/simulator.md) · [Testing](docs/testing.md) · [Demo privacy](docs/testing.md#demo-privacy) · [MIT license](LICENSE)

## Build your own strategy

Open **Build a strategy** from the dashboard. Choose a starting rule, then edit the buy and sell signals independently. Try buying at a new seven-session closing high and selling at or below the five-session average. Set the starting cash and fee per filled order, then choose **Run comparison**.

- Drag the chart slider to compare cumulative profit at each close. The table shows full-period results for both accounts.
- Open **What if trading fees were zero?** to see how much of the gap comes from fees and which purchases change when the money is available to invest.
- Open **Inspect filled orders** to trace trades, fees and cash. Both accounts use the same stocks, dates and ten-share limit per stock.
- On the public demo, **Copy test link** saves the settings in the link. Anyone you send it to can see the inputs. The offline dashboard uses the prices in your own run.

The [builder rules](docs/simulator.md#strategy-builder) run in your browser. Trying many settings on one quarter can overfit those prices. Use another period to check your idea.

## A profitable quarter can still lag the benchmark

One-day momentum earned **$810.39** after fees in this Q1 2017 simulation. Buy and hold earned **$1,247.06** on the same four stocks. The calendar shows January, while the account total covers the full quarter.

[![Open the Q1 2017 demo. Momentum gained $508.22 in January and trailed buy and hold by $436.67 for the quarter.](docs/dashboard.png)](https://lucabugeag.github.io/PaperArena/?strategy=momentum1&date=2017-01-05&from=github)

[View the mobile calendar](docs/mobile.png) · [Price source and reproduction steps](paperarena/examples/q1-2017/SOURCE.md)

We selected a profitable example to illustrate the dashboard. The prices are historical. The trades are simulated. This example uses AAPL, AMZN, GOOGL and MSFT from January 3 through March 31, 2017. It was selected with hindsight and cannot establish future performance.

| Strategy | Ending balance | Fees | Net profit | Difference vs. holding |
| --- | ---: | ---: | ---: | ---: |
| Buy and hold | $11,247.06 | $8 | +$1,247.06 | — |
| One-day momentum | $10,810.39 | $122 | +$810.39 | −$436.67 |
| Five-close average | $10,546.62 | $58 | +$546.62 | −$700.44 |
| Ten-close breakout | $10,538.89 | $18 | +$538.89 | −$708.17 |

Momentum paid $114 more in fees than buy and hold. The remaining $322.67 of the gap came from differences in gross trading results. Rerunning with zero fees changes which shares fit in the account. In that run the gap is $304.64. All balances include the cost of selling remaining positions at the final close.

## Quick start

Download and extract the source or clone this repository. Open a terminal in the folder containing `pyproject.toml`. The simulator uses only the Python standard library, so you can run it straight from that folder.

**Windows**

```powershell
py -3 -m paperarena demo --historical --open
py -3 -m paperarena verify paperarena-demo
```

**macOS or Linux**

```sh
python3 -m paperarena demo --historical --open
python3 -m paperarena verify paperarena-demo
```

Open `paperarena-demo/dashboard.html` directly if the browser did not open. It contains the same historical example as the online demo and works offline.

A successful check prints `RESULT: VERIFIED`. It means a replay reproduced the saved numbers. It cannot establish that the source prices are accurate or that a strategy will be profitable.

Use a new folder for each run. Omit `--historical` for the synthetic exercise, for example `python3 -m paperarena demo --out paperarena-demo-synthetic`. On Windows, substitute `py -3` for `python3`.

## Use your own prices

After [installing the CLI](docs/testing.md#install-the-cli), put one UTF-8 file per stock in a separate `prices` folder. Name each file by symbol, such as `AAPL.csv`. Include at least 11 sessions before the scoring period and the same dates for every stock.

```sh
mkdir runs
paperarena portfolio --prices prices --start 2017-01-03 --end 2017-03-31 --out runs --name first --open
paperarena verify runs/first
paperarena portfolio --list runs
```

Change the dates to match your files. See [CSV requirements, fees and order timing](docs/simulator.md). Each run includes copies of prices and trading records. Keep personal data and results outside the checkout.

## Preview with Docker

From the source folder, build the historical example and serve the dashboard locally.

```sh
docker build -t paperarena-preview .
docker run --rm --read-only -p 127.0.0.1:8080:8080 paperarena-preview
```

Open [the local preview](http://127.0.0.1:8080/) on the same computer. Stop it with Ctrl+C. Only the generated dashboard is served. It contains the example’s prices and simulated positions.

## License and data

Copyright © 2026 Luca. PaperArena code and documentation use the [MIT License](LICENSE). Keep the copyright and permission notice with copies or substantial portions of the software.

The four historical CSVs are an extract of [Cam Nugent’s S&P 500 stock data](https://www.kaggle.com/datasets/camnugent/sandp500), listed under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). [Source details and checksums](paperarena/examples/q1-2017/SOURCE.md) accompany the files.

# How PaperArena simulates trades

[Quick start](../README.md#quick-start) · [Install the CLI](testing.md#install-the-cli) · [Historical data](../paperarena/examples/q1-2017/SOURCE.md)

## Accounts and trading rules

Each strategy has **a separate $10,000 cash account**. All stocks within a strategy draw on that one account. A purchase of Amazon can leave too little cash for Microsoft in that account. It cannot change another strategy’s cash.

The four `arena-1` rules set a target of long or flat. Long means the strategy wants to own shares. Flat means it wants to hold none. The 11 sessions before the scoring period supply the history for the first decision. They do not change cash.

| Strategy | Rule |
| --- | --- |
| Buy and hold (`buy_and_hold`) | Request shares at the first scored open. Retry while completely unfilled, then hold until the final sale. |
| One-day momentum (`momentum1`) | Go long when the latest close exceeds the preceding close. Otherwise go flat. |
| Five-close average (`sma5`) | Go long when the latest close exceeds the average of the last five closes, including itself. Otherwise go flat. |
| Ten-close breakout (`breakout10`) | Go long above the highest of the previous ten closes. Go flat below their lowest. Keep the previous target on a tie or inside the range. |

### How an order fills

1. Compute targets using completed closes. At the following open, sell all shares of stocks whose targets went flat.
2. Use the available balance, including sale proceeds, to buy shares of unheld stocks with long targets. Allocate one share per symbol in repeated alphabetical passes, skipping shares the account cannot afford. The first share of each order must also cover its $1 fee.
3. Stop when a full pass adds no shares. Each stock can receive at most ten whole shares. A partial fill stays at that quantity until exit. Alphabetical order can favor earlier symbols.
4. At the final scored close, sell all remaining shares, including any bought that morning. Each filled buy or sell costs $1. Unfilled requests cost nothing.

**Example from the historical demo.** On January 3, 2017, buy and hold requested ten shares of each stock. It received 8 AAPL, 6 AMZN, 5 GOOGL and 8 MSFT. The shares cost $9,979.34. Four entry fees left $16.66 in cash. Open `requests.csv` to see the shortfalls and `fills.csv` to check the balances.

## Interpreting results

- **Net profit** is ending cash minus starting cash after the final sale. Fees are already deducted. Subtracting them again understates the result.
- **Difference vs. holding** is the strategy’s net profit minus buy and hold’s net profit on those same prices. The benchmark uses identical cash, fees, limits and allocation order. It can hold idle cash.
- **Closing drawdown** measures the decline from an earlier equity peak using closes. Intraday losses may be larger.
- The simulator uses each supplied open and close as given. It adds no spread, slippage, taxes, interest, dividends or split adjustments. Review corporate actions and the adjustment convention of your input data. There is no short selling, leverage or live order routing.

## Importing prices

The portfolio command reads every CSV directly inside the prices folder. Use a different folder for each group of stocks. Copy the [example CSVs](../paperarena/examples/q1-2017) to a folder named `prices` to try these commands.

```csv
Date,Open,Close
2016-12-15,115.38,115.82
2016-12-16,116.47,115.97
2016-12-19,115.8,116.64
```

This excerpt from AAPL illustrates the format. Each `SYMBOL.csv` must use UTF-8, with columns named `Date`, `Open` and `Close`. Dates must be unique and ascending. Use plain positive decimal prices without quotes, commas, exponents or currency signs. Do not use blank rows between sessions.

Supply both scoring dates and 11 preceding sessions in every file. Session dates must agree across symbols. A session absent from all files can go unnoticed. To catch that case, pass `--calendar sessions.csv` with a `Date` column listing all expected sessions, including warm-up. Keep the calendar outside the prices folder. Add `--synthetic` for invented data.

Create `runs` once, outside the input folder. Give each run a new name.

```sh
paperarena portfolio --prices prices --start 2017-01-03 --end 2017-03-31 --out runs --name first --open
paperarena verify runs/first
```

## Inspecting a saved run

| File | What it shows |
| --- | --- |
| `panel/` | Selected price rows, the input list and a receipt with source hashes for a run made from CSVs |
| `summary.csv` | Net profit, fees, turnover, drawdown and the comparison with holding |
| `days.csv` and `positions.csv` | Cash, daily equity and holdings. On the last day, use `closing_equity` to include final sales and fees. |
| `requests.csv` and `fills.csv` | Requested quantities, allocations, executed orders, prices and fees |
| `shared-portfolio.json` and `report.md` | Full ledger and readable summary |
| `dashboard.html` | Calendar, standings, stock contributions, decision trail and replay |

`paperarena verify RUN_DIR` replays the panel, compares all seven ledger and report files byte for byte and checks the accounting values embedded in the dashboard. It does not authenticate the HTML, JavaScript, page styling or source labels. Only open HTML from a trusted source.

Exit codes are 0 for a full match, 1 for a difference, 2 for unusable input, 3 for a partial check of an older dashboard and 4 for a mismatched panel. A run made with `--panel` needs the original panel. Add `--panel PATH/inputs.json` when verifying it.

## Other ways to compare

- `paperarena arena --csv prices/AAPL.csv --symbol AAPL --holdout-start 2017-01-03 --cash 2000 --cap 10 --fee 1` runs one stock with configurable capital, cap and fee.
- `python -m paperarena.saved_compare runs/first runs/second` shows two saved portfolios side by side and reports whether the selected prices match.
- `paperarena walkthrough all` demonstrates shared cash, two assets, limited order depth and recovery from a saved order stream.

### Plan independent single-stock tests

For a new study, choose the question, stocks, dates and rule before looking at the prices. Save the printed digest separately. The example below demonstrates the process using already-known prices. The `prices` folder must contain exactly the four listed symbols. Start with an existing `runs` directory and unused output names.

```sh
python -m paperarena.plan new --symbols AAPL AMZN GOOGL MSFT --start 2017-01-03 --end 2017-03-31 --candidate momentum1 --question "Did momentum beat holding after fees?" --out runs/study.json
paperarena prepare prices --plan runs/study.json --out runs/panel
python -m paperarena.panel runs/panel/inputs.json --out runs/matches
python -m paperarena.plan check runs/study.json --digest YOUR_SAVED_DIGEST --panel runs/panel/inputs.json --run runs/matches
```

Replace `YOUR_SAVED_DIGEST` with the value you kept. This checks consistency with the saved plan. It supplies no independent timestamp. Each stock gets a separate account in this experiment, so the mean result can differ from the shared portfolio.

## Strategy builder

**Build a strategy** opens an exploratory comparison using the saved run's price data. It creates two temporary accounts and leaves the four saved strategies and verification files unchanged. Both start with the chosen cash ($1 to $1,000,000) and pay the same fee ($0 to $100) on each filled order, including final sales. Inputs accept up to two decimal places. Prices retain the precision in the run.

Each stock starts out of the market. Choose one entry rule and one exit rule. Entry applies while the target is cash, exit while the target is shares. The last completed close sets the target for the next open. Eleven complete warm-up closes per stock are required.

| Signal | Condition at the close |
| --- | --- |
| Gains more than / Falls at least | Compare against the close 1 to 10 sessions earlier. A gain must exceed the threshold. A decline can equal it. A zero decline threshold includes a flat close. |
| Above / At or below average | Compare with the simple average of the last 2 to 10 closes, including this one. |
| New closing high / low | Beat every one of the prior 1 to 10 closes in the selected direction. A tie does not count. |

Buy and hold targets shares in all stocks from the first open. Both accounts sell before buying. Whole shares are allocated one per stock per pass in symbol order, up to the saved share cap. An unfilled target can retry at the next open. A partial position is held at that size until sold. All remaining shares are sold on the last close.

**What if trading fees were zero?** reruns both accounts with the same prices, rules and starting cash. Each gap is your strategy's net profit minus buy and hold's net profit. The change in that gap equals the difference in fees paid (yours minus buy and hold's) plus the effect of changed orders. A positive change favors your strategy. A missing purchase counts as zero shares. With a $1 fee in the historical momentum example, removing fees improves the gap by $132.03. Of that, $114 comes from fees and $18.03 from different trades.

The chart shows equity less starting cash at each close, including fees paid so far. The final gap is the strategy's ending cash minus buy and hold's ending cash. Maximum drawdown is the largest percentage decline from a previous peak in closing equity, including starting cash. No spreads, slippage, taxes, dividends or interest are modeled.

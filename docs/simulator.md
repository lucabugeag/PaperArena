# How the simulator works

## Comparing four accounts

The `arena-1` rules set a long or flat target at the close of a session. Eleven warm-up closes supply the history for the first scored open. Warm-up sessions do not affect cash.

| Rule | Hold shares when… |
| --- | --- |
| `buy_and_hold` | The market opens for the first scored session. Keep requesting an entry if unfilled. Hold until final liquidation. |
| `momentum1` | The latest close exceeds the previous close. Ties go flat. |
| `sma5` | The latest close exceeds the average of the latest five closes, including itself. Ties go flat. |
| `breakout10` | A close above the preceding ten closes switches the target to long. A close below their minimum switches to flat. Otherwise the target stays unchanged. |

The `shared-cash-1` portfolio engine first sells positions whose targets went flat. It then allocates one share at a time in repeated symbol order, charging the first share of each order its $1 fee. It skips unaffordable shares and stops when a full pass adds nothing. A partial position stays at its filled quantity until exit. Alphabetical order can favor an earlier symbol when cash runs low.

At the final scored close the engine sells all remaining positions and charges the exit fees. For example, buying two shares at $100 and selling both at $103 earns $6 before fees and $4 after two $1 orders. Net minus benchmark subtracts the benchmark's own net result. Closing drawdown measures declines from earlier equity peaks and can miss larger intraday moves.

## From prices to a verified run

1. `prepare.py` validates the date alignment and creates `panel/inputs.json`, selected CSV rows and a preparation receipt.
2. `arena.py` computes targets. `shared_portfolio.py` allocates shared cash and produces the account records. `core.py` and `money.py` supply order and accounting primitives.
3. `portfolio_run.py` writes the records and embeds the dashboard data, JavaScript and CSS in a single HTML file.
4. `portfolio_verify.py` replays all four strategies. It compares seven files byte for byte and compares the dashboard's embedded accounting values. The page's presentation and JavaScript are outside that check. Only open HTML from a trusted source.

| File | What to inspect |
| --- | --- |
| `summary.csv` | Overall return in dollars, costs, turnover, drawdown and difference from holding |
| `days.csv` and `positions.csv` | Cash, daily equity and holdings |
| `requests.csv` and `fills.csv` | Unfilled requests, allocations and execution prices |
| `shared-portfolio.json` and `report.md` | Full ledger and readable summary |
| `dashboard.html` | Calendar, standings, contributions, decision trail and replay |

`paperarena verify RUN_DIR` returns 0 for a full match, 1 for a difference, 2 for an unusable run or input, 3 for an incomplete check of an older dashboard and 4 for mismatched inputs. With a prebuilt panel, add `--panel PATH/inputs.json` and retain the original panel.

## Choose the right comparison

- `paperarena portfolio` compares strategies competing for capital across several stocks.
- `paperarena arena --csv ALFA.csv --holdout-start 2031-03-03 --cash 2000 --cap 10 --fee 1` runs one stock with configurable cash, cap and fee.
- `python -m paperarena.saved_compare runs/first runs/second` sets two portfolios side by side. It reports whether the selected prices match.
- `paperarena walkthrough all` demonstrates shared cash, two assets, limited depth and recovery from a saved order stream.

For independent single-stock matches, record a question, candidate, symbols and dates before examining the prices. Keep the printed digest separately. The commands below assume matching local price files for both symbols.

```sh
python -m paperarena.plan new --symbols ALFA BRIX --start 2031-03-03 --end 2031-04-30 --candidate momentum1 --question "Did momentum beat holding after fees?" --out study.json
paperarena prepare prices --plan study.json --out panel
python -m paperarena.panel panel/inputs.json --out matches
python -m paperarena.plan check study.json --digest YOUR_SAVED_DIGEST --panel panel/inputs.json --run matches
```

Replace `YOUR_SAVED_DIGEST` with the value you retained. This checks consistency with the plan. It supplies no independent timestamp. These matches have separate balances per stock, so their mean differs from a shared portfolio.

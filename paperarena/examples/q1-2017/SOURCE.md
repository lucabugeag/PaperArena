# Historical price sample

The historical demo uses 292 daily records from [Cam Nugent’s S&P 500 stock data](https://www.kaggle.com/datasets/camnugent/sandp500) on Kaggle. The publisher lists the dataset under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). That dedication applies to the price data separately from the MIT license for PaperArena.

## What was selected

The example uses four familiar US technology stocks and the first quarter of 2017, the first quarter of the last complete calendar year in this dataset. We chose a profitable example to illustrate the dashboard. This selection was made with historical data available. It does not measure expected returns or represent the S&P 500.

- Each symbol has 73 rows. The 11 sessions from December 15 through December 30, 2016 supply the warm-up closes. Scoring covers 62 sessions from January 3 through March 31, 2017.
- The files contain the dataset’s USD open and close values at their supplied precision. PaperArena adds no dividend credits or split adjustments. Modern feeds can show different prices after adjustments.
- All fills and P&L figures are simulated. Only the prices come from the dataset.

## Reproduce the inputs

Download the dataset from the link above and extract `all_stocks_5yr.csv`. Its SHA-256 digest for this example is `6aea253cd19de60b568143991aaf1fa482456565c389205658d236e595e716cf`.

The following Python script reads only that file. It writes to a new directory, with one CSV per symbol. Compare the resulting hashes with the table below. No external package is required.

```python
import csv
import hashlib
from pathlib import Path

out = Path("q1-reproduction")
out.mkdir()
symbols = ("AAPL", "AMZN", "GOOGL", "MSFT")
rows = {symbol: [] for symbol in symbols}
with open("all_stocks_5yr.csv", encoding="utf-8", newline="") as source:
    for row in csv.DictReader(source):
        symbol = row["Name"]
        if symbol in rows and "2016-12-15" <= row["date"] <= "2017-03-31":
            rows[symbol].append((row["date"], row["open"], row["close"]))

for symbol, records in rows.items():
    assert len(records) == 73
    path = out / f"{symbol}.csv"
    with path.open("w", encoding="utf-8", newline="") as target:
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(["Date", "Open", "Close"])
        writer.writerows(records)
    print(path.name, hashlib.sha256(path.read_bytes()).hexdigest())
```

| File | SHA-256 of the UTF-8 CSV with LF line endings |
| --- | --- |
| [AAPL.csv](AAPL.csv) | `a843559ca359e16a5fc050ae5c65949f68c772e39f5969a034e45a3edd4bd68f` |
| [AMZN.csv](AMZN.csv) | `03255977b15eb8ea7f974bc4dca664951e56b559b3c86a03a459226596d20d38` |
| [GOOGL.csv](GOOGL.csv) | `5a72d085dd06b60b6d9d4afc4f4790a1be70cf647ba3078776bfbf569aac770a` |
| [MSFT.csv](MSFT.csv) | `d0b7cd3b18de050b96d0d1ae7b9229480dbe30ee4f244412f680b7e1888c73c0` |

Run `paperarena demo --historical --open` to replay the packaged copy offline.

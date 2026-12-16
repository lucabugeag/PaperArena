# Installation and release checks

## Install the CLI

Python 3.11 or later is required. The [quick start](../README.md#quick-start) works without installation. For the `paperarena` command, start in the extracted project folder and use a virtual environment.

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
```

If script execution is restricted, skip activation and run `.\.venv\Scripts\python.exe -m pip install .`, then use `.\.venv\Scripts\paperarena.exe` for the CLI.

**macOS or Linux**

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

Building from source may download setuptools. With a copy of the wheel, substitute `python -m pip install --no-index --no-deps paperarena-1.0.0rc2-py3-none-any.whl` for the installation step. The installed simulator has no third-party runtime dependencies.

## Verify a new installation

Run the following from an empty working folder with the environment active. The historical demo includes four short [public price series](../paperarena/examples/q1-2017/SOURCE.md). The default demo uses invented prices and separate symbols.

```sh
paperarena --version
paperarena demo --historical --out runs/history
paperarena verify runs/history
paperarena demo --out runs/synthetic
paperarena verify runs/synthetic
```

Both verification commands should print `RESULT: VERIFIED`. Existing run folders are never reused. These ending balances include fees and the final sale.

| Strategy | Historical Q1 2017 | Synthetic exercise |
| --- | ---: | ---: |
| Buy and hold | $11,247.06 | $9,944.25 |
| One-day momentum | $10,810.39 | $10,313.68 |
| Five-close average | $10,546.62 | $11,064.94 |
| Ten-close breakout | $10,538.89 | $9,578.99 |

## Test the wheel

From a fresh checkout with an active, disposable environment and an empty `dist` directory, run

```sh
python -m pip wheel --no-deps --wheel-dir dist .
python -m pip install --no-index --no-deps --force-reinstall dist/paperarena-1.0.0rc2-py3-none-any.whl
python -I tools/check_install.py
```

The checker verifies the installed import path and package version, exercises the CLI and runs the suite in a temporary directory containing only a copy of the tests. The tests cover both demos. For a quicker source-only check, run `python -m unittest discover -s tests -t .` from the checkout. Platforms without permission to create symbolic links skip two tests.

## Check the container on Linux

With Docker Engine, Buildx and Python installed, run

```sh
docker build -t paperarena-preview .
python3 tools/check_docker.py paperarena-preview
```

The checker tests the build exclusions using dummy files, starts the historical preview on an unused loopback port and waits up to 20 seconds for startup. It checks that the process runs as a non-root user with a read-only filesystem, compares the served HTML to the image and checks that ledger and input paths are absent. It removes the test container and leaves the image available.

## GitHub Pages demo

The [public demo](https://lucabugeag.github.io/PaperArena/) starts with the same Q1 2017 simulation as `python -m paperarena demo --historical`. On the main repository’s `main` branch, a push or manual run of [Offline simulator](../.github/workflows/ci.yml) generates and verifies the historical run. [The Pages build](../tools/build_pages.py) adds sharing metadata, a GitHub link, small-screen styles and usage counts to a separate copy. Only `index.html` and `social-preview.png` go into the Pages artifact. The page embeds the public example prices and simulated trades.

The deployment waits for all wheel tests and the Docker check. Pull requests and forks do not publish. To check a deployment, open the demo signed out, compare January 5 with the README and open [session replay](https://lucabugeag.github.io/PaperArena/?view=replay). Advance one day and confirm that buy and hold made four purchases.

### Strategy builder checks

Run `node --test tools/pages/builder.test.cjs` from the checkout with Python on PATH. It builds fresh synthetic and historical demos and checks every preset and buy and hold against the Python balances, fills, drawdown and fees. The tests also cover next-open timing, shared cash, an exact threshold, mixed signals and invalid inputs.

In the historical demo, open **Build a strategy** and check the default gap of $436.67 behind buy and hold. Set the order fee to zero and run again. The gap should narrow to $304.64. Check the January 9 MSFT buy in **Inspect filled orders**. With zero fees momentum buys three shares, up from two at $1 per order. Reload the hosted test link to check that its settings survive. Rule parameters are kept in the URL fragment and omitted from analytics.

### Demo privacy

The Python package, saved dashboards and Docker preview contain no analytics. Only the official GitHub Pages demo sends [GoatCounter](https://www.goatcounter.com/help/privacy) a page count and a small set of fixed event names. The demo sets no cookies, uses no browser storage for analytics and loads no third-party scripts. Enable Global Privacy Control or Do Not Track to prevent these requests. The demo also works when analytics is blocked.

- A visit counts under `/PaperArena/`. Actions count at most once per page load for opening standings, changing strategy, comparing with buy and hold, opening replay, stepping through replay and following the GitHub link.
- `open-builder` counts a builder page opening. `run-comparison` counts the first successful **Run comparison** submission on that page. Initial results, link restoration, resets and invalid submissions do not count as runs. These counts cannot identify distinct people. No rule settings, cash, fees or results are sent.
- Links can include `?from=github`, `?from=reddit`, `?from=hn`, `?from=linkedin` or `?from=discord`. Only the matching fixed label counts. These counts estimate which campaign links people used. **Copy test link** leaves out the campaign label. Other values, actual referring URLs, dates, symbols and strategy choices are never included in analytics requests.
- Like any web request, the connection exposes an IP address and browser headers to the receiving service. GoatCounter uses them in memory for up to eight hours to estimate visits. Individual page records, referrers, location, browser, screen size and language collection are disabled. [GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages#data-collection) separately handles hosting requests.

Run `node --test tools/pages/analytics.test.cjs` to check [the counting code](../tools/pages/analytics.js) with simulated requests. Node is only needed for these web tests.

## Before tagging a release

- Confirm that the [workflow](../.github/workflows/ci.yml) passes on Linux and Windows and that the Docker job passes. Compare the installed version with the intended tag.
- Reproduce the screenshots with `paperarena demo --historical --open`. Check the selected month against the full study period, and trace a partial allocation to its fees.
- Check the source and wheel file lists, license and data credits. Keep customer inputs, personal studies, account details, keys and generated runs outside the repository. Add any new public build input to `.dockerignore` explicitly.
- Keep read-only regression cases separately. Investigate the first difference in a replay before updating an expected result. Hand-calculated examples provide an independent check when two replays agree on the same mistake.
- Keep existing rule IDs stable. For a new rule, test equality, insufficient history, a next-open gap, an unaffordable order, the final sale and whether changing later prices can affect earlier decisions. Give a changed ruleset a new version.

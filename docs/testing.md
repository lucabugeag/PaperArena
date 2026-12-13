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

The [public demo](https://lucabugeag.github.io/PaperArena/) uses the same self-contained HTML as `python -m paperarena demo --historical`. On the main repository’s `main` branch, a push or manual run of [Offline simulator](../.github/workflows/ci.yml) generates and verifies the Q1 2017 replay. Only the generated dashboard goes into the Pages artifact as `index.html`. The page embeds the public example prices and simulated trades.

The deployment waits for all wheel tests and the Docker check. Pull requests and forks do not publish. To check a deployment, open the demo signed out, compare January 5 with the README and open [session replay](https://lucabugeag.github.io/PaperArena/?view=replay). Advance one day and confirm that buy and hold made four purchases.

## Before tagging a release

- Confirm that the [workflow](../.github/workflows/ci.yml) passes on Linux and Windows and that the Docker job passes. Compare the installed version with the intended tag.
- Reproduce the screenshots with `paperarena demo --historical --open`. Check the selected month against the full study period, and trace a partial allocation to its fees.
- Check the source and wheel file lists, license and data credits. Keep customer inputs, personal studies, account details, keys and generated runs outside the repository. Add any new public build input to `.dockerignore` explicitly.
- Keep read-only regression cases separately. Investigate the first difference in a replay before updating an expected result. Hand-calculated examples provide an independent check when two replays agree on the same mistake.
- Keep existing rule IDs stable. For a new rule, test equality, insufficient history, a next-open gap, an unaffordable order, the final sale and whether changing later prices can affect earlier decisions. Give a changed ruleset a new version.

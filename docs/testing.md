# Testing PaperArena

From a source checkout, use a disposable virtual environment to build and install the wheel. The build step can download setuptools. Installation and simulation can run offline.

```sh
python -m pip wheel --no-deps --wheel-dir dist .
python -m pip install --no-index --no-deps --pre --force-reinstall --find-links dist paperarena
python -I tools/check_install.py
```

The checker confirms that Python imports the installed distribution, verifies its version, runs the console demo, replays the saved output and executes the test suite in a temporary directory containing only a copy of the tests. For a faster development loop, use `python -m unittest discover -s tests -t .` from the checkout.

## What to examine before a release

- Confirm the demo balances in the README and trace at least one filled order and one partial allocation. Inspect both calendar months on desktop and mobile.
- Test invalid files, fees, ordering, shared cash, liquidation, restart recovery and changed reports. The tests use invented prices. A platform that cannot create symbolic links skips the two corresponding checks.
- Keep a separate, read-only collection of reference runs. Replay them before accepting a change to accounting or execution. Investigate changed fills before updating expected results. Keep historical inputs, strategy experiments, credentials and real reports outside the distribution.
- Review the source archive and wheel file lists. Compare their checksums to the release manifest. Never ship the development checkout or its Git history.
- The CI workflow exercises the installed wheel on Linux and Windows. Its container job checks Docker's file selection with dummy files and tests a read-only, non-root preview on loopback.

## Changing a rule

Keep the published rule IDs stable. For a new rule, start with an invented sequence whose expected target can be calculated by hand. Cover equality, insufficient history, a next-open gap, an unaffordable entry and the final sale. Verify that changing later prices cannot change earlier decisions. Give a changed ruleset a new version before comparing it with older reports.

A regression test can establish that two runs agree, even when both contain the same mistake. Use hand-calculated examples as a separate check. Evaluate trading performance on independently reserved data and include losing periods and costs.

## Check the container on Linux

With Docker Engine, Buildx and Python installed, run

```sh
docker build -t paperarena-preview .
python3 tools/check_docker.py paperarena-preview
```

The checker tests the build exclusions in a temporary folder, then starts the preview on an unused loopback port. It waits up to 20 seconds for startup, compares the served page with the image, checks that the input and ledger URLs are absent and removes the test container. The image remains available for local use. Add any new public module to `.dockerignore` explicitly.

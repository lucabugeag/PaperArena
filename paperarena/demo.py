"""Run the bundled prices through the normal portfolio and verification paths."""
from pathlib import Path
import sys

from . import portfolio_run, portfolio_verify


HISTORICAL_NOTE = (
    "Historical prices from Cam Nugent’s S&P 500 stock data (Kaggle, CC0). "
    "Q1 2017 was chosen as a profitable illustration. These are simulated trades. "
    "Each account starts with $10,000 and pays $1 per filled order."
)


def create(output: str, open_browser: bool = False, *, historical: bool = False) -> int:
    destination = Path(output).expanduser().absolute()
    if not destination.name or destination.exists() or destination.is_symlink():
        raise ValueError("choose a new output folder. Existing runs are never overwritten.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    examples = Path(__file__).resolve().parent / "examples"
    prices = examples / ("q1-2017" if historical else "demo")
    start, end = ("2017-01-03", "2017-03-31") if historical else ("2031-03-03", "2031-04-30")
    try:
        folder = portfolio_run.run_folder(
            str(prices), start, end, str(destination.parent),
            synthetic=not historical, name=destination.name,
            historical_note=HISTORICAL_NOTE if historical else None,
        )
    except portfolio_run.RunProblem as exc:
        raise ValueError(str(exc)) from exc

    result = portfolio_verify.verify(folder)
    if result["code"]:
        print("Demo saved but verification failed. Inspect it with paperarena verify", folder, file=sys.stderr)
        return result["code"]
    label = "Historical prices, Q1 2017" if historical else "Synthetic prices"
    print(f"PaperArena | {label} | $10,000 per strategy")
    for line in portfolio_run.summary_lines(folder):
        print(line)
    print("Replay verified. Dashboard:", Path(folder) / portfolio_run.DASHBOARD)
    if open_browser:
        try:
            portfolio_run.open_dashboard(folder)
        except OSError as exc:
            print("Run saved. Open the dashboard manually.", exc, file=sys.stderr)
    return 0

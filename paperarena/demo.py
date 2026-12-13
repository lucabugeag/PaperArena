"""Run the bundled fictitious prices through the normal portfolio and verification paths."""
from pathlib import Path
import sys

from . import portfolio_run, portfolio_verify


def create(output: str, open_browser: bool = False) -> int:
    destination = Path(output).expanduser().absolute()
    if not destination.name or destination.exists() or destination.is_symlink():
        raise ValueError("choose a new output folder. Existing runs are never overwritten.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    prices = Path(__file__).resolve().parent / "examples" / "demo"
    try:
        folder = portfolio_run.run_folder(
            str(prices), "2031-03-03", "2031-04-30", str(destination.parent),
            synthetic=True, name=destination.name,
        )
    except portfolio_run.RunProblem as exc:
        raise ValueError(str(exc)) from exc

    result = portfolio_verify.verify(folder)
    if result["code"]:
        print("Demo saved but verification failed. Inspect it with paperarena verify", folder, file=sys.stderr)
        return result["code"]
    print("PaperArena | Synthetic prices | $10,000 per strategy")
    for line in portfolio_run.summary_lines(folder):
        print(line)
    print("Replay verified. Dashboard:", Path(folder) / portfolio_run.DASHBOARD)
    if open_browser:
        try:
            portfolio_run.open_dashboard(folder)
        except OSError as exc:
            print("Run saved. Open the dashboard manually.", exc, file=sys.stderr)
    return 0

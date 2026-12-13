"""Smoke-test an installed wheel outside the checkout, then run the suite there."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile


def check():
    root = Path(__file__).resolve().parents[1]
    cli = Path(sysconfig.get_path("scripts")) / ("paperarena.exe" if os.name == "nt" else "paperarena")
    if not cli.is_file():
        raise SystemExit("Install the wheel into a fresh virtual environment first.")
    with tempfile.TemporaryDirectory(prefix="paperarena-test-") as folder:
        work = Path(folder)
        # Only tests are copied. An accidental import from the checkout must fail.
        shutil.copytree(root / "tests", work / "tests", ignore=shutil.ignore_patterns("__pycache__"))
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONHOME", "PYTHONPATH")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        def run(*args):
            subprocess.run(args, cwd=work, env=env, check=True)

        run(sys.executable, "-I", "-c",
            "from pathlib import Path; import paperarena, sysconfig, importlib.metadata as m; "
            "p = Path(paperarena.__file__).resolve(); print('Testing', p, flush=True); "
            "assert p.is_relative_to(Path(sysconfig.get_path('purelib')).resolve()); "
            "assert m.version('paperarena') == paperarena.__version__")
        run(cli, "--version")
        run(cli, "demo")
        run(cli, "verify", "paperarena-demo")
        run(sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-q")


if __name__ == "__main__":
    check()

"""Exercise installed command handlers against temporary folders."""
import io
import os
from contextlib import redirect_stderr, redirect_stdout


def invoke(main, args, cwd):
    """Return exit code and both text streams, including argparse help and errors."""
    out, err = io.StringIO(), io.StringIO()
    previous = os.getcwd()
    try:
        os.chdir(cwd)
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(args))
            except SystemExit as exc:
                code = exc.code
    finally:
        os.chdir(previous)
    return code, out.getvalue(), err.getvalue()

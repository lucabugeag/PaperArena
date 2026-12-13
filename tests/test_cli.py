"""The documented commands run and print the verified headline numbers."""
import contextlib
import io
import unittest

from paperarena.cli import main


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(list(argv))
    return code, out.getvalue()


class Cli(unittest.TestCase):
    def test_walkthrough_all(self):
        code, out = run("walkthrough", "all")
        self.assertEqual(code, 0)
        for needle in ("final equity 911.30", "equity 998.60, P&L -1.40", "cash 98.40 | owned 2 | pending 2",
                       "restart from disk again: seq 215, cash 559.00, owned 2"):
            self.assertIn(needle, out)

    def test_drawdown_and_size(self):
        self.assertIn("drawdown 27 = 5.09%", run("drawdown", "500", "530", "506", "522", "503", "531")[1])
        self.assertIn("shares 57", run("size", "--cash", "5000", "--budget", "48", "--entry", "40.00",
                                       "--stop", "39.20", "--fee", "1")[1])


if __name__ == "__main__":
    unittest.main()

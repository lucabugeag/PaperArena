"""User-facing flows run with the installed package and synthetic data alone."""
import csv
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from paperarena import __version__, cli, panel, plan
from paperarena.demo import __file__ as demo_file
from tests.commands import invoke


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name).resolve()
        self.run_dir = self.work / "paperarena-demo"

    def command(self, *args, handler=cli.main, expected=0):
        code, out, err = invoke(handler, args, self.work)
        self.assertEqual(code, expected, (out, err))
        return out + err

    def test_demo_reconciles_after_fees(self):
        self.assertIn(__version__, self.command("--version"))
        with patch("webbrowser.open") as browser:
            self.command("demo")
            browser.assert_not_called()
        with (self.run_dir / "summary.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(
            [(r["strategy"], r["net"], r["fees"]) for r in rows],
            [("buy_and_hold", "-55.75", "8"), ("momentum1", "313.68", "78"),
             ("sma5", "1064.94", "26"), ("breakout10", "-421.01", "20")],
        )
        for row in rows:
            net = Decimal(row["gross_price_pnl"]) - Decimal(row["fees"])
            self.assertEqual(Decimal(row["ending_cash"]), Decimal("10000") + net)
            self.assertEqual(Decimal(row["net_minus_benchmark"]), net - Decimal(rows[0]["net"]))
        html = (self.run_dir / "dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn(str(self.work), html)
        self.assertNotIn(str(Path(demo_file).parent), html)
        self.assertIn("VERIFIED", self.command("verify", str(self.run_dir)))

    def test_preserve_modified_ledger_and_refuse_reuse(self):
        self.command("demo")
        ledger = self.run_dir / "summary.csv"
        altered = ledger.read_bytes().replace(b"313.68", b"313.69")
        self.assertNotEqual(ledger.read_bytes(), altered)
        ledger.write_bytes(altered)
        self.assertIn("summary.csv", self.command("verify", str(self.run_dir), expected=1))
        self.command("demo", expected=1)
        self.assertEqual(ledger.read_bytes(), altered)

    def test_open_only_when_requested(self):
        with patch("webbrowser.open", return_value=True) as browser:
            self.command("demo", "--out", "nested/example", "--open")
            browser.assert_called_once_with((self.work / "nested/example/dashboard.html").as_uri())

    def test_example_and_list(self):
        self.command("portfolio", "--example", "--out", ".", "--name", "tiny")
        self.assertIn("tiny", self.command("portfolio", "--list", "."))
        self.command("verify", "tiny", "--panel", str(Path(demo_file).parent /
                     "examples/shared-portfolio/two-stock/inputs.json"))

    def test_planned_independent_matches(self):
        self.command("new", "--symbols", "ALFA", "BRIX", "COVE", "DUNE",
                     "--start", "2031-03-03", "--end", "2031-04-30",
                     "--candidate", "momentum1", "--question", "Did momentum beat holding?",
                     "--out", "study.json", handler=plan.main)
        prices = Path(demo_file).parent / "examples/demo"
        self.command("prepare", str(prices), "--plan", "study.json", "--synthetic", "--out", "panel")
        self.command("panel/inputs.json", "--out", "matches", handler=panel.main)
        self.command("check", "study.json", "--digest-file", "study.json.sha256",
                     "--panel", "panel/inputs.json", "--run", "matches", handler=plan.main)
        self.command("check", "study.json", "--digest", "0" * 64,
                     "--panel", "panel/inputs.json", "--run", "matches", handler=plan.main, expected=1)

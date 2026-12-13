"""Shared-cash comparison with hand-calculated balances."""
import hashlib
import json
import os
import random
import shutil
import tempfile
import unittest
from decimal import Decimal as Dec

import paperarena
from paperarena import arena
from paperarena import shared_portfolio as sp

PACKAGE_DIR = os.path.dirname(paperarena.__file__)
EXAMPLE = os.path.join(PACKAGE_DIR, "examples", "shared-portfolio", "two-stock", "inputs.json")
DATES = ["2001-%02d-%02d" % (m, d) for m in (1, 2, 3) for d in range(1, 29)]


def tape(warm_closes, scored):
    """11 warm-up closes, then (open, close) pairs."""
    assert len(warm_closes) == 11
    rows = [(c, c) for c in warm_closes] + list(scored)
    return [(DATES[i], Dec(str(o)), Dec(str(c))) for i, (o, c) in enumerate(rows)]


def flat_then(level, last, scored):
    return tape([level] * 10 + [last], scored)


def run(tapes, **kw):
    return sp.build(sp.run_portfolio(tapes, DATES[11], **kw))


def fills(doc, sid):
    return [(f["date"], f["session"], f["side"], f["symbol"], f["qty"], f["price"], f["cash_after"])
            for f in doc["strategies"][sid]["fills"]]


def write_panel(folder, tapes, order=None, name="inputs.json"):
    os.makedirs(os.path.join(folder, "tapes"), exist_ok=True)
    matches = []
    for s in (order or sorted(tapes)):
        text = "Date,Open,Close\n" + "".join("%s,%s,%s\n" % r for r in tapes[s])
        data = text.encode("ascii")
        with open(os.path.join(folder, "tapes", s + ".csv"), "wb") as f:
            f.write(data)
        matches.append({"id": s, "symbol": s, "holdout_start": DATES[11], "csv": "tapes/%s.csv" % s,
                        "sha256": hashlib.sha256(data).hexdigest()})
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"description": "test", "matches": matches}, f)
    return path


def random_tapes(seed, symbols=("AA", "B", "CCC", "Dd"), days=24):
    rnd = random.Random(seed)
    out = {}
    for k, s in enumerate(symbols):
        level = [35, 260, 1180, 90][k % 4]
        rows, close = [], Dec(level)
        for i in range(11 + days):
            open_ = (close * Dec(rnd.randint(970, 1030)) / 1000).quantize(Dec("0.01"))
            close = (open_ * Dec(rnd.randint(970, 1030)) / 1000).quantize(Dec("0.01"))
            rows.append((DATES[i], open_, close))
        out[s] = rows
    return out


class Allocation(unittest.TestCase):
    def test_acceptance_two_stocks(self):
        shares, left, _ = sp.allocate("10000", [("A", Dec("1200")), ("B", Dec("700"))])
        self.assertEqual((shares, left), ({"A": 5, "B": 5}, Dec("498")))

    def test_input_order_does_not_matter(self):
        a = sp.allocate("10000", [("B", Dec("700")), ("A", Dec("1200"))])
        b = sp.allocate("10000", [("A", Dec("1200")), ("B", Dec("700"))])
        self.assertEqual(a, b)

    def test_zero_shares_when_the_fee_is_missing(self):
        self.assertEqual(sp.allocate("700", [("A", Dec("700"))])[:2], ({"A": 0}, Dec("700")))
        self.assertEqual(sp.allocate("700.99", [("A", Dec("700"))])[:2], ({"A": 0}, Dec("700.99")))
        self.assertEqual(sp.allocate("701", [("A", Dec("700"))])[:2], ({"A": 1}, Dec("0")))

    def test_fee_changes_a_boundary(self):
        # 20 shares at 100 cost 2000, but two order fees leave room for 19
        self.assertEqual(sp.allocate("2000", [("A", Dec("100")), ("B", Dec("100"))])[:2],
                         ({"A": 10, "B": 9}, Dec("98")))
        self.assertEqual(sp.allocate("2002", [("A", Dec("100")), ("B", Dec("100"))])[:2],
                         ({"A": 10, "B": 10}, Dec("0")))
        self.assertEqual(sp.allocate("2000", [("A", Dec("100")), ("B", Dec("100"))], fee="0")[:2],
                         ({"A": 10, "B": 10}, Dec("0")))

    def test_earlier_label_gets_the_only_share(self):
        self.assertEqual(sp.allocate("150", [("A", Dec("100")), ("B", Dec("100"))])[:2],
                         ({"A": 1, "B": 0}, Dec("49")))

    def test_unaffordable_stock_is_skipped_and_others_continue(self):
        self.assertEqual(sp.allocate("500", [("A", Dec("1000")), ("B", Dec("100"))])[:2],
                         ({"A": 0, "B": 4}, Dec("99")))

    def test_cap_and_leftover(self):
        self.assertEqual(sp.allocate("10000", [("A", Dec("10")), ("B", Dec("20"))])[:2],
                         ({"A": 10, "B": 10}, Dec("9698")))
        self.assertEqual(sp.allocate("10000", [])[:2], ({}, Dec("10000")))

    def test_exact_label_order(self):
        # code-point order: upper case before lower case, "A" before "AA"
        shares, _, _ = sp.allocate("101", [("a", Dec("100")), ("B", Dec("100"))])
        self.assertEqual(shares, {"B": 1, "a": 0})
        shares, _, _ = sp.allocate("101", [("AA", Dec("100")), ("A", Dec("100"))])
        self.assertEqual(shares, {"A": 1, "AA": 0})

    def test_same_label_twice_is_refused(self):
        with self.assertRaises(sp.PortfolioProblem):
            sp.allocate("100", [("A", Dec("1")), ("A", Dec("1"))])


class AcceptanceExample(unittest.TestCase):
    """10,000; A at 1,200 and B at 700; five each; A sold at 900; B sold at 800."""

    def setUp(self):
        self.doc = sp.run_panel(EXAMPLE)

    def test_candidate_ledger(self):
        for sid in ("momentum1", "sma5", "breakout10"):
            st = self.doc["strategies"][sid]
            self.assertEqual(fills(self.doc, sid), [
                ("2001-01-17", "open", "buy", "A", 5, "1200", "3999"),
                ("2001-01-17", "open", "buy", "B", 5, "700", "498"),
                ("2001-01-18", "open", "sell", "A", 5, "900", "4997"),
                ("2001-01-18", "close", "sell", "B", 5, "800", "8996")])
            d1, d2 = st["days"]
            self.assertEqual((d1["cash"], d1["position_value"], d1["closing_equity"]), ("498", "8750", "9248"))
            self.assertEqual((d2["cash_after_exits"], d2["cash"], d2["marked_equity"], d2["closing_equity"]),
                             ("4997", "4997", "8997", "8996"))
            s = st["summary"]
            self.assertEqual((s["ending_cash"], s["gross_price_pnl"], s["fees"], s["net"]),
                             ("8996", "-1000", "4", "-1004"))
            self.assertEqual((s["net_minus_benchmark"], s["vs_benchmark"]), ("-250", "below"))
            self.assertEqual((s["max_drawdown_dollars"], s["max_drawdown_pct"]), ("1004", "10.040000"))
            self.assertEqual(s["turnover"], "18000")
            self.assertEqual((s["requests_partial"], s["requests_none"], s["requests_full"]), (2, 0, 0))

    def test_partial_position_is_not_topped_up(self):
        d2 = self.doc["strategies"]["momentum1"]["days"][1]
        self.assertEqual(d2["requests"], [])          # B is held, 4,997 is free, and nothing is asked
        self.assertEqual(d2["shares"], {"A": 0, "B": 5})

    def test_benchmark(self):
        s = self.doc["strategies"]["buy_and_hold"]["summary"]
        self.assertEqual((s["ending_cash"], s["gross_price_pnl"], s["fees"], s["net"]),
                         ("9246", "-750", "4", "-754"))
        self.assertEqual(s["vs_benchmark"], "benchmark")
        self.assertEqual(s["max_drawdown_dollars"], "754")

    def test_not_the_sum_of_separate_accounts(self):
        # separately funded accounts could buy eight A and ten B: a different experiment
        a = arena.build_report(arena.run_match(sp.read_panel(EXAMPLE)[0]["A"], "2001-01-17", symbol="A"))
        b = arena.build_report(arena.run_match(sp.read_panel(EXAMPLE)[0]["B"], "2001-01-17", symbol="B"))
        self.assertEqual(a["entrants"]["momentum1"]["fills"][0]["qty"], 8)
        self.assertEqual(b["entrants"]["momentum1"]["fills"][0]["qty"], 10)

    def test_example_files_are_what_the_list_says(self):
        self.assertEqual(self.doc["symbols"], ["A", "B"])
        self.assertEqual(len(self.doc["inputs"]), 2)


class HandTapes(unittest.TestCase):
    def tapes(self):
        # A rises into day 1 then falls; B falls into day 1 then rises
        return {"A": flat_then(890, 895, [(900, 880), (890, 885), (900, 880)]),
                "B": flat_then(1000, 990, [(1000, 1005), (1000, 1010), (1012, 1020)])}

    def test_buy_funded_only_by_a_sale_at_the_same_open(self):
        doc = run(self.tapes())
        self.assertEqual(fills(doc, "momentum1"), [
            (DATES[11], "open", "buy", "A", 10, "900", "999"),
            (DATES[12], "open", "sell", "A", 10, "890", "9898"),
            (DATES[12], "open", "buy", "B", 9, "1000", "897"),
            (DATES[13], "close", "sell", "B", 9, "1020", "10076")])
        d2 = doc["strategies"]["momentum1"]["days"][1]
        self.assertEqual((d2["opening_cash"], d2["cash_after_exits"]), ("999", "9898"))
        self.assertEqual(d2["requests"][0]["granted"], 9)
        self.assertEqual(d2["requests"][0]["outcome"], "partial")
        s = doc["strategies"]["momentum1"]["summary"]
        self.assertEqual((s["net"], s["gross_price_pnl"], s["fees"]), ("76", "80", "4"))

    def test_without_the_sale_the_same_cash_buys_nothing(self):
        self.assertEqual(sp.allocate("999", [("B", Dec("1000"))])[0], {"B": 0})

    def test_zero_share_request_costs_nothing_and_is_recorded(self):
        doc = run(self.tapes())
        st = doc["strategies"]["momentum1"]
        d3 = st["days"][2]
        self.assertEqual(d3["targets"], {"A": "long", "B": "long"})
        self.assertEqual([(r["symbol"], r["granted"], r["outcome"], r["fee"], r["cost"]) for r in d3["requests"]],
                         [("A", 0, "none", "0", "0")])
        self.assertEqual(d3["entries"], [])
        self.assertEqual((d3["opening_cash"], d3["cash"]), ("897", "897"))
        self.assertEqual(st["summary"]["fees"], "4")
        self.assertEqual(st["summary"]["requests_none"], 1)

    def test_benchmark_on_the_same_tapes(self):
        doc = run(self.tapes())
        self.assertEqual(fills(doc, "buy_and_hold"), [
            (DATES[11], "open", "buy", "A", 5, "900", "5499"),
            (DATES[11], "open", "buy", "B", 5, "1000", "498"),
            (DATES[13], "close", "sell", "A", 5, "880", "4897"),
            (DATES[13], "close", "sell", "B", 5, "1020", "9996")])
        self.assertEqual(doc["strategies"]["momentum1"]["summary"]["net_minus_benchmark"], "80")
        self.assertEqual(doc["strategies"]["momentum1"]["summary"]["vs_benchmark"], "above")

    def test_unfilled_stock_asks_again_and_fee_boundary_on_a_tape(self):
        # one stock, 1,000 of cash: open 1,000 needs 1,001 (nothing, no fee); next open 999 buys one
        t = {"S": flat_then(990, 995, [(1000, 1001), (999, 1002), (1003, 1004)])}
        doc = run(t, cash="1000")
        st = doc["strategies"]["momentum1"]
        self.assertEqual([(r["date"], r["granted"]) for r in st["requests"]], [(DATES[11], 0), (DATES[12], 1)])
        self.assertEqual(fills(doc, "momentum1"), [
            (DATES[12], "open", "buy", "S", 1, "999", "0"),
            (DATES[13], "close", "sell", "S", 1, "1004", "1003")])
        self.assertEqual(st["summary"]["net"], "3")
        self.assertEqual(st["summary"]["lowest_cash_at_close"], "0")

    def test_same_day_final_entry_is_told_apart_from_an_overnight_hold(self):
        t = {"X": flat_then(100, 99, [(100, 101), (102, 103)]),
             "Y": flat_then(50, 51, [(50, 52), (53, 54)])}
        doc = run(t)
        sells = [f for f in doc["strategies"]["momentum1"]["fills"] if f["side"] == "sell"]
        self.assertEqual([(f["symbol"], f["held_overnight"], f["same_day_final_liquidation"], f["entry_date"])
                          for f in sells],
                         [("X", False, True, DATES[12]), ("Y", True, False, DATES[11])])
        s = doc["strategies"]["momentum1"]["summary"]
        self.assertEqual((s["positions_held_overnight"], s["same_day_final_liquidations"]), (1, 1))
        # X: 10 x (103 - 102) = 10; Y: 10 x (54 - 50) = 40; four fees
        self.assertEqual((s["gross_price_pnl"], s["fees"], s["net"]), ("50", "4", "46"))

    def test_strict_tie_with_the_benchmark_is_not_above(self):
        t = {"Y": flat_then(50, 51, [(50, 52), (53, 54)])}
        doc = run(t)
        s = doc["strategies"]["momentum1"]["summary"]
        self.assertEqual((s["net_minus_benchmark"], s["vs_benchmark"]), ("0", "tie"))

    def test_drawdown_starts_from_starting_cash(self):
        dd = sp.drawdown([Dec(100), Dec(90), Dec(120), Dec(105), Dec(110)], ["start", "a", "b", "c", "d"])
        self.assertEqual(dd["largest_dollar_fall"],
                         {"amount": "15", "peak": "120", "peak_at": "b", "trough": "105", "trough_at": "c"})
        self.assertEqual(dd["largest_percent_fall"]["percent"], "12.500000")
        dd = sp.drawdown([Dec(100), Dec(90), Dec(95)], ["start", "a", "b"])
        self.assertEqual((dd["largest_dollar_fall"]["peak_at"], dd["largest_dollar_fall"]["amount"]), ("start", "10"))


class Properties(unittest.TestCase):
    def test_ledger_rebuilds_from_fills(self):
        for seed in range(6):
            tapes = random_tapes(seed)
            doc = run(tapes)
            px = {(s, d): (o, c) for s, rows in tapes.items() for d, o, c in rows}
            for sid, st in doc["strategies"].items():
                cash, held, seen_short = Dec("10000"), {s: 0 for s in tapes}, 0
                by_day = {}
                for f in st["fills"]:
                    by_day.setdefault(f["date"], []).append(f)
                for day in st["days"]:
                    bought = set()
                    for f in by_day.get(day["date"], []):
                        price = px[(f["symbol"], f["date"])][0 if f["session"] == "open" else 1]
                        self.assertEqual(Dec(f["price"]), price)
                        self.assertEqual(f["fee"], "1")
                        if f["side"] == "buy":
                            self.assertEqual(held[f["symbol"]], 0, "topped up")
                            self.assertEqual(day["targets"][f["symbol"]], "long")
                            self.assertNotIn(f["symbol"], bought)
                            bought.add(f["symbol"])
                            self.assertTrue(1 <= f["qty"] <= 10)
                            cash -= f["qty"] * price + 1
                            held[f["symbol"]] += f["qty"]
                        else:
                            self.assertEqual(f["qty"], held[f["symbol"]])
                            cash += f["qty"] * price - 1
                            held[f["symbol"]] = 0
                        self.assertGreaterEqual(cash, 0)
                        self.assertEqual(Dec(f["cash_after"]), cash)
                    if not day["final_day"]:
                        self.assertEqual(day["shares"], held)
                        value = sum(held[s] * px[(s, day["date"])][1] for s in held)
                        self.assertEqual(Dec(day["closing_equity"]), cash + value)
                        self.assertEqual(Dec(day["cash"]) + Dec(day["position_value"]), Dec(day["closing_equity"]))
                    for r in day["requests"]:
                        seen_short += r["outcome"] != "full"
                        self.assertEqual(r["granted"] + r["short_by"], 10)
                self.assertEqual(held, {s: 0 for s in tapes})
                s = st["summary"]
                self.assertEqual(Dec(s["ending_cash"]), cash)
                self.assertEqual(Dec(s["gross_price_pnl"]) - Dec(s["fees"]), Dec(s["net"]))
                self.assertEqual(Dec(s["fees"]), len(st["fills"]))
                self.assertEqual(s["requests_partial"] + s["requests_none"], seen_short)
                self.assertEqual(sum((Dec(v["net"]) for v in st["by_symbol"].values()), Dec(0)), Dec(s["net"]))

    def test_cash_actually_binds_in_the_random_tapes(self):
        doc = run(random_tapes(0))
        self.assertTrue(any(s["requests_partial"] + s["requests_none"] for s in doc["summary"]))

    def test_later_prices_do_not_change_earlier_days(self):
        base_t = random_tapes(3)
        base = run(base_t)
        n = len(base["strategies"]["momentum1"]["days"])
        for cut in range(1, n):
            changed = {}
            for s, rows in base_t.items():
                keep = rows[:11 + cut]
                changed[s] = keep + [(d, o * 3 + 7, c / 2 + 1) for d, o, c in rows[11 + cut:]]
            other = run(changed)
            for sid in base["strategies"]:
                a, b = base["strategies"][sid], other["strategies"][sid]
                self.assertEqual(json.dumps(a["days"][:cut], sort_keys=True),
                                 json.dumps(b["days"][:cut], sort_keys=True), (sid, cut))
                last = a["days"][cut - 1]["date"]
                self.assertEqual([f for f in a["fills"] if f["date"] <= last],
                                 [f for f in b["fills"] if f["date"] <= last])
                self.assertEqual([x for x in a["decisions"] if x["date"] <= last],
                                 [x for x in b["decisions"] if x["date"] <= last])
            self.assertNotEqual(sp.to_json(base), sp.to_json(other))

    def test_one_stock_alone_equals_arena_1(self):
        for seed in range(4):
            for s, rows in random_tapes(seed).items():
                doc = run({s: rows})
                rep = arena.build_report(arena.run_match(rows, DATES[11], symbol=s))
                for sid in arena.ORDER:
                    mine, theirs = doc["strategies"][sid], rep["entrants"][sid]
                    key = ("date", "session", "side", "qty", "price", "fee", "cash_after")
                    self.assertEqual([tuple(f[k] for k in key) for f in mine["fills"]],
                                     [tuple(f[k] for k in key) for f in theirs["fills"]])
                    self.assertEqual([(d["date"], d["closing_equity"]) for d in mine["days"]],
                                     [(p["date"], p["equity"]) for p in theirs["equity_at_closes"]])
                    self.assertEqual([(x["date"], x["target_for_next_open"]) for x in mine["decisions"]],
                                     [(x["date"], x["target_for_next_open"]) for x in theirs["decisions"]])
                    row = next(r for r in rep["leaderboard"] if r["id"] == sid)
                    self.assertEqual(mine["summary"]["net"], row["net_profit"])
                    self.assertEqual(mine["summary"]["max_drawdown_pct"], row["max_drawdown_pct"])

    def test_expensive_single_stock_matches_arena_partial_size(self):
        rows = random_tapes(1)["CCC"]
        doc = run({"CCC": rows})
        self.assertTrue(any(f["qty"] < 10 for f in doc["strategies"]["buy_and_hold"]["fills"]))

    def test_strategies_do_not_share_cash(self):
        tapes = random_tapes(2)
        full = run(tapes)
        for spec in arena.STRATEGIES:
            alone = sp.build(sp.run_portfolio(tapes, DATES[11], strategies=[spec]))
            self.assertEqual(alone["strategies"][spec["id"]]["fills"], full["strategies"][spec["id"]]["fills"])


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_reordering_the_input_list_gives_the_same_bytes(self):
        tapes = random_tapes(5)
        a = write_panel(os.path.join(self.tmp, "a"), tapes)
        b = write_panel(os.path.join(self.tmp, "b"), tapes, order=sorted(tapes, reverse=True))
        c = write_panel(os.path.join(self.tmp, "c"), tapes, order=["CCC", "AA", "Dd", "B"])
        outs = [sp.outputs(sp.run_panel(p)) for p in (a, b, c)]
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(outs[0], outs[2])
        self.assertEqual(sp.outputs(sp.run_panel(a)), outs[0])       # and a second run

    def test_save_writes_all_files_and_never_overwrites(self):
        panel = write_panel(os.path.join(self.tmp, "p"), random_tapes(5))
        doc = sp.run_panel(panel)
        out = os.path.join(self.tmp, "out")
        written = sp.save(doc, out, panel)
        self.assertEqual(sorted(os.path.basename(w) for w in written), sorted(sp.FILES))
        with open(os.path.join(out, "shared-portfolio.json"), "rb") as f:
            data = f.read()
        self.assertNotIn(b"\r", data)
        self.assertEqual(json.loads(data.decode("ascii"))["schema"], sp.SCHEMA)
        with self.assertRaises(sp.PortfolioProblem):
            sp.save(doc, out, panel)
        with self.assertRaises(sp.PortfolioProblem):
            sp.save(doc, os.path.join(self.tmp, "p", "inside"), panel)

    def test_csv_rows(self):
        doc = sp.run_panel(EXAMPLE)
        o = sp.outputs(doc)
        self.assertEqual(o["summary.csv"].splitlines()[2].split(",")[:7],
                         ["momentum1", "candidate", "10000", "8996", "-1004", "4", "-1000"])
        self.assertEqual(len(o["days.csv"].splitlines()), 1 + 4 * 2)
        self.assertEqual(len(o["positions.csv"].splitlines()), 1 + 4 * 2 * 2)
        self.assertEqual(len(o["requests.csv"].splitlines()), 1 + 4 * 2)
        self.assertEqual(len(o["fills.csv"].splitlines()), 1 + 4 * 4)
        self.assertIn("momentum1,2001-01-17,A,long,5,1000,5000,2001-01-17,1200,flat", o["positions.csv"])
        self.assertIn("one $10000 balance shared by 2 stocks", o["report.md"])

    def test_changed_file_is_refused(self):
        panel = write_panel(os.path.join(self.tmp, "p"), random_tapes(5))
        with open(os.path.join(self.tmp, "p", "tapes", "B.csv"), "ab") as f:
            f.write(b"2001-12-31,1,1\n")
        with self.assertRaises(sp.PortfolioProblem):
            sp.run_panel(panel)

    def test_different_calendars_are_refused(self):
        tapes = random_tapes(5)
        tapes["B"] = tapes["B"][:-1]
        with self.assertRaises(sp.PortfolioProblem):
            sp.run_portfolio(tapes, DATES[11])
        tapes = random_tapes(5)
        tapes["B"] = tapes["B"][:14] + tapes["B"][15:]
        with self.assertRaises(sp.PortfolioProblem):
            sp.run_portfolio(tapes, DATES[11])

    def test_bad_requests_are_refused(self):
        tapes = random_tapes(5)
        for kw in ({"cash": "0"}, {"cap": 0}, {"fee": "-1"}):
            with self.assertRaises(sp.PortfolioProblem):
                sp.run_portfolio(tapes, DATES[11], **kw)
        with self.assertRaises(sp.PortfolioProblem):
            sp.run_portfolio({}, DATES[11])
        with self.assertRaises(sp.PortfolioProblem):
            sp.run_portfolio(tapes, DATES[5])          # not enough warm-up
        with self.assertRaises(sp.PortfolioProblem):
            sp.run_portfolio(tapes, "1999-01-01")

    def test_command_line(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = sp.main(["run", "--panel", EXAMPLE, "--ledger", "momentum1",
                            "--out", os.path.join(self.tmp, "cli")])
        self.assertEqual(code, 0)
        self.assertIn("ending cash 8996 | gross -1000 | fees 4 | net -1004", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(sp.main(["single", "--panel", EXAMPLE]), 0)
        self.assertIn("2 of 2 stocks, run alone, equal arena-1 exactly", buf.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sp.main(["run", "--panel", EXAMPLE, "--out", os.path.join(self.tmp, "cli")]), 2)
        self.assertIn("STOPPED", err.getvalue())

    def test_module_keeps_to_itself(self):
        with open(sp.__file__, encoding="utf-8") as f:
            src = f.read()
        for word in ("socket", "urllib", "http", "requests", "subprocess", "random", "datetime", "time."):
            self.assertNotIn("import " + word, src)
        self.assertEqual(sp.TARGET_RULES, "arena-1")
        self.assertNotEqual(sp.RULES_VERSION, arena.RULES_VERSION)


if __name__ == "__main__":
    unittest.main()

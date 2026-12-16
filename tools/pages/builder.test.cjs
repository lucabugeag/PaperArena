const test = require("node:test");
const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {mkdtempSync, readFileSync, rmSync} = require("node:fs");
const {tmpdir} = require("node:os");
const {join} = require("node:path");
const {options, simulate, presets, feeImpact} = require("../../paperarena/assets/builder_engine.js");

const defaults = {entry:"up", entryDays:"1", entryPct:"0", exit:"down", exitDays:"1", exitPct:"0", start:"10000", fee:"1"};

// Read exactly the warm-up and scored price fields the browser receives from Python.
function example(args) {
  const root = mkdtempSync(join(tmpdir(), "paperarena-test-"));
  try {
    const out = join(root, "demo");
    execFileSync(process.env.PYTHON || "python", ["-m","paperarena","demo",...args,"--out",out],
      {cwd:join(__dirname, "../..")});
    const html = readFileSync(join(out,"dashboard.html"),"utf8");
    const study = JSON.parse(html.match(/id="portfolioData" type="application\/json">(.*?)<\/script>/s)[1])["local-run"];
    study.unit = BigInt(study.unit);
    for (const [symbol, closes] of Object.entries(study.warm.closes)) {
      study.warm.closes[symbol] = closes.map(BigInt);
    }
    for (const row of study.models.buy_hold.days) for (const stock of row.stocks) {
      stock.open = BigInt(stock.open);
      stock.close = BigInt(stock.close);
    }
    return study;
  } finally {
    rmSync(root,{recursive:true, force:true});
  }
}

for (const args of [[], ["--historical"]]) {
  test("Python and builder agree on every close, balance and fill, " + (args.length ? "historical" : "synthetic"), () => {
    const study = example(args);
    for (const [name, model] of Object.entries(study.models)) {
      const [entry, entryDays, exit, exitDays] = presets[name] || presets.momentum1;
      const settings = options({...defaults, entry, entryDays, exit, exitDays}, study.unit);
      const run = simulate(study, settings, name === "buy_hold");
      assert.equal(run.net, BigInt(model.net), name);
      assert.equal(run.fees, BigInt(model.fees), name);
      assert.equal((Number(run.drawdown) / 100).toFixed(2), (model.drawdown * 100).toFixed(2), name);
      assert.deepEqual(run.days, model.days.map(row => ({
        date:row.date, cash:BigInt(row.cash), equity:BigInt(row.equity), net:BigInt(row.equity) - settings.start
      })), name);
      let cash = settings.start;
      assert.deepEqual(run.fills, model.days.flatMap(row => row.fills.map(fill => {
        const price = BigInt(fill.price), fee = BigInt(fill.fee);
        cash -= price * BigInt(fill.shares) + fee;
        return {...fill, price, fee, cash, date:row.date};
      })), name);
    }
  });
}

function sample(bars, warm = [1000n,1100n]) {
  const days = bars.map((stocks,i) => ({date:String(i), stocks:stocks.map(([open,close],j) =>
    ({symbol:String(j), open, close}))}));
  return {models:{buy_hold:{days}},config:{cap:10},warm:{closes:Object.fromEntries(
    days[0].stocks.map(({symbol}) => [symbol,[...Array(9).fill(1000n),...warm]]))}};
}
const custom = values => options({...defaults, ...values}, 100n);

test("strict gain and inclusive decline use prior closes, then trade at the next open", () => {
  const tape = sample([[[1300n,1220n]],[[1305n,1098n]],[[1200n,1450n]]]);
  const run = simulate(tape, custom({entryPct:"10",exitPct:"10",start:"14.05"}));
  assert.deepEqual(run.fills.map(f => [f.date, f.price, f.shares]), [["1",1305n,1],["2",1200n,-1]]);
  assert.equal(run.net, -305n);
  // The low is the $10.98 close, before the $11.00 final balance.
  assert.equal(run.drawdown, 2185n);
  assert.equal(simulate(tape,custom({entryPct:"100"})).fills.length, 0);
});

test("shared cash buys round robin and charges a single fee per fill including final sales", () => {
  const tape = sample([[[1000n,1200n],[1000n,900n]],[[900n,1300n],[950n,950n]]]);
  const run = simulate(tape,custom({start:"30.50",fee:"0.25"}),true);
  assert.deepEqual(run.fills.map(f=>[f.session,f.symbol,f.shares]),[
    ["open","0",2],["open","1",1],["close","0",-2],["close","1",-1]]);
  assert.equal(run.days[0].cash,0n);
  assert.equal(run.fees,100n);
  assert.equal(run.net,450n);
  const missed = simulate(tape,custom({start:"1"}), true);
  assert.equal(missed.missed,4);
  assert.equal(missed.fees,0n);
  assert.equal(missed.net,0n);
});

test("flat prices trigger a zero-percent exit and fees can turn a gain into a loss", () => {
  const tape = sample([[[1000n,1100n]],[[1100n,1000n]]]);
  const run = simulate(tape,custom({start:"11",fee:"0"}));
  assert.equal(run.fills[1].session,"open");
  assert.equal(run.net,100n);
  assert.equal(simulate(tape,custom({start:"11",fee:"1"})).net,-100n);
});

test("bad rules, fractional cents and incomplete history fail explicitly", () => {
  for (const bad of [{entry:"x"},{entry:"above",entryDays:"1"},{exitDays:"11"},{fee:"-1"},
      {start:"0"},{fee:"0.001"},{entryPct:"101"},{exitDays:"1.5"},{entryDays:""}]) {
    assert.throws(() => custom(bad));
  }
  assert.equal(custom({fee:".50"}).fee,50n);
  const tape = sample([[[1000n,1100n]]]);
  tape.warm.closes["0"][0] = null;
  assert.throws(() => simulate(tape,custom({})), /warm-up/);
});

test("a mixed strategy sells before a new buy and frees the same cash", () => {
  const tape = sample([[[1000n,1000n],[1200n,1300n]], [[1200n,1150n],[1200n,1250n]]]);
  tape.warm.closes["1"][10] = 900n;
  const rules = custom({entry:"high", entryDays:"3", exit:"below", exitDays:"2", start:"10",fee:"0"});
  const run = simulate(tape, rules);
  assert.deepEqual(run.fills.map(f => [f.date,f.symbol,f.shares,f.cash]), [
    ["0","0",1,0n], ["1","0",-1,1200n], ["1","1",1,0n], ["1","1",-1,1250n]
  ]);
  assert.equal(run.net,250n);
  assert.equal(simulate(tape,rules,true).net,150n);
});

test("zero fees leave positions unchanged and the breakdown neutral", () => {
  const tape = sample([[[1000n,1100n]]]);
  const settings = custom({start:"20",fee:"0"});
  const pair = {mine:simulate(tape, settings), hold:simulate(tape, settings, true)};
  assert.deepEqual(feeImpact(tape,settings,pair), {
    paidGap:0n, freeGap:0n, change:0n, direct:0n, allocation:0n, mineBuy:null, holdBuy:null
  });
});

test("a previously unaffordable purchase can favor buy and hold", () => {
  const tape = sample([[[1000n,1250n]]]);
  const settings = custom({start:"10", fee:"1", entryPct:"50"});
  const pair = {mine:simulate(tape, settings), hold:simulate(tape, settings, true)};
  const before = structuredClone(pair);
  assert.deepEqual(feeImpact(tape,settings,pair), {
    paidGap:0n, freeGap:-250n, change:-250n, direct:0n, allocation:-250n,
    mineBuy:null, holdBuy:{date:"0", symbol:"0", paid:0, free:1}
  });
  assert.deepEqual(pair,before);
  assert.equal(settings.fee,100n);
});

test("historical fees and cash change the allocation, not just the final subtraction", () => {
  const study = example(["--historical"]);
  // Reference values from shared_portfolio.run_portfolio with the same cash and fee.
  const same = (amount, mills) => assert.equal(amount * 1000n, BigInt(mills) * study.unit);
  const free = customSettings("10000","0");
  const mine = simulate(study, free);
  const held = simulate(study, free, true);
  same(mine.net,950420);
  same(held.net,1255060);
  assert.equal(mine.fills.length,120);
  const januaryBuy = run => run.fills.find(f => f.date === "2017-01-09" && f.symbol === "MSFT" && f.shares > 0);
  assert.equal(januaryBuy(mine).shares,3);
  assert.equal(januaryBuy(simulate(study,customSettings("10000","1"))).shares,2);

  const paid = customSettings("10000","1");
  const impact = feeImpact(study, paid, {
    mine:simulate(study, paid), hold:simulate(study, paid, true)
  });
  same(impact.paidGap,-436670);
  same(impact.freeGap,-304640);
  same(impact.change,132030);
  same(impact.direct,114000);
  same(impact.allocation,18030);
  assert.deepEqual(impact.mineBuy, {date:"2017-01-09", symbol:"MSFT", paid:2, free:3});
  assert.equal(impact.holdBuy, null);

  const small = customSettings("2000","0.50");
  same(simulate(study, small).net,124385);
  same(simulate(study, small, true).net,236730);

  function customSettings(start,fee) {
    return options({...defaults,start,fee}, study.unit);
  }
});

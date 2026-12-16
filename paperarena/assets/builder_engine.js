// A fresh pair of accounts for each test. Only dates, opens and closes enter from the saved study.
const StrategyBuilder = (() => {
  "use strict";
  const presets = {
    momentum1: ["up", 1, "down", 1],
    sma5: ["above", 5, "below", 5],
    breakout10: ["high", 10, "low", 10]
  };

  function hundredths(value, min, max, label) {
    value = String(value).replace(/^\./, "0.");
    if (/^-/.test(value)) throw new Error(label + " must be between " + min + " and " + max + ".");
    if (!/^\d{1,9}(\.\d{1,2})?$/.test(value)) {
      throw new Error(label + " needs a number with at most two decimal places.");
    }
    const [whole, part = ""] = value.split(".");
    const amount = BigInt(whole) * 100n + BigInt(part.padEnd(2, "0"));
    if (amount < min * 100n || amount > max * 100n) {
      throw new Error(label + " must be between " + min + " and " + max + ".");
    }
    return amount;
  }

  function options(values, unit) {
    const rule = side => {
      const kind = values[side], n = Number(values[side + "Days"]);
      if (!["above","below","high","low","up","down"].includes(kind)) throw new Error("Choose a rule.");
      const minimum = ["above","below"].includes(kind) ? 2 : 1;
      if (!/^\d{1,2}$/.test(values[side + "Days"]) || n < minimum || n > 10) {
        throw new Error("Use " + minimum + " to 10 sessions for the " + side + " rule.");
      }
      const threshold = ["up","down"].includes(kind)
        ? hundredths(values[side + "Pct"], 0n, 100n, "Percentage") : 0n;
      return {kind, n, threshold};
    };
    return {
      entry: rule("entry"), exit: rule("exit"),
      start: hundredths(values.start, 1n, 1000000n, "Starting cash") * unit / 100n,
      fee: hundredths(values.fee, 0n, 100n, "Order fee") * unit / 100n
    };
  }

  function matches({kind, n, threshold}, history) {
    const latest = history[history.length - 1];
    if (kind === "above" || kind === "below") {
      const sum = history.slice(-n).reduce((total, x) => total + x, 0n);
      const higher = latest * BigInt(n) > sum;
      return kind === "above" ? higher : !higher;
    }
    const past = history.slice(-n - 1, -1);
    if (kind === "high") return past.every(x => latest > x);
    if (kind === "low") return past.every(x => latest < x);
    const change = (latest - past[0]) * 10000n;
    return kind === "up" ? change > past[0] * threshold : -change >= past[0] * threshold;
  }

  function simulate(study, settings, holding = false) {
    const {start, fee, entry, exit} = settings;
    const rows = study.models.buy_hold.days;
    const stocks = rows[0].stocks.map(({symbol}) => {
      const history = study.warm?.closes?.[symbol]?.slice(-11) || [];
      if (history.length !== 11 || history.some(x => typeof x !== "bigint" || x <= 0n)) {
        throw new Error("This run needs 11 complete warm-up closes for every stock.");
      }
      return {symbol, history, target:false, shares:0};
    });
    let cash = start, peak = start, drawdown = 0n, missed = 0;
    const days = [], fills = [];
    for (const row of rows) {
      const prices = new Map(row.stocks.map(stock => [stock.symbol, stock]));
      const buy = [];
      function fill(stock, shares, session) {
        const price = prices.get(stock.symbol)[session];
        stock.shares += shares;
        cash -= BigInt(shares) * price + fee;
        fills.push({date:row.date, session, symbol:stock.symbol, shares, price, fee, cash});
      }
      // Decide before this day's open. Even a missed entry retains its target until an exit.
      for (const stock of stocks) {
        const bar = prices.get(stock.symbol);
        if (!bar || typeof bar.open !== "bigint" || bar.open <= 0n ||
            typeof bar.close !== "bigint" || bar.close <= 0n) {
          throw new Error("The builder needs an open and close for each stock on every date.");
        }
        stock.target = holding || (stock.target ? !matches(exit, stock.history) : matches(entry, stock.history));
        if (!stock.target && stock.shares) fill(stock, -stock.shares, "open");
        if (stock.target && !stock.shares) buy.push({stock, quantity:0});
      }
      // Reserve the fee once, on the first share. Commit one fill per symbol after all passes.
      let available = cash;
      for (let pass = 0; pass < study.config.cap; pass++) {
        let changed = false;
        for (const order of buy) {
          const cost = prices.get(order.stock.symbol).open + (order.quantity ? 0n : fee);
          if (available < cost) continue;
          available -= cost;
          order.quantity++;
          changed = true;
        }
        if (!changed) break;
      }
      for (const {stock, quantity} of buy) {
        if (quantity) fill(stock, quantity, "open");
        else missed++;
      }
      if (row === rows[rows.length - 1]) {
        for (const stock of stocks) if (stock.shares) fill(stock, -stock.shares, "close");
      }
      if (cash < 0n) throw new Error("Sale fees exceed available cash. Reduce the fee or raise starting cash.");
      let equity = cash;
      for (const stock of stocks) {
        const close = prices.get(stock.symbol).close;
        equity += BigInt(stock.shares) * close;
        stock.history.shift();
        stock.history.push(close);
      }
      if (equity > peak) peak = equity;
      const fall = ((peak - equity) * 10000n + peak / 2n) / peak;
      if (fall > drawdown) drawdown = fall;
      days.push({date:row.date, equity, cash, net:equity - start});
    }
    return {days, fills, cash, net:cash - start, fees:fee * BigInt(fills.length), drawdown, missed};
  }

  // The first difference must be a buy: both accounts have identical positions
  // and exit signals until an allocation changes. Missing orders count as zero.
  function firstChangedBuy(paid, free) {
    const buys = account => account.fills.filter(fill => fill.shares > 0);
    const a = buys(paid), b = buys(free);
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
      const x = a[i], y = b[i];
      if (x && y && x.date === y.date && x.symbol === y.symbol) {
        if (x.shares === y.shares) continue;
        return {date:x.date, symbol:x.symbol, paid:x.shares, free:y.shares};
      }
      if (!y || (x && (x.date < y.date || (x.date === y.date && x.symbol < y.symbol)))) {
        return {date:x.date, symbol:x.symbol, paid:x.shares, free:0};
      }
      return {date:y.date, symbol:y.symbol, paid:0, free:y.shares};
    }
    return null;
  }

  function feeImpact(study, settings, {mine, hold}) {
    // Removing fees changes purchasing power, so recompute both accounts from day one.
    const free = {...settings, fee:0n};
    const freeMine = settings.fee ? simulate(study, free) : mine;
    const freeHold = settings.fee ? simulate(study, free, true) : hold;
    const paidGap = mine.net - hold.net, freeGap = freeMine.net - freeHold.net;
    const direct = mine.fees - hold.fees;
    const change = freeGap - paidGap;
    return {
      paidGap, freeGap, change, direct, allocation:change - direct,
      mineBuy:firstChangedBuy(mine, freeMine), holdBuy:firstChangedBuy(hold, freeHold)
    };
  }
  return {options, simulate, presets, feeImpact};
})();
if (typeof module !== "undefined" && module.exports) module.exports = StrategyBuilder;

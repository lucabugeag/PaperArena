(() => {
  "use strict";
  const element = id => document.getElementById(id);
  const studies = JSON.parse(element("portfolioData").textContent);
  // An exact study (every local run) carries its amounts as whole-number text in units of any size.
  // They become BigInt here, so no price or balance is ever held as a rounded floating-point number.
  for (const exactStudy of Object.values(studies).filter(entry => entry.exact)) {
    exactStudy.unit = BigInt(exactStudy.unit);
    if (exactStudy.fee != null) exactStudy.fee = BigInt(exactStudy.fee);
    if (exactStudy.config) for (const key of ["start", "fee"]) if (typeof exactStudy.config[key] === "string" && /^\d+$/.test(exactStudy.config[key])) exactStudy.config[key] = BigInt(exactStudy.config[key]);
    if (exactStudy.warm) for (const symbol of Object.keys(exactStudy.warm.closes)) exactStudy.warm.closes[symbol] = exactStudy.warm.closes[symbol].map(value => value === null ? null : BigInt(value));
    for (const account of Object.values(exactStudy.models)) {
      for (const key of ["net", "gross", "fees"]) account[key] = BigInt(account[key]);
      for (const key of ["peak", "low", "fall"]) account.episode[key] = BigInt(account.episode[key]);
      for (const symbol of Object.keys(account.attribution)) account.attribution[symbol] = BigInt(account.attribution[symbol]);
      for (const row of account.days) {
        for (const key of ["equity", "pnl", "buying_cash"]) row[key] = BigInt(row[key]);
        if (row.cash != null) row.cash = BigInt(row.cash);
        for (const position of row.stocks) {
          position.close = position.close == null ? null : BigInt(position.close);
          position.value = BigInt(position.value);
          position.pnl = BigInt(position.pnl);
        }
        for (const position of row.stocks) if (position.open != null) position.open = BigInt(position.open);
        for (const fill of row.fills) for (const key of ["price", "fee"]) fill[key] = BigInt(fill[key]);
      }
    }
  }
  const labels = {momentum1:"One-day momentum", sma5:"Five-close average", breakout10:"Ten-close breakout", buy_hold:"Buy and hold"};
  const money = new Intl.NumberFormat("en-US", {style:"currency",currency:"USD"});
  // Amounts are whole units; a study may say how many units make a dollar (100 unless a local run needs finer prices).
  const unitOf = () => studies[study].unit || 100;
  const formats = {};
  const zero = () => studies[study].exact ? 0n : 0;
  const size = amount => amount < 0 ? -amount : amount;
  const order = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  // Exact text for a whole number of units: every digit kept, at least `least` decimals, thousands grouped.
  const exactText = (units, least) => {
    const unit = unitOf(), places = String(unit).length - 1, positive = size(units);
    const fraction = places ? String(positive % unit).padStart(places, "0").replace(/0+$/, "").padEnd(least, "0") : "".padEnd(least, "0");
    return String(positive / unit).replace(/\B(?=(\d{3})+$)/g, ",") + (fraction ? "." + fraction : "");
  };
  const dollars = (cents, signed = false) => {
    if (typeof cents === "bigint") return (cents < 0n ? "−" : cents > 0n && signed ? "+" : "") + "$" + exactText(cents, 2);
    const unit = unitOf();
    const format = formats[unit] ||= new Intl.NumberFormat("en-US", {style:"currency",currency:"USD",minimumFractionDigits:2,maximumFractionDigits:Math.max(2,Math.round(Math.log10(unit)))});
    return (cents < 0 ? "−" : cents > 0 && signed ? "+" : "") + format.format(Math.abs(cents) / unit);
  };
  const color = cents => cents > 0 ? "gain" : cents < 0 ? "loss" : "zero";
  const dateLabel = day => new Intl.DateTimeFormat("en-US", {month:"long",day:"numeric",year:"numeric",timeZone:"UTC"}).format(new Date(day+"T12:00:00Z"));
  const strategies = Object.keys(labels);
  const params = new URLSearchParams(location.search);
  let study = Object.hasOwn(studies,params.get("study")) ? params.get("study") : Object.keys(studies)[0];
  let models = studies[study].models;
  let days = models.buy_hold.days.map(row => row.date);
  let model = strategies.includes(params.get("strategy")) ? params.get("strategy") : "momentum1";
  let day = days.includes(params.get("date")) ? params.get("date") : days[0];
  let month = day.slice(0,7);
  let gainers = params.get("rank") !== "losers";
  // Stock contributions can rank each stock's own net P&L (actual) or its net minus the same stock's net in buy and
  // hold (relative), which is that stock's share of the account's gap against holding.
  let rankBasis = params.get("basis") === "gap" ? "gap" : "own";
  let stockGaps = {};                // each comparable stock's gap for the ranked period, for the drilldown to tie to
  let stock = params.get("stock");
  let whyPick = params.get("why");
  // What a calendar cell shows: the day's own net change, or that change minus buy and hold's on the same day.
  let calendarMetric = params.get("calendar") === "holding" ? "holding" : "pnl";
  const holdingDay = date => models.buy_hold.days.find(row => row.date === date);
  // null when buy and hold has no record for that day; the calendar then shows no amount instead of a guess
  const versusHolding = row => { const other = holdingDay(row.date); return other ? row.pnl - other.pnl : null; };
  const standing = gap => gap > 0 ? "ahead of buy and hold" : gap < 0 ? "behind buy and hold" : "level with buy and hold";

  // Session replay: a separate focused view (?view=replay) that steps through the embedded days one close at a time.
  // The dashboard is taken out of the page before anything is drawn, and only closes up to the revealed one are
  // ever written into the view. It is playback of results the file already holds, not a blind test.
  if (params.get("view") === "replay" && element("replay")) { startReplay(); return; }
  if (element("replay")) element("replay").remove();
  if (params.get("view") === "builder") { startBuilder(studies[study], dollars, returnText, model); return; }
  element("builder").remove();
  function sourceLabel() {
    const label = studies[study].local || "";
    if (label.startsWith("Historical prices")) return "Historical prices";
    return /^(Prices declared invented|Synthetic)/i.test(label) ? "Synthetic prices" : "Local prices";
  }
  function startReplay() {
    element("dashboardView").remove();
    const view = element("replay");
    view.hidden = false;
    document.body.classList.add("replay-view");
    document.querySelector("a.brand").href = "?";
    const skip = document.querySelector("a.skip");
    if (skip) { skip.href = "#replay"; skip.textContent = "Skip to replay"; }
    let step = days.indexOf(params.get("date")) + 1;         // 0 is the start, before any session
    let picked = strategies.includes(params.get("strategy")) ? params.get("strategy") : null;
    const cell = (text, className) => { const td = document.createElement("td"); td.textContent = text; td.className = "num" + (className ? " " + className : ""); return td; };
    const rowOn = (key, date) => models[key].days.find(row => row.date === date) || null;
    const address = () => {
      const query = new URLSearchParams({view: "replay"});
      if (Object.keys(studies).length > 1) query.set("study", study);
      if (step > 0) query.set("date", days[step - 1]);
      if (picked) query.set("strategy", picked);
      try { history.replaceState(null, "", "?" + query); } catch (error) { /* stepping still works without an address */ }
    };
    function draw() {
      const local = Boolean(studies[study].local), date = step > 0 ? days[step - 1] : null, last = step === days.length;
      const focusedStrategy = element("replayRows").contains(document.activeElement) ? document.activeElement.dataset.strategy : null;
      document.body.classList.toggle("local-run", local);
      element("replayStudy").textContent = studies[study].title + " · " + sourceLabel();
      const first = models.buy_hold.days[0], start = first.equity - first.pnl, holding = date ? rowOn("buy_hold", date) : null;
      element("replayStatus").textContent = !date
        ? "Start, before the first session: each strategy has " + dollars(start) + " in cash and no shares."
        : "Close " + step + ": " + dateLabel(date) + "." + (last ? " This was the final session. Every remaining share was sold at this close." : "");
      element("replayStatus").dataset.step = step;
      element("replayStatus").dataset.date = date || "";
      element("replayCaption").textContent = date ? "All four accounts at the close on " + dateLabel(date) : "All four accounts before the first session";
      element("replayRows").replaceChildren(...strategies.map(key => {
        const row = document.createElement("tr"), head = document.createElement("th"), button = document.createElement("button");
        head.scope = "row"; button.type = "button"; button.textContent = labels[key]; button.dataset.strategy = key;
        button.setAttribute("aria-pressed", String(picked === key));
        button.onclick = () => { picked = key; draw(); address(); };
        head.append(button); row.append(head); row.dataset.strategy = key;
        if (picked === key) row.setAttribute("aria-selected", "true");
        const current = date ? rowOn(key, date) : null;
        if (!date) row.append(cell(dollars(start)), cell("—"), cell("—"), cell("—"), cell(dollars(start - start, true)));
        else if (!current) row.append(cell("Not saved"), cell("—"), cell("—"), cell("—"), cell("—"));
        else {
          const fees = current.fills.reduce((sum, fill) => sum + fill.fee, zero());
          const gap = holding ? current.equity - holding.equity : null;
          row.append(cell(dollars(current.equity)), cell(dollars(current.pnl, true), color(current.pnl)), cell(String(current.fills.length)),
            cell(dollars(fees)), gap === null ? cell("—") : cell(dollars(gap, true), color(gap)));
        }
        return row;
      }));
      if (focusedStrategy) element("replayRows").querySelector('button[data-strategy="' + focusedStrategy + '"]').focus({preventScroll:true});
      const current = date && picked ? rowOn(picked, date) : null, fills = current ? current.fills : [];
      element("replayFillsTitle").textContent = !picked ? "Fills" : !date ? labels[picked] + ": fills" : labels[picked] + ": fills on " + dateLabel(date);
      element("replayFillsNote").textContent = !picked ? "No strategy selected yet."
        : !date ? "No orders yet. The first orders appear with the first close."
        : !current ? "This account has no saved record for this day."
        : !fills.length ? "No orders were filled for this account that day."
        : fills.length + (fills.length === 1 ? " order" : " orders") + " filled, in the order they happened. Each paid the fee shown.";
      element("replayFillsBox").hidden = !fills.length;
      element("replayFills").replaceChildren(...fills.map(fill => {
        const row = tableRow([fill.session === "close" ? "Close" : "Open", fill.shares < 0 ? "Sell" : "Buy", fill.symbol, String(Math.abs(fill.shares)), dollars(fill.price), dollars(fill.fee)]);
        row.cells[1].className = row.cells[2].className = "";
        return row;
      }));
      element("replayPrevious").disabled = step === 0;
      element("replayRestart").disabled = step === 0;
      element("replayNext").disabled = last;
      const leave = new URLSearchParams();
      if (Object.keys(studies).length > 1) leave.set("study", study);
      if (picked) leave.set("strategy", picked);
      if (date) leave.set("date", date);
      element("replayLeave").href = "?" + leave + (date ? "#ledger" : "");
      element("replayBack").href = "?" + leave + "#dashboardView";
    }
    const go = target => {
      const next = Math.max(0, Math.min(days.length, target));
      if (next === step) return;
      const previousFocus = document.activeElement;
      step = next; draw(); address();
      // Edge can move focus to the body immediately when draw() disables the active button.
      if (previousFocus && previousFocus.disabled) (step === 0 ? element("replayNext") : element("replayPrevious")).focus();
    };
    element("replayNext").onclick = () => go(step + 1);
    element("replayPrevious").onclick = () => go(step - 1);
    element("replayRestart").onclick = () => go(0);
    document.addEventListener("keydown", event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || /^(SELECT|INPUT|TEXTAREA)$/.test(event.target.tagName)) return;
      if (event.key === "ArrowRight") { go(step + 1); event.preventDefault(); }
      else if (event.key === "ArrowLeft") { go(step - 1); event.preventDefault(); }
      else if (event.key === "Home") { go(0); event.preventDefault(); }
    });
    const chooser = element("replayStudySelect");
    chooser.replaceChildren(...Object.entries(studies).map(([key, entry]) => new Option(entry.title, key)));
    chooser.value = study;
    element("replayStudyFilter").hidden = Object.keys(studies).length === 1;
    chooser.onchange = event => {
      study = event.target.value; models = studies[study].models; days = models.buy_hold.days.map(row => row.date);
      step = 0; draw(); address();
    };
    draw();
  }
  element("rankScope").value = ["month", "day"].includes(params.get("scope")) ? params.get("scope") : "all";

  function stockLink(symbol, date=day, anchor="stockDetails") {
    const query = new URLSearchParams({study, strategy:model, stock:symbol, date,
      scope:element("rankScope").value, rank:gainers ? "winners" : "losers"});
    if (rankBasis === "gap") query.set("basis", "gap");
    if (calendarMetric === "holding") query.set("calendar", "holding");
    return "?" + query + "#" + anchor;
  }

  function calendarQuery() {
    const query = new URLSearchParams({strategy: model, date: day});
    if (Object.keys(studies).length > 1) query.set("study", study);
    if (calendarMetric === "holding") query.set("calendar", "holding");
    if (rankBasis === "gap") query.set("basis", "gap");
    const scope = element("rankScope").value;
    if (scope !== "all") query.set("scope", scope);
    if (!gainers) query.set("rank", "losers");
    if (stock && Object.hasOwn(models[model].attribution, stock)) query.set("stock", stock);
    return query;
  }

  // Buy and hold's net for one stock on one date, found by date and symbol. null when holding has no such record,
  // so a missing benchmark day is never treated as a $0 day.
  const holdingIndex = {};
  function holdingStock(date, symbol) {
    const index = holdingIndex[study] ||= new Map(models.buy_hold.days.map(row => [row.date, new Map(row.stocks.map(s => [s.symbol, s.pnl]))]));
    const found = index.get(date)?.get(symbol);
    return found === undefined || found === null ? null : found;
  }
  function renderStockDetail() {
    const account = models[model];
    const show = stock !== null && Object.hasOwn(account.attribution, stock);
    element("stockDetails").hidden = !show;
    if (!show) return;
    const byMonth = element("rankScope").value === "month", byDay = element("rankScope").value === "day";
    const rows = [];
    let net = zero(), cost = zero(), hold = zero();
    let closingSale = false;
    let best = null, worst = null, bestGap = null, worstGap = null, unmatched = 0, missingOwn = 0;
    const relativeBasis = rankBasis === "gap";
    for (const session of account.days) {
      if (byMonth && !session.date.startsWith(month) || byDay && session.date !== day) continue;
      const position = session.stocks.find(s => s.symbol === stock);
      const fills = session.fills.filter(f => f.symbol === stock);
      if (relativeBasis && session.date === days.at(-1)) {
        closingSale = fills.some(f => f.session === "close") || Boolean(holdingDay(session.date)?.fills.some(f => f.session === "close" && f.symbol === stock));
      }
      const fee = fills.reduce((sum, fill) => sum + fill.fee, zero());
      if (position) net += position.pnl; else missingOwn++;
      cost += fee;
      const benchmark = holdingStock(session.date, stock), difference = !position || benchmark === null ? null : position.pnl - benchmark;
      if (benchmark === null) unmatched += 1; else hold += benchmark;
      if (difference !== null && difference > (bestGap?.gap ?? 0)) bestGap = {date:session.date, gap:difference, own:position.pnl, held:benchmark};
      if (difference !== null && difference < (worstGap?.gap ?? 0)) worstGap = {date:session.date, gap:difference, own:position.pnl, held:benchmark};
      if (position && position.pnl > (best?.pnl ?? 0)) best = {date:session.date, pnl:position.pnl};
      if (position && position.pnl < (worst?.pnl ?? 0)) worst = {date:session.date, pnl:position.pnl};
      const link = document.createElement("a");
      link.href = stockLink(stock, session.date, "ledger");
      link.textContent = session.date;
      const executions = fills.map(f => (f.shares > 0 ? "Bought " : "Sold ") +
        Math.abs(f.shares) + " at " + dollars(f.price) + " (" + f.session + ")").join(", ");
      rows.push(tableRow([link, executions || "—", position ? position.shares : "Not saved", position ? dollars(position.pnl + fee, true) : "Not saved",
        dollars(fee), position ? dollars(position.pnl, true) : "Not saved"].concat(relativeBasis ? [benchmark === null ? "Not saved" : dollars(benchmark, true), difference === null ? "—" : dollars(difference, true)] : [])));
    }
    const comparable = unmatched === 0 && missingOwn === 0;
    const ownNet = missingOwn ? "Unavailable" : dollars(net, true);
    const ownGross = missingOwn ? "Unavailable" : dollars(net + cost, true);
    const holdingNet = unmatched ? "Unavailable" : dollars(hold, true);
    element("stockTitle").textContent = stock + (relativeBasis ? " contribution to the gap versus holding" : " contribution");
    element("stockGapBox").hidden = !relativeBasis;
    element("stockGap").textContent = comparable ? dollars(net - hold, true) : "Unavailable";
    element("stockGap").className = comparable ? color(net - hold) : "";
    document.querySelectorAll("#stockDaysTable .gapcol").forEach(cell => { cell.hidden = !relativeBasis; });
    const gapMoves = element("stockGapMoves"), gapNote = element("stockGapNote"), totals = element("stockDaysTotal");
    gapMoves.hidden = gapNote.hidden = totals.hidden = !relativeBasis;
    gapMoves.replaceChildren(); totals.replaceChildren();
    if (relativeBasis) {
      for (const [label, move, empty] of [["Largest daily addition to the gap", bestGap, "No day added to the gap."], ["Largest daily subtraction from the gap", worstGap, "No day subtracted from the gap."]]) {
        if (!move) { gapMoves.append((comparable ? empty : empty.replace("No day", "No comparable day")) + " "); continue; }
        const link = document.createElement("a");
        link.href = stockLink(stock, move.date, "ledger");
        link.textContent = dateLabel(move.date);
        gapMoves.append(label + (comparable ? "" : " among comparable days") + ": " + dollars(move.gap, true) + " on ", link, " (" + labels[model] + " " + dollars(move.own, true) + ", buy and hold " + dollars(move.held, true) + "). ");
      }
      gapMoves.dataset.best = bestGap ? bestGap.date : ""; gapMoves.dataset.worst = worstGap ? worstGap.date : "";
      const ranked = element("ranks").dataset.basis === "gap" && stockGaps[stock] !== undefined ? stockGaps[stock] : null;
      const ties = comparable && (ranked === null || ranked === net - hold);
      gapNote.dataset.ties = String(ties); gapNote.dataset.comparable = String(comparable);
      gapNote.textContent = missingOwn ? labels[model] + " is missing a position record for " + stock + " in this period. Its net P&L and the difference from holding are unavailable."
        : !comparable
        ? "Buy and hold has no saved record for " + stock + " on " + unmatched + (unmatched === 1 ? " day" : " days") + " in this period. Those days show “Not saved”, and no total or gap is given, because treating a missing benchmark day as $0 would invent a gain or a loss."
        : ties ? "The daily differences below add to " + dollars(net - hold, true) + ", the gap shown for " + stock + ". Net P&L includes order fees" + (closingSale ? ", including fees on sales at the final close." : ".")
        : "The daily differences add to " + dollars(net - hold, true) + ", which is not the " + dollars(ranked, true) + " shown for " + stock + " in the list. Treat both with care.";
      const total = tableRow(["Total", "", "", ownGross, dollars(cost), ownNet, holdingNet, comparable ? dollars(net - hold, true) : "Unavailable"]);
      total.cells[0].scope = "row"; totals.append(total);
    }
    element("stockPeriod").textContent = labels[model] + " · " + (byDay ? dateLabel(day) : byMonth ? element("monthTitle").textContent : studies[study].title);
    element("stockGross").textContent = ownGross;
    element("stockFees").textContent = dollars(cost);
    element("stockNet").textContent = ownNet;
    element("stockHolding").textContent = holdingNet;
    element("stockSession").hidden = !byDay;
    if (byDay) renderStockSession(account);
    const moves = element("stockMoves");
    moves.replaceChildren();
    for (const [label, move, empty] of [["Largest daily gain", best, "No gaining days."], ["Largest daily loss", worst, "No losing days."]]) {
      if (!move) { moves.append(empty + " "); continue; }
      const link = document.createElement("a");
      link.href = stockLink(stock, move.date, "ledger");
      link.textContent = dateLabel(move.date);
      moves.append(label + " of " + dollars(move.pnl, true) + " on ", link, ". ");
    }
    element("stockDays").replaceChildren(...rows);
  }

  function tableRow(values) {
    const row = document.createElement("tr");
    values.forEach((value, index) => {
      const cell = row.insertCell();
      if (index > 0) cell.className = "num";
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value;
    });
    return row;
  }
  function stockPriceMoves(prior, position, openingShares) {
    if (!position || position.open == null) return null;
    const carried = prior ? prior.shares : 0, working = carried + openingShares;
    if (!Number.isSafeInteger(carried) || !Number.isSafeInteger(working) || carried < 0 || working < 0) return null;
    if ((carried && prior.close == null) || (working && position.close == null)) return null;
    const count = shares => studies[study].exact ? BigInt(shares) : shares;
    return {carried, working, overnight: carried ? count(carried) * (position.open - prior.close) : zero(),
            session: working ? count(working) * (position.close - position.open) : zero()};
  }
  function renderStockSession(account) {
    const index = account.days.findIndex(row => row.date === day), today = account.days[index];
    const pos = today?.stocks.find(p => p.symbol === stock);
    const prior = index > 0 ? account.days[index - 1].stocks.find(p => p.symbol === stock) : null;
    const fills = today?.fills.filter(f => f.symbol === stock) || [];
    const opening = fills.filter(f => f.session === "open").reduce((n, f) => n + f.shares, 0);
    const moves = index > 0 && !prior ? null : stockPriceMoves(prior, pos, opening);
    const fees = fills.reduce((n, f) => n + f.fee, zero());
    const state = !moves || pos.pnl == null ? "missing"
      : moves.overnight + moves.session - fees === pos.pnl ? "ready" : "mismatch";
    const note = element("stockSessionNote");
    element("stockSession").dataset.state = state;
    element("stockSessionAmounts").hidden = state !== "ready";
    if (state !== "ready") {
      note.textContent = state === "missing" ? "A price or position record needed for this split is missing."
        : "The price moves and fees disagree with the saved stock contribution.";
      return;
    }
    for (const [id, amount] of [["stockOvernight", moves.overnight], ["stockIntraday", moves.session]]) {
      element(id).textContent = dollars(amount, true);
      element(id).className = color(amount);
    }
    const math = (shares, start, end) => shares + (shares === 1 ? " share" : " shares") + " × (" + dollars(end) + " − " + dollars(start) + ")";
    element("stockOvernightMath").textContent = moves.carried ? math(moves.carried, prior.close, pos.open)
      : "No shares carried into the open.";
    element("stockIntradayMath").textContent = moves.working ? math(moves.working, pos.open, pos.close)
      : "No shares held after the opening orders.";
    note.textContent = fills.length ? fills.length + (fills.length === 1 ? " filled order cost " : " filled orders cost ") + dollars(fees) +
      (fills.some(f => f.session === "close") ? ", including the final sale." : ".")
      : "No orders filled for " + stock + " on this day.";
  }
  // One day of one account split into the overnight move, the open-to-close move and fees, from the embedded
  // holdings, fills and open and close prices. Null when this study was saved without opening prices.
  function daySplit(account, index) {
    const today = account.days[index], before = index ? account.days[index - 1] : null;
    if (today.stocks.some(position => position.open === undefined || position.open === null)) return null;
    const held = new Map(before ? before.stocks.map(position => [position.symbol, position]) : []);
    const opening = new Map();
    for (const fill of today.fills) if (fill.session === "open") opening.set(fill.symbol, (opening.get(fill.symbol) || 0) + fill.shares);
    let overnight = zero(), session = zero(), fees = zero();
    for (const position of today.stocks) {
      const moves = stockPriceMoves(held.get(position.symbol), position, opening.get(position.symbol) || 0);
      if (!moves) return null;
      overnight += moves.overnight;
      session += moves.session;
    }
    for (const fill of today.fills) fees += fill.fee;
    const net = overnight + session - fees;
    return {overnight, session, fees, net, reconciles: net === today.pnl, orders: today.fills.length,
            carried: [...held.values()].some(position => position.shares), last: index === account.days.length - 1,
            closing: today.fills.filter(fill => fill.session === "close").length};
  }
  function renderDaySplit() {
    const index = days.indexOf(day), own = daySplit(models[model], index), holding = daySplit(models.buy_hold, index);
    const available = Boolean(own && holding), same = model === "buy_hold";
    element("daySplitBox").hidden = !available;
    element("daySplitHelp").hidden = !available;
    element("daySplitNote").hidden = !available;
    element("daySplitMissing").hidden = available;
    element("daySplit").dataset.available = String(available);
    if (!available) {
      const missingOpen = [models[model], models.buy_hold].some(account => account.days[index].stocks.some(position => position.open == null));
      element("daySplitMissing").textContent = (missingOpen ? "Opening prices were not saved" : "A closing price needed for this calculation was not saved") +
        " in this report. The recorded daily net result, fills and fees are available in the day ledger.";
      return;
    }
    element("daySplitOwn").textContent = labels[model];
    for (const id of ["daySplitHoldingHead", "daySplitGapHead"]) element(id).hidden = same;
    for (const [key, field, cost] of [["Overnight","overnight",false],["Session","session",false],["Fees","fees",true],["Net","net",false]]) {
      const cells = {Own: own[field], Holding: holding[field], Gap: own[field] - holding[field]};
      for (const [suffix, value] of Object.entries(cells)) {
        const cell = element("daySplit" + key + suffix);
        cell.hidden = same && suffix !== "Own";
        cell.textContent = cost && suffix !== "Gap" ? dollars(value) : dollars(value, true);
        cell.className = "num " + (cost ? "" : color(value));
      }
    }
    const notes = [];
    if (!own.reconciles || !holding.reconciles) notes.push("These components do not add up to the day’s change in closing equity. Treat this day’s split as unreliable.");
    if (!index) notes.push("First scored day: the account starts with no shares, so there is no overnight move.");
    if (!own.orders && own.carried) notes.push(labels[model] + " placed no orders on this day. Its " + dollars(own.net, true) + " comes only from price changes in shares it already held.");
    else if (!own.orders) notes.push(labels[model] + " placed no orders and held no shares on this day.");
    if (own.last) notes.push(own.closing ? "Final day: the shares were held through this last session and sold at its close, so the open-to-close move is counted before the sale and the closing sale’s fees are included (" + own.closing + (own.closing === 1 ? " closing order)." : " closing orders).")
      : "Final day: " + labels[model] + " had no shares left to sell at the close.");
    element("daySplitNote").textContent = notes.join(" ");
    element("daySplitNote").dataset.state = !own.reconciles || !holding.reconciles ? "mismatch" : !own.orders ? "no-orders" : own.last ? "final" : !index ? "first" : "";
  }
  function renderDay() {
    standingLinks();
    const current = models[model].days.find(row => row.date === day);
    renderDaySplit();
    renderClosingPnl(current);
    renderSellAll(current);
    element("dayTitle").textContent = dateLabel(day);
    const fillCount = current.fills.length;
    if (element("exerciseLink")) element("exerciseLink").setAttribute("aria-label", "Opening exercise for " + labels[model] + " on " + dateLabel(day));
    const relative = calendarMetric === "holding", dayGap = versusHolding(current);
    element("calendarDaySummary").textContent = relative
      ? [shortDate(day), dayGap === null ? "no buy-and-hold record for this day" : dollars(dayGap, true) + " versus buy and hold (" + standing(dayGap).split(" ")[0] + ")",
        fillCount + (fillCount === 1 ? " fill" : " fills")].join(" · ")
      : [shortDate(day), dollars(current.pnl, true), fillCount + (fillCount === 1 ? " fill" : " fills")].join(" · ");
    element("calendarDaySummary").dataset.metric = calendarMetric;
    element("calendarRelative").hidden = !relative;
    if (relative) {
      const other = holdingDay(day);
      element("calendarOwnLabel").textContent = labels[model] + ", " + shortDate(day);
      for (const [id, value] of [["calendarOwn", current.pnl], ["calendarBenchmark", other ? other.pnl : null], ["calendarGap", dayGap]]) {
        element(id).textContent = value === null ? "Not saved" : dollars(value, true);
        element(id).className = value === null ? "" : color(value);
      }
      if (dayGap !== null) element("calendarGap").textContent += " (" + standing(dayGap) + ")";
    }
    element("delta").textContent = dollars(current.pnl, true);
    element("delta").className = "daynet "+color(current.pnl);
    const invested = current.cash == null ? null : current.equity - current.cash;
    for (const [id, value] of Object.entries({cash:current.cash, equity:current.equity, invested})) {
      element(id).textContent = value == null ? "Unavailable" : dollars(value);
    }
    const requested = current.stocks.filter(stock => stock.allocated !== null);
    const partial = requested.filter(stock => stock.allocated < 10);
    element("allocation").textContent = dollars(current.buying_cash)+" available after opening sales. "+
      (requested.length ? requested.length+(requested.length===1?" stock requested shares. ":" stocks requested shares.")+partial.length+" received fewer than ten." : "No stocks requested a new position.");
    const fills = current.fills.map(fill => {
      const item = document.createElement("li");
      item.textContent = (fill.shares > 0 ? "Bought " : "Sold ")+Math.abs(fill.shares)+" "+fill.symbol+" at "+dollars(fill.price)+
        " ("+fill.session+") · "+dollars(fill.fee)+" fee";
      return item;
    });
    if (!fills.length) {
      const item = document.createElement("li"); item.textContent = "No fills"; fills.push(item);
    }
    element("fillList").replaceChildren(...fills);
    const selected = current.stocks.find(position => position.symbol === stock);
    const note = element("selectedContribution");
    note.hidden = !selected;
    if (selected) {
      const link = document.createElement("a");
      link.href = "#stockDetails";
      link.textContent = "View " + stock + " across the selected period";
      note.replaceChildren(stock + " contributed " + dollars(selected.pnl, true) + " to this day’s portfolio P&L. ", link);
    }
    element("positions").replaceChildren(...current.stocks.map(position => tableRow([
      position.symbol, position.target ? "Long" : "Flat", position.allocated ?? "—", position.shares,
      dollars(position.value), dollars(position.pnl, true)
    ])));
    element("days").querySelectorAll("button").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.day === day)));
    renderWhy();
    renderExercise();
  }

  // ---- Why a stock was bought, sold, held or left in cash on the selected day.
  // The signal is recomputed from the closes up to the previous session only (the warm-up closes saved with the
  // study, then the scored closes before this day) and shown only when it equals the target the engine saved.
  const times = (count, amount) => typeof amount === "bigint" ? BigInt(count) * amount : count * amount;
  const signalCache = {};
  // Each stock's closes strictly before an open, oldest first: whatever warm-up closes were saved for it (all eleven,
  // fewer, or none on an older report), then the scored closes. Nothing is assumed about a close that was not saved.
  function signalSeries() {
    const cached = signalCache[study];
    if (cached) return cached;
    const warm = studies[study].warm, series = {};
    const warmDates = warm && Array.isArray(warm.dates) ? warm.dates : [];
    for (const symbol of Object.keys(models.buy_hold.attribution)) {
      const saved = warm && warm.closes && Array.isArray(warm.closes[symbol]) ? warm.closes[symbol] : [];
      // A saved list lines up with the end of the warm-up dates; null marks a session whose close was not saved.
      // Only the unbroken run of closes that ends at the last warm-up session can feed a signal.
      const usable = saved.length <= warmDates.length ? saved : [];     // closes without their dates are not used
      const kept = usable.slice(usable.lastIndexOf(null) + 1);
      series[symbol] = {warm: kept.length, dates: warmDates.slice(warmDates.length - kept.length), closes: kept.slice()};
    }
    for (const row of models.buy_hold.days) {
      const closes = new Map(row.stocks.map(position => [position.symbol, position.close]));
      for (const [symbol, history] of Object.entries(series)) {
        history.dates.push(row.date);
        history.closes.push(closes.get(symbol) ?? null);
      }
    }
    return signalCache[study] = series;
  }
  // sum of five closes divided by five, exactly: one more decimal place than the prices
  function fifthText(sum) {
    const tenths = BigInt(sum) * 2n, unit = BigInt(unitOf()) * 10n, places = String(unit).length - 1;
    const fraction = String(tenths % unit).padStart(places, "0").replace(/0+$/, "").padEnd(2, "0");
    return "$" + String(tenths / unit).replace(/\B(?=(\d{3})+$)/g, ",") + "." + fraction;
  }
  const whyNeeds = {momentum1: 2, sma5: 5, breakout10: 11};
  function consecutiveCloses(prices, end, need) {
    const window = prices.slice(Math.max(0, end - need), end);
    return window.length - window.lastIndexOf(null) - 1;
  }
  // {standing} for buy and hold; {missing} when too few earlier closes were saved; otherwise the dated signal.
  function whySignal(symbol, index) {
    if (model === "buy_hold") return {standing:true, long:true, inputs:"There is nothing to compute: buy and hold wants to own every stock from the first scored open to the end, whatever the prices did."};
    const own = signalSeries()[symbol], count = own.warm + index, last = count - 1;        // closes strictly before this open
    const closes = own.closes, date = last >= 0 ? own.dates[last] : null, need = whyNeeds[model];
    const have = consecutiveCloses(closes, count, need);
    if (have < need) return {missing:{need, have, warm:Math.max(0, have - index)}, date};
    const latest = closes[last], on = d => shortDate(d);
    if (model === "momentum1") {
      const before = closes[last - 1], word = latest > before ? "above" : latest < before ? "below" : "equal to";
      return {date, long: latest > before, inputs: symbol + " closed at " + dollars(latest) + " on " + on(date) + ", " + word + " its close of " +
        dollars(before) + " on " + on(own.dates[last - 1]) + (latest === before ? ". An equal close counts as flat." : ".")};
    }
    if (model === "sma5") {
      const five = closes.slice(last - 4, last + 1), sum = five.reduce((a, b) => a + b), scaled = times(5, latest);
      const word = scaled > sum ? "above" : scaled < sum ? "below" : "equal to";
      return {date, long: scaled > sum, inputs: symbol + " closed at " + dollars(latest) + " on " + on(date) + ", " + word + " the " + fifthText(sum) +
        " average of its last five closes (" + five.map(value => dollars(value)).join(", ") + " from " + on(own.dates[last - 4]) + " to " + on(date) + ")" +
        (scaled === sum ? ". Equal counts as flat." : ".")};
    }
    const prior = closes.slice(last - 10, last), high = prior.reduce((a, b) => a > b ? a : b), low = prior.reduce((a, b) => a < b ? a : b);
    const span = " over the ten sessions from " + on(own.dates[last - 10]) + " to " + on(own.dates[last - 1]);
    if (latest > high) return {date, long:true, inputs: symbol + " closed at " + dollars(latest) + " on " + on(date) + ", above its highest close of " + dollars(high) + span + "."};
    if (latest < low) return {date, long:false, inputs: symbol + " closed at " + dollars(latest) + " on " + on(date) + ", below its lowest close of " + dollars(low) + span + "."};
    // Inside the range the rule keeps its previous target: the one saved for the previous open, or flat before the first open.
    const before = index ? models[model].days[index - 1].stocks.find(s => s.symbol === symbol)?.target : false;
    if (before == null) return {missingTarget:true, date};
    return {date, long: before, inputs: symbol + " closed at " + dollars(latest) + " on " + on(date) + ", inside its range of " + dollars(low) + " to " + dollars(high) + span +
      ", so the rule kept the target it already had: " + (before ? "long." : "flat.")};
  }
  const whyRules = {
    buy_hold: "Buy and hold is the benchmark. Its target is always long.",
    momentum1: "One-day momentum wants to own a stock only when its latest close is strictly above the close before it.",
    sma5: "Five-close average wants to own a stock only when its latest close is strictly above the average of its last five closes, the latest included.",
    breakout10: "Ten-close breakout turns long when the latest close is strictly above all ten closes before it, turns flat when it is strictly below all ten, and otherwise keeps its previous target. It starts flat."
  };
  // Replays the fixed allocation for this open: one share at a time, in label order, the first share also needing the fee.
  function whyAllocation(current, fee, cap) {
    const asking = current.stocks.filter(position => position.allocated !== null).sort((a, b) => a.symbol < b.symbol ? -1 : 1);
    if (fee === null || asking.some(position => position.open == null)) return null;
    let cash = current.buying_cash;
    const got = {}, seen = {};
    for (const position of asking) got[position.symbol] = 0;
    for (let granted = true; granted;) {
      granted = false;
      for (const position of asking) {
        if (got[position.symbol] >= cap) continue;
        const cost = position.open + (got[position.symbol] === 0 ? fee : zero());
        if (!seen[position.symbol]) seen[position.symbol] = {first: cash};
        if (cost <= cash) { cash -= cost; got[position.symbol] += 1; granted = true; }
        else if (seen[position.symbol].refused === undefined) seen[position.symbol].refused = cash;
      }
    }
    if (asking.some(position => got[position.symbol] !== position.allocated)) return null;
    return {seen, count: asking.length, order: asking.map(position => position.symbol)};
  }
  function whyCase(symbol, index) {
    const account = models[model], current = account.days[index], position = current.stocks.find(s => s.symbol === symbol);
    const before = index ? account.days[index - 1].stocks.find(s => s.symbol === symbol)?.shares : 0;
    const fills = current.fills.filter(fill => fill.symbol === symbol);
    const bought = fills.find(fill => fill.session === "open" && fill.shares > 0), sold = fills.find(fill => fill.session === "open" && fill.shares < 0);
    const closing = fills.find(fill => fill.session === "close");
    const outcome = before == null ? "missing" : sold ? "sold" : bought ? (position.allocated !== null && position.allocated < (studies[study].cap || 10) ? "partial" : "bought")
      : position.allocated === 0 ? "unfilled" : before > 0 ? "held" : "cash";
    return {position, before, bought, sold, closing, outcome, afterOpen: before == null ? null : before + (bought ? bought.shares : 0) + (sold ? sold.shares : 0)};
  }
  // A plain-text exercise for the selected strategy and open. It is built only from what was known before any order
  // at that open: the previous close's cash and shares, this open's prices, strictly earlier closes and, for the
  // breakout's carry rule, the targets saved for the previous open. Nothing from this day's targets, fills or close.
  function exerciseText(index) {
    const account = models[model], current = account.days[index], previous = index ? account.days[index - 1] : null;
    const need = model === "buy_hold" ? 0 : whyNeeds[model], missing = [];
    // Starting cash, cap and fee come only from what the report records as fixed before its first open: never from
    // a fill, a balance after sales or a default. A value that is not recorded makes the exercise unavailable.
    const saved = studies[study].config || {}, amountKind = studies[study].exact ? "bigint" : "number";
    const recorded = (value, least) => typeof value === amountKind && value >= least && (amountKind === "bigint" || Number.isSafeInteger(value)) ? value : null;
    const fee = recorded(saved.fee ?? studies[study].fee, 0);
    const capGiven = saved.cap ?? studies[study].cap, cap = Number.isInteger(capGiven) && capGiven > 0 ? capGiven : null;
    const start = recorded(saved.start, 1);
    const symbols = current.stocks.map(position => position.symbol).sort((a, b) => a < b ? -1 : a > b ? 1 : 0);
    const series = signalSeries(), opens = {}, held = {}, before = {}, closes = {};
    if (fee === null) missing.push("the order fee is not recorded in this report");
    if (cap === null) missing.push("the share cap is not recorded in this report");
    if (!previous && start === null) missing.push("the starting cash is not recorded in this report");
    if (previous && typeof previous.cash !== amountKind) missing.push("the cash at the previous close is not saved");
    for (const symbol of symbols) {
      const open = current.stocks.find(position => position.symbol === symbol).open;
      if (open === undefined || open === null) missing.push(symbol + " has no saved opening price for this day");
      opens[symbol] = open;
      const last = previous ? previous.stocks.find(position => position.symbol === symbol) : null;
      if (previous && !(last && Number.isInteger(last.shares) && last.shares >= 0)) missing.push(symbol + " has no saved holding for the previous session");
      if (previous && model === "breakout10" && !(last && typeof last.target === "boolean")) missing.push(symbol + " has no saved target for the previous open");
      held[symbol] = last ? last.shares : 0;
      before[symbol] = last ? last.target : false;
      const own = series[symbol], count = own.warm + index;
      const have = consecutiveCloses(own.closes, count, need);
      if (have < need) missing.push(symbol + " has " + have + " of the " + need + " earlier closes this rule needs");
      else closes[symbol] = {dates: own.dates.slice(count - need, count), prices: own.closes.slice(count - need, count).map(close => dollars(close))};
    }
    if (missing.length) return {missing};
    const pad = Math.max(...symbols.map(symbol => symbol.length)), name = symbol => symbol.padEnd(pad);
    const cash = previous ? previous.cash : start;
    const feeText = dollars(fee), lines = [];
    lines.push("PaperArena opening exercise (paper simulation)", "Strategy: " + labels[model], "Open of: " + current.date,
      "Everything below was known before any order at this open. Nothing from later is included.", "",
      "ACCOUNT BEFORE ANY ORDER", "Cash: " + dollars(cash), "Shares held since the previous close:");
    for (const symbol of symbols) lines.push("  " + name(symbol) + "  " + held[symbol]);
    lines.push("", "OPENING PRICES ON " + current.date);
    for (const symbol of symbols) lines.push("  " + name(symbol) + "  " + dollars(opens[symbol]));
    lines.push("");
    if (need) {
      lines.push("EARLIER CLOSES, OLDEST FIRST (the last " + need + " before this open)");
      const shared = closes[symbols[0]].dates.join(" ");
      if (symbols.every(symbol => closes[symbol].dates.join(" ") === shared)) {
        lines.push("Dates: " + shared);
        for (const symbol of symbols) lines.push("  " + name(symbol) + "  " + closes[symbol].prices.join("  "));
      } else {            // stocks with different sessions: every close carries its own date
        for (const symbol of symbols) lines.push("  " + name(symbol) + "  " + closes[symbol].dates.map((date, k) => date + " " + closes[symbol].prices[k]).join("  "));
      }
      lines.push("");
    } else lines.push("EARLIER CLOSES", "  None are needed: this rule does not look at prices.", "");
    if (model === "breakout10") {
      lines.push(previous ? "TARGETS THE RULE HAD FOR THE PREVIOUS OPEN (" + previous.date + ")" : "TARGETS THE RULE HAD BEFORE THIS FIRST OPEN");
      for (const symbol of symbols) lines.push("  " + name(symbol) + "  " + (before[symbol] ? "long" : "flat"));
      lines.push("");
    }
    const rule = {
      buy_hold: "Target: long for every stock, at every open.",
      momentum1: "Target: long if the latest close is strictly above the close before it. Otherwise flat. Equal is flat.",
      sma5: "Target: long if the latest close is strictly above the average of the last five closes, the latest included. Otherwise flat. Equal is flat.",
      breakout10: "Target: long if the latest close is strictly above all ten closes before it. Flat if it is strictly below all ten. Otherwise keep the previous target listed above."
    }[model];
    lines.push("RULES", "1. " + rule,
      "2. Exits first. Every stock with a flat target and shares held is sold in full at its opening price. Each sale is one order and pays the " + feeText + " fee. The proceeds can be spent in step 4.",
      "3. Requests. Every stock with a long target and no shares held asks for " + cap + " shares. A stock that already holds shares gets no order, even if it holds fewer than " + cap + ". Positions are never topped up.",
      "4. Round robin. Take the asking stocks in ticker order as listed above. Each pass gives every asking stock at most one share at its opening price. A stock's first share also needs the " + feeText + " fee, charged once per filled order. A stock that cannot pay for its next share gets nothing in that pass. Repeat passes until a whole pass gives no share. No stock goes above " + cap + " shares.",
      "5. A long target with shares held, or a flat target with no shares, means no order and no fee.", "",
      "WORK OUT, FOR THIS OPEN",
      "a. The target of each stock.", "b. Each sale: shares, proceeds and fee.", "c. Which stocks ask for shares.",
      "d. Shares filled for each asking stock, and each fee.", "e. Total fees paid at this open.",
      "f. Shares of each stock held once the opening orders are done.", "g. Cash left once the opening orders are done.");
    return {text: lines.join("\n") + "\n"};
  }
  function renderExercise() {
    const box = element("exercise");
    if (!box) return;
    const made = exerciseText(days.indexOf(day)), area = element("exerciseText"), copy = element("exerciseCopy");
    element("exerciseStatus").textContent = "";
    box.dataset.state = made.text ? "ready" : "unavailable";
    area.hidden = !made.text; copy.disabled = !made.text;
    area.value = made.text || "";
    area.setAttribute("aria-label", "Opening exercise for " + labels[model] + " on " + dateLabel(day));
    element("exerciseNote").textContent = made.text
      ? "This text holds only what was known before the " + shortDate(day) + " open: no targets for today, no fills, no close and nothing later. The rest of this dashboard shows the completed run, including the answer."
      : "No exercise can be written for this open, because a required input is missing: " + made.missing.join("; ") + ". Nothing has been filled in or guessed.";
  }
  function copyExercise() {
    const area = element("exerciseText"), status = element("exerciseStatus");
    const manual = () => {
      area.focus(); area.select();
      let done = false;
      try { done = document.execCommand("copy"); } catch (error) { done = false; }
      status.textContent = done ? "Copied." : "The text is selected. Press Ctrl+C (Cmd+C on a Mac) to copy it.";
    };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(area.value).then(() => { status.textContent = "Copied."; }, manual);
    else manual();
  }
  const whyLabels = {bought:"bought", partial:"bought fewer than asked", unfilled:"asked to buy, got no shares", held:"held, no order", sold:"sold", cash:"held no shares", missing:"previous holding unavailable"};
  function renderWhy() {
    const index = days.indexOf(day), account = models[model], current = account.days[index], last = index === days.length - 1;
    const symbols = current.stocks.map(position => position.symbol), picker = element("whyStock");
    if (!symbols.includes(whyPick)) whyPick = symbols.includes(stock) ? stock : null;
    if (whyPick === null) {
      const active = current.stocks.find(position => position.allocated !== null || current.fills.some(fill => fill.symbol === position.symbol));
      whyPick = (active || current.stocks[0]).symbol;
    }
    picker.replaceChildren(...symbols.map(symbol => {
      const found = whyCase(symbol, index);
      return new Option(symbol + " · " + whyLabels[found.outcome] + (found.closing ? ", then sold at the final close" : ""), symbol);
    }));
    picker.value = whyPick;
    const symbol = whyPick, found = whyCase(symbol, index), position = found.position, cap = studies[study].cap || 10;
    const fee = studies[study].fee ?? account.days.find(row => row.fills.length)?.fills[0].fee ?? null;
    const feeText = fee === null ? "the order fee" : "the " + dollars(fee) + " fee";
    const box = element("whyBox");
    box.dataset.outcome = found.outcome; box.dataset.stock = symbol; box.dataset.final = String(Boolean(found.closing));
    element("whyTitle").textContent = symbol + " on " + dateLabel(day) + ": " + whyLabels[found.outcome] + (found.closing ? ", then sold at the final close" : "") + ".";
    // 1. the signal, from the previous session's close
    const signal = whySignal(symbol, index), saved = position.target ? "long" : "flat";
    const meaning = position.target ? "long, meaning own shares" : "flat, meaning hold no shares of " + symbol;
    let state = "ok", basis = ".";
    element("whyRule").textContent = whyRules[model];
    if (signal.standing && !position.target) {
      state = "mismatch";
      element("whySignalHead").textContent = "1. Standing rule";
      element("whyInputs").textContent = "Buy and hold calls for owning shares at every open. The saved target for this open disagrees with that rule.";
    } else if (signal.standing) {
      element("whySignalHead").textContent = "1. Standing rule";
      element("whyInputs").textContent = signal.inputs;
      basis = ". Buy and hold keeps this target at every open; no price sets it.";
    } else if (signal.missingTarget) {
      state = "unavailable";
      element("whySignalHead").textContent = "1. Signal from the previous close";
      element("whyInputs").textContent = "The price stayed inside its ten-close range. The earlier target carried forward by the breakout rule is missing from this report.";
    } else if (signal.missing) {
      state = "unavailable";
      const gap = signal.missing, plural = n => n + (n === 1 ? " close" : " closes");
      element("whySignalHead").textContent = signal.date ? "1. Signal from the close of " + dateLabel(signal.date) : "1. Signal from the previous close";
      element("whyInputs").textContent = "This rule needs the last " + plural(gap.need) + " of " + symbol + " before this open. Only " + gap.have + (gap.have === 1 ? " is" : " are") +
        " saved with this report" + (gap.warm ? ", " + gap.warm + " of them from before the scored period" : ", and none from before the scored period") +
        ", so the prices behind this signal cannot be shown. The saved target itself is shown below.";
    } else if (signal.long !== position.target) {
      state = "mismatch";
      element("whySignalHead").textContent = "1. Signal from the close of " + dateLabel(signal.date);
      element("whyInputs").textContent = "Recomputing the rule from the saved closes does not give the target the simulator saved for this open, so no prices are shown as its reason. The saved target below is what the simulator acted on.";
    } else {
      const own = signalSeries()[symbol];
      element("whySignalHead").textContent = "1. Signal from the close of " + dateLabel(signal.date) + (index || !own.warm ? "" : " (the last warm-up session, before scoring began)");
      element("whyInputs").textContent = signal.inputs;
      basis = ", from closes up to " + shortDate(signal.date) + " only.";
    }
    box.dataset.signal = state;
    element("whyTarget").textContent = "Target for the " + shortDate(day) + " open: " + meaning + ". It was fixed before this day began" + basis;
    element("whyTarget").dataset.target = saved;
    // 2. what happened at this day's open
    element("whyOpenHead").textContent = "2. At the open on " + dateLabel(day);
    const open = position.open, at = price => price == null ? "" : " at " + dollars(price);
    const replay = position.allocated !== null ? whyAllocation(current, fee, cap) : null;
    const shares = n => n + (n === 1 ? " share" : " shares");
    let text;
    if (found.outcome === "missing") {
      text = "The previous share count is missing. The day ledger shows any orders that filled at this open.";
    } else if (found.outcome === "sold") {
      text = "The target was flat and the strategy held " + shares(found.before) + ", so it sold all of them at the open" + at(found.sold.price) + " and paid " + dollars(found.sold.fee) + " in fees. A flat target always exits in full.";
    } else if (found.outcome === "held") {
      let since = null;
      for (let k = index - 1; k >= 0 && since === null; k--) if (account.days[k].fills.some(fill => fill.symbol === symbol && fill.shares > 0)) since = account.days[k].date;
      text = "The target was long and the strategy already held " + shares(found.before) + (since ? ", bought on " + shortDate(since) : "") + ", so it did nothing: no order and no fee." +
        (found.before < cap ? " The position stays at " + found.before + " of a possible " + cap + ": a partly filled position is never topped up." : "");
    } else if (found.outcome === "cash") {
      text = "The strategy held no " + symbol + " shares. Its flat target called for no order and no fee.";
    } else {
      const sharing = replay && replay.count > 1 ? " " + dollars(current.buying_cash) + " was available after the opening sales, shared among " + replay.count + " stocks asking (" + replay.order.join(", ") + "), one share at a time in that order." :
        " " + dollars(current.buying_cash) + " was available after the opening sales.";
      const lead = "The target was long and the strategy held no " + symbol + " shares, so it asked for " + cap + " shares" + at(open) + " each." + sharing;
      if (found.outcome === "bought") {
        text = lead + " It received all " + cap + at(found.bought.price) + " and paid " + dollars(found.bought.fee) + " in fees.";
      } else if (found.outcome === "partial") {
        const left = replay && replay.seen[symbol].refused !== undefined ? " When the next share was due, " + dollars(replay.seen[symbol].refused) + " was left, less than the price of one more share." : "";
        text = lead + " It received " + found.bought.shares + " of " + cap + at(found.bought.price) + " and paid " + dollars(found.bought.fee) + " in fees." + left +
          " The position is held as it is; it is never topped up.";
      } else {
        const left = replay && open !== undefined && fee !== null ? " When its turn came, " + dollars(replay.seen[symbol].first) + " was left, and one share plus the fee needed " + dollars(open + fee) + "." : " There was not enough cash left for one share plus " + feeText + ".";
        text = lead + " It received none." + left + " No order was placed and no fee was paid. It asks again at the next open if its target is still long.";
      }
    }
    element("whyOpen").textContent = text;
    // 3. the close: only the last scored day trades there
    const close = element("whyClose");
    if (last) {
      close.textContent = found.closing ? "3. Last scored day: the " + shares(-found.closing.shares) + " held were sold at the final close at " + dollars(found.closing.price) + " with " + dollars(found.closing.fee) + " in fees. Every strategy must sell everything at the end; this sale is not a signal."
        : "3. Last scored day: no " + symbol + " shares were held at the close, so there was nothing to sell at the end.";
      close.textContent += " The target computed from this last close is never used.";
    } else {
      close.textContent = "3. After the open nothing else happened in " + symbol + " this day" + (found.afterOpen ? ": the " + shares(found.afterOpen) + " were simply held to the close" : "") +
        (position.close == null ? ". The closing price is missing from this report." :
          ". This day’s close of " + dollars(position.close) + " played no part in today’s decision; it only feeds the signal for the next open.");
    }
  }
  // "What happened to last month's top stock?" for the selected strategy and calendar month, from the embedded daily
  // stock contributions (net after fees). The prior leader is the stock with the largest net in the preceding calendar
  // month, the first alphabetically on a tie. Its rank in the selected month is a competition rank among all stocks,
  // zero and losing ones included, and the median is exact. Describes this account only.
  function lastLeader() {
    const account = models[model], symbols = Object.keys(account.attribution).sort();
    // Every session any strategy of this study records is expected of the selected strategy too.
    const expected = [...new Set(Object.values(models).flatMap(other => other.days.map(row => row.date)))].sort();
    const months = [...new Set(expected.map(d => d.slice(0, 7)))];
    if (months.length < 2) return {state: "single"};
    const [year, number] = month.split("-").map(Number);
    const prior = number === 1 ? (year - 1) + "-12" : year + "-" + String(number - 1).padStart(2, "0");
    if (months.indexOf(month) === 0) return {state: "first", prior};
    if (!months.includes(prior)) return {state: "gap", prior};
    const totals = wanted => {
      const sums = Object.fromEntries(symbols.map(symbol => [symbol, zero()]));
      const sessions = expected.filter(date => date.startsWith(wanted)), rows = account.days.filter(row => row.date.startsWith(wanted));
      for (const date of sessions) {
        const found = rows.filter(row => row.date === date);
        if (!found.length) return {state: "sessions", month: wanted, date};
        if (found.length > 1) return {state: "duplicate", month: wanted, date};
      }
      for (const row of rows) {
        const seen = new Set();
        for (const position of row.stocks) {
          if (seen.has(position.symbol)) return {state: "duplicate", month: wanted, date: row.date, symbol: position.symbol};
          seen.add(position.symbol);
        }
        for (const position of row.stocks) if (!(position.symbol in sums)) return {state: "incomplete", month: wanted, date: row.date, symbol: position.symbol};
        for (const symbol of symbols) {
          const position = row.stocks.find(entry => entry.symbol === symbol), value = position && position.pnl;
          if (value === undefined || value === null || typeof value !== typeof sums[symbol]) return {state: "incomplete", month: wanted, date: row.date, symbol};
          sums[symbol] += value;
        }
      }
      return {sums, from: sessions[0], to: sessions[sessions.length - 1], sessions: sessions.length,
        edge: wanted === months[0] ? "first" : wanted === months[months.length - 1] ? "last" : ""};
    };
    if (!symbols.length) return {state: "incomplete", prior, month: prior};
    const earlier = totals(prior), later = totals(month);
    if (!earlier.sums) return {...earlier, prior};
    if (!later.sums) return {...later, prior};
    const before = earlier.sums, now = later.sums;
    const best = symbols.reduce((top, symbol) => before[symbol] > top ? before[symbol] : top, before[symbols[0]]);
    const leaders = symbols.filter(symbol => before[symbol] === best), pick = leaders[0], value = now[pick];
    const sorted = symbols.map(symbol => now[symbol]).sort(order), count = sorted.length;
    const twiceMedian = sorted[Math.floor(count / 2)] + sorted[Math.floor((count - 1) / 2)];
    const top = sorted[count - 1];
    return {state: "ok", prior, pick, leaders, priorNet: best, net: value, rank: 1 + sorted.filter(other => other > value).length,
      tied: sorted.filter(other => other === value).length, count, twiceMedian, side: order(value + value, twiceMedian),
      nowLeaders: symbols.filter(symbol => now[symbol] === top), top, spans: {[prior]: earlier, [month]: later}};
  }
  // Half of a whole number of units as exact dollars: a median of an even number of stocks can fall on half a unit.
  function halfDollars(twice, signed) {
    const whole = BigInt(twice), unit = BigInt(unitOf()), positive = whole < 0n ? -whole : whole;
    if (positive % 2n === 0n) return dollars(typeof twice === "bigint" ? twice / 2n : twice / 2, signed);
    const places = String(unit).length, scaled = positive * 5n, base = unit * 10n;
    return (whole < 0n ? "−" : signed ? "+" : "") + "$" + String(scaled / base).replace(/\B(?=(\d{3})+$)/g, ",") + "." + String(scaled % base).padStart(places, "0");
  }
  function renderLastLeader() {
    const box = element("lastLeader");
    if (!box) return;
    const found = lastLeader(), ok = found.state === "ok";
    const monthName = m => new Intl.DateTimeFormat("en-US", {month:"long",year:"numeric",timeZone:"UTC"}).format(new Date(m+"-01T12:00:00Z"));
    const dayName = d => new Intl.DateTimeFormat("en-US", {month:"long",day:"numeric",year:"numeric",timeZone:"UTC"}).format(new Date(d+"T12:00:00Z"));
    box.hidden = found.state === "single";
    box.dataset.state = found.state;
    for (const key of ["pick", "rank", "tied", "count", "tie", "side", "problemDate", "problemStock", "priorPartial", "nowPartial"]) delete box.dataset[key];
    element("lastLeaderFigures").hidden = element("lastLeaderLinks").hidden = !ok;
    if (!ok) {
      if (found.date) box.dataset.problemDate = found.date;
      if (found.symbol) box.dataset.problemStock = found.symbol;
      const pair = found.state === "single" ? "" : monthName(month) + " cannot be ranked against " + monthName(found.prior) + ". Nothing is shown rather than a partial ranking; months that do not use " + monthName(found.month || found.prior) + " are unaffected.";
      element("lastLeaderText").textContent = found.state === "first" ? monthName(month) + " is the first month of this account, so there is no preceding month to take a leader from."
        : found.state === "gap" ? "This account has no sessions in " + monthName(found.prior) + ", the calendar month before " + monthName(month) + ", so the two months are not consecutive and no leader is carried over."
        : found.state === "sessions" ? "This report is damaged: " + labels[model] + " has no daily record for the session of " + dayName(found.date) + ", which other accounts in this study include. " + pair
        : found.state === "duplicate" ? "This report is damaged: " + (found.symbol ? found.symbol + " appears more than once in the record for " + dayName(found.date) : "the session of " + dayName(found.date) + " is recorded more than once") + ". " + pair
        : found.state === "incomplete" ? (found.date ? (found.symbol || "A stock") + " has no usable saved contribution on " + dayName(found.date) + ". " : "This account lists no stocks. ") + pair
        : "";
      return;
    }
    // The first and last months of an account may not cover the whole calendar month, so they are named by the dates included.
    const span = m => { const part = found.spans[m]; return part.edge ? "the " + part.sessions + (part.sessions === 1 ? " session" : " sessions") + " from " + dayName(part.from) + " to " + dayName(part.to) : monthName(m); };
    const name = labels[model], others = found.leaders.slice(1), tiedNow = found.tied - 1, stocks = found.count === 1 ? " stock" : " stocks";
    const edges = [found.prior, month].filter(m => found.spans[m].edge);
    Object.assign(box.dataset, {pick: found.pick, rank: found.rank, tied: found.tied, count: found.count, tie: String(others.length > 0), side: found.side,
      priorPartial: String(Boolean(found.spans[found.prior].edge)), nowPartial: String(Boolean(found.spans[month].edge))});
    const median = halfDollars(found.twiceMedian, true);
    element("lastLeaderText").textContent = "In " + span(found.prior) + " " + found.pick + " had the largest net contribution after fees in " + name + "’s account: " + dollars(found.priorNet, true) + "." +
      (others.length ? " It tied with " + others.join(", ") + " at that amount; the first in alphabetical order is used." : "") +
      " In " + span(month) + " " + found.pick + " contributed " + dollars(found.net, true) + " and ranked " + found.rank + " of " + found.count + stocks +
      (tiedNow ? ", level with " + tiedNow + (tiedNow === 1 ? " other stock" : " other stocks") + " at that rank" : "") + ". " +
      (found.count === 1 ? "It is the only stock in this account, so the median is its own " + median + "." : "The median stock contributed " + median + ", so " + found.pick + " was " +
      (found.side > 0 ? "above" : found.side < 0 ? "below" : "exactly at") + " the median.") + " " +
      (found.count === 1 ? "" : found.rank === 1 ? found.pick + " was " + (found.nowLeaders.length > 1 ? "level for first" : "first") + " again." : "The largest contribution in " + span(month) + " was " + found.nowLeaders.join(" and ") + " with " + dollars(found.top, true) + ".") +
      edges.map(m => " " + monthName(m) + " is the " + found.spans[m].edge + " month of this account. The report cannot confirm it covers the whole calendar month, so the dates included are given.").join("");
    const short = m => found.spans[m].edge ? " from " + dayName(found.spans[m].from) + " to " + dayName(found.spans[m].to) : " in " + monthName(m);
    element("lastLeaderPriorLabel").textContent = found.pick + short(found.prior);
    element("lastLeaderNowLabel").textContent = found.pick + short(month);
    for (const [id, text, value] of [["lastLeaderPrior", dollars(found.priorNet, true), found.priorNet], ["lastLeaderNow", dollars(found.net, true), found.net]]) { element(id).textContent = text; element(id).className = color(value); }
    element("lastLeaderRank").textContent = found.rank + " of " + found.count + (tiedNow ? " (tied)" : "");
    element("lastLeaderMedian").textContent = median;
    for (const [id, target] of [["lastLeaderPriorLink", found.prior], ["lastLeaderNowLink", month]]) {
      const query = new URLSearchParams({study, strategy: model, stock: found.pick, date: days.find(d => d.startsWith(target)), scope: "month"});
      element(id).href = "?" + query + "#stockDetails";
      element(id).textContent = "Inspect " + found.pick + " in " + monthName(target);
    }
  }
  function renderRanks() {
    const account=models[model];
    const monthOnly=element("rankScope").value==="month", dayOnly=element("rankScope").value==="day";
    const relative = rankBasis === "gap";
    // each stock's net P&L after fees over the chosen period, in one account
    const perStock = book => {
      if (!monthOnly && !dayOnly) return book.attribution;
      const found = {};
      for (const row of dayOnly ? book.days.filter(r => r.date === day) : book.days.filter(r => r.date.startsWith(month))) {
        for (const stock of row.stocks) found[stock.symbol] = (found[stock.symbol] ?? zero()) + stock.pnl;
      }
      return found;
    };
    const own = perStock(account), held = perStock(models.buy_hold), contributions = {}, unmatched = [];
    const inScope = account.days.filter(r => dayOnly ? r.date === day : monthOnly ? r.date.startsWith(month) : true);
    const records = new Map();
    if (relative) for (const session of inScope) {
      for (const position of session.stocks) records.set(position.symbol, (records.get(position.symbol) || 0) + 1);
    }
    for (const symbol of Object.keys(relative ? account.attribution : own)) {
      if (relative && (records.get(symbol) !== inScope.length || held[symbol] === undefined || inScope.some(r => holdingStock(r.date, symbol) === null))) {
        unmatched.push(symbol);
        continue;
      }
      contributions[symbol] = relative ? own[symbol] - held[symbol] : own[symbol];
    }
    stockGaps = relative ? contributions : {};
    const rows = Object.entries(contributions).filter(([,amount]) => gainers ? amount > 0 : amount < 0)
      .sort(([s,a],[t,b]) => (gainers ? order(b,a) : order(a,b)) || s.localeCompare(t)).slice(0,5);
    const list = rows.map(([symbol,amount]) => {
      const item = document.createElement("li");
      const label = document.createElement("span"); label.textContent = symbol;
      const value = document.createElement("strong"); value.textContent = dollars(amount, true); value.className = color(amount);
      const link = document.createElement("a");
      link.href = stockLink(symbol);
      link.append(label,value);
      item.append(link);
      if (relative) {
        const parts = document.createElement("small"); parts.className = "rankparts";
        parts.textContent = labels[model] + " " + dollars(own[symbol], true) + " · buy and hold " + dollars(held[symbol] ?? zero(), true);
        item.append(parts);
      }
      return item;
    });
    if (!rows.length) {
      const item = document.createElement("li");
      item.textContent = relative ? (gainers ? "No stock added to the gap." : "No stock subtracted from the gap.") : gainers ? "No stocks gained." : "No stocks lost.";
      list.push(item);
    }
    element("rankBasis").value = rankBasis;
    element("winners").textContent = relative ? "Added to the gap" : "Top winners";
    element("losers").textContent = relative ? "Subtracted from the gap" : "Top losers";
    element("ranks").dataset.basis = rankBasis;
    const period = dayOnly ? "on " + shortDate(day) : monthOnly ? "in " + element("monthTitle").textContent : "over the full study";
    element("rankLabel").textContent = relative
      ? "Relative, after fees: each stock’s net P&L in " + labels[model] + " minus the same stock’s net P&L in buy and hold, " + period + ". A stock can add to the gap while losing money, or subtract from it while gaining."
      : "Actual, after fees: each stock’s own net P&L in " + labels[model] + ", " + period + ".";
    // every stock, not only the five listed, against the account's own figures for the same period
    const total = values => Object.values(values).reduce((sum, amount) => sum + amount, zero());
    const inPeriod = book => !monthOnly && !dayOnly ? book.net : book.days.filter(r => dayOnly ? r.date === day : r.date.startsWith(month)).reduce((sum, r) => sum + r.pnl, zero());
    const compared = values => relative ? Object.fromEntries(Object.keys(contributions).map(symbol => [symbol, values[symbol]])) : values;
    const ownTotal = total(compared(own)), heldTotal = total(compared(held)), shownTotal = rows.reduce((sum, [, amount]) => sum + amount, zero());
    const others = Object.keys(contributions).length - rows.length, restTotal = total(contributions) - shownTotal;
    const reconciled = unmatched.length === 0 && ownTotal === inPeriod(account) && heldTotal === inPeriod(models.buy_hold);
    const count = Object.keys(contributions).length, sum = element("rankSum");
    sum.dataset.reconciled = String(reconciled); sum.dataset.basis = rankBasis;
    sum.textContent = (relative
      ? "All " + count + " stocks: " + labels[model] + " " + dollars(ownTotal, true) + ", buy and hold " + dollars(heldTotal, true) + ", gap " + dollars(ownTotal - heldTotal, true) + "."
      : "All " + count + " stocks add to " + dollars(ownTotal, true) + ".") +
      " The " + rows.length + " listed add to " + dollars(shownTotal, true) + " and the other " + others + " to " + dollars(restTotal, true) + ". " +
      (reconciled ? "This equals the account’s net " + (relative ? "and its gap to holding " : "") + period + "."
        : unmatched.length ? "Left out: " + unmatched.join(", ") + ". The two accounts have incomplete stock records for this period. The totals above cover only the stocks with matching records."
        : "These stock figures do not add up to the account’s saved net " + period + ", so treat them with care.");
    sum.dataset.unmatched = unmatched.join(",");
    element("ranks").replaceChildren(...list);
    element("winners").setAttribute("aria-pressed",String(gainers));
    element("losers").setAttribute("aria-pressed",String(!gainers));
    element("calendarDayLink").href = "?" + calendarQuery() + "#calendar";
    renderStockDetail();
  }
  element("dd").onclick = () => { element("drawdownDetails").open = true; };
  function renderDrawdown(account) {
    const e = account.episode;
    element("drawdownSize").textContent = e.fall
      ? labels[model]+" fell "+dollars(e.fall)+" ("+(account.drawdown*100).toFixed(2)+"%) from its peak to its lowest close in that decline."
      : labels[model]+" finished every session at or above its previous peak.";
    const list = element("drawdownDates");
    list.replaceChildren();
    if (!e.fall) return;
    const milestones = [
      ["Peak", e.peakDate, e.peak], ["Lowest close", e.lowDate, e.low],
      ["First recovery", e.recoveryDate, e.recoveryDate && account.days.find(d=>d.date===e.recoveryDate).equity]
    ];
    for (const [label, date, value] of milestones) {
      const li=document.createElement("li");
      if (!date) {
        li.textContent = "Still below that peak at the end of the study.";
      } else if (date === "start") {
        li.textContent = label+" · Starting balance · "+dollars(value);
      } else {
        const link=document.createElement("a");
        link.href="?"+new URLSearchParams({study,strategy:model,date})+"#ledger";
        link.textContent=dateLabel(date);
        li.append(label+" · ",link," · "+dollars(value));
      }
      list.append(li);
    }
  }
  function costPeriod(account, inPeriod) {
    const rows = account.days;
    let before = null, last = null, fees = zero();
    for (const [index, row] of rows.entries()) {
      if (!inPeriod(row.date)) continue;
      if (before === null) before = index ? rows[index-1].equity : row.equity - row.pnl;
      last = row.equity;
      for (const fill of row.fills) fees += fill.fee;
    }
    const net = before === null ? zero() : last - before;
    return {net, fees, gross: net + fees};
  }
  function costGap(key, inPeriod) {
    const own = costPeriod(models[key], inPeriod), holding = costPeriod(models.buy_hold, inPeriod);
    return {own, holding, gross: own.gross - holding.gross, fees: own.fees - holding.fees, net: own.net - holding.net};
  }
  function costNote(gap, period) {
    if (model === "buy_hold") return "Buy and hold is the benchmark, so every gap is zero.";
    const name = labels[model], fees = dollars(size(gap.fees));
    const feeText = gap.fees > 0 ? "paid " + fees + " more in order fees" : gap.fees < 0 ? "paid " + fees + " less in order fees" : "paid the same order fees";
    const end = gap.net > 0 ? "finished " + dollars(gap.net) + " ahead after fees" : gap.net < 0 ? "finished " + dollars(-gap.net) + " behind after fees" : "finished level after fees";
    if (gap.gross > 0 && gap.net <= 0)
      return "Fees changed the result for " + period + ". " + name + " was " + dollars(gap.gross) + " ahead of buy and hold on prices, " + feeText + ", and " + end + ".";
    if (gap.gross <= 0 && gap.net > 0)
      return "Fees changed the result for " + period + ". " + name + " was " + (gap.gross ? dollars(-gap.gross) + " behind" : "level with") + " buy and hold on prices, " + feeText + ", and " + end + ".";
    const prices = gap.gross > 0 ? dollars(gap.gross) + " ahead of" : gap.gross < 0 ? dollars(-gap.gross) + " behind" : "level with";
    return "For " + period + ", " + name + " was " + prices + " buy and hold on prices, " + feeText + ", and " + end + ".";
  }
  function renderCosts(monthName) {
    const parts = [["Study", costGap(model, () => true), "the full study"],
      ["Month", costGap(model, date => date.startsWith(month)), monthName]];
    for (const [id, gap, period] of parts) {
      const cells = {Gross:[gap.own.gross,gap.holding.gross,gap.gross], Fees:[gap.own.fees,gap.holding.fees,gap.fees], Net:[gap.own.net,gap.holding.net,gap.net]};
      for (const [row, [own, holding, difference]] of Object.entries(cells)) {
        const signed = row !== "Fees";
        element("cost"+id+row+"Own").textContent = dollars(own, signed);
        element("cost"+id+row+"Holding").textContent = dollars(holding, signed);
        const cell = element("cost"+id+row);
        cell.textContent = dollars(difference, true);
        cell.className = "num " + (signed ? color(difference) : "zero");
      }
      const flipped = model !== "buy_hold" && (gap.gross > 0) !== (gap.net > 0);
      element("cost"+id+"Note").textContent = costNote(gap, period);
      element("cost"+id+"Note").dataset.flip = flipped ? "yes" : "no";
    }
    element("costMonthCaption").textContent = monthName;
    element("costOwn").textContent = element("costOwn2").textContent = labels[model];
  }
  let balanceByMonth = params.get("balance") === "month";
  let balanceIndex = null;
  let balanceView = null;
  const shortDate = date => new Intl.DateTimeFormat("en-US", {month:"short",day:"numeric",year:"numeric",timeZone:"UTC"}).format(new Date(date+"T12:00:00Z"));
  const svgNode = (name, attributes, text) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  function balancePath() {
    // Cumulative closing equity of both accounts from inception; a month only selects which closes are shown.
    const own = models[model].days, holding = models.buy_hold.days;
    if (!own.length || own.length !== holding.length ||
        own.some((row, index) => row.date !== holding[index].date || (index > 0 && row.date <= own[index - 1].date))) return null;
    const all = own.map((row, index) => ({date:row.date, own:row.equity, holding:holding[index].equity, gap:row.equity - holding[index].equity}));
    const first = balanceByMonth ? all.findIndex(point => point.date.startsWith(month)) : 0;
    const points = balanceByMonth ? all.filter(point => point.date.startsWith(month)) : all;
    if (!points.length) return null;
    const before = first > 0 ? all[first - 1].gap : zero();
    const summary = {ahead:0, tied:0, behind:0, high:null, low:null, firstAhead:null, lastAhead:null};
    for (const point of points) {
      if (point.gap > 0) { summary.ahead++; summary.firstAhead ||= point.date; summary.lastAhead = point.date; }
      else if (point.gap < 0) summary.behind++; else summary.tied++;
      if (!summary.high || point.gap > summary.high.gap) summary.high = point;
      if (!summary.low || point.gap < summary.low.gap) summary.low = point;
    }
    summary.end = points[points.length - 1].gap;
    summary.change = summary.end - before;
    summary.fromStart = first <= 0;
    return {points, summary};
  }
  function niceTicks(low, high) {
    if (low === high) {
      low -= unitOf();
      high += unitOf();
    }
    const span = Math.max(high - low, unitOf()), rough = span / 4, power = 10 ** Math.floor(Math.log10(rough));
    const step = [1, 2, 2.5, 5, 10].map(m => m * power).find(s => s >= rough);
    const ticks = [];
    const first = Math.floor(low / step), last = Math.max(first + 1, Math.ceil(high / step));
    for (let i = first; i <= last; i++) ticks.push(Math.round(i * step));
    return ticks;
  }
  function exactTicks(low, high) {
    // The same idea in whole units: steps of 1, 2 or 5 times a power of ten, so every label is an exact amount.
    if (low === high) { low -= unitOf(); high += unitOf(); }
    const rough = (high - low) / 4n || 1n;
    let step = 1n;
    for (let power = 1n; ; power *= 10n) {
      const fit = [1n, 2n, 5n].map(m => m * power).find(candidate => candidate >= rough);
      if (fit) { step = fit; break; }
    }
    const floor = (value, by) => (value >= 0n ? value / by : -((-value + by - 1n) / by));
    const ticks = [];
    for (let tick = floor(low, step) * step; ; tick += step) { ticks.push(tick); if (tick >= high && ticks.length > 1) break; }
    return ticks;
  }
  function drawBalances() {
    const {points} = balanceView, box = element("balanceChart");
    const width = Math.max(280, Math.round(box.clientWidth || 640)), height = width < 480 ? 220 : 280;
    const pad = {left: 62, right: 14, top: 12, bottom: 26};
    const values = points.flatMap(point => [point.own, point.holding]);
    const exact = Boolean(studies[study].exact);
    const ticks = exact ? exactTicks(values.reduce((a, b) => b < a ? b : a), values.reduce((a, b) => b > a ? b : a)) : niceTicks(Math.min(...values), Math.max(...values));
    const low = ticks[0], high = ticks[ticks.length - 1];
    const x = index => points.length === 1 ? (pad.left + width - pad.right) / 2 : pad.left + index * (width - pad.left - pad.right) / (points.length - 1);
    const y = exact     // one axis for both lines; exact amounts are only turned into numbers as a share of the axis
      ? cents => pad.top + Number((high - cents) * 1000000n / (high - low)) / 1000000 * (height - pad.top - pad.bottom)
      : cents => pad.top + (high - cents) * (height - pad.top - pad.bottom) / (high - low);
    const fixed = n => n.toFixed(2);
    const line = key => points.map((point, index) => (index ? "L" : "M") + fixed(x(index)) + " " + fixed(y(point[key]))).join("");
    const svg = svgNode("svg", {viewBox:"0 0 "+width+" "+height, width, height, role:"img", "aria-labelledby":"balanceSummaryText", id:"balanceSvg"});
    svg.append(svgNode("title", {id:"balanceSummaryText"}, element("balancePeriod").textContent + " " + element("balanceNote").textContent));
    for (const tick of ticks) {
      svg.append(svgNode("line", {class:"gridline", x1:pad.left, x2:width - pad.right, y1:fixed(y(tick)), y2:fixed(y(tick))}));
      svg.append(svgNode("text", {x:pad.left - 6, y:fixed(y(tick) + 4), "text-anchor":"end", class:"ytick"}, exact ? "$" + exactText(tick, 0) : "$" + (tick / unitOf()).toLocaleString("en-US", {maximumFractionDigits:2})));
    }
    const labelCount = Math.min(points.length, width < 480 ? 2 : width < 800 ? 3 : 5);
    for (let k = 0; k < labelCount; k++) {
      const index = labelCount === 1 ? 0 : Math.round(k * (points.length - 1) / (labelCount - 1));
      svg.append(svgNode("text", {x:fixed(x(index)), y:height - 8, class:"xtick", "text-anchor": labelCount === 1 ? "middle" : k === 0 ? "start" : k === labelCount - 1 ? "end" : "middle"}, shortDate(points[index].date)));
    }
    svg.append(svgNode("path", {class:"own-line", id:"balanceOwnPath", d:line("own")}));
    svg.append(svgNode("path", {class:"holding-line", id:"balanceHoldingPath", d:line("holding")}));
    if (points.length === 1) {
      svg.append(svgNode("circle", {cx:fixed(x(0)), cy:fixed(y(points[0].own)), r:4, fill:"var(--blue)"}));
    }
    const chosen = points[balanceIndex];
    svg.append(svgNode("line", {class:"marker", id:"balanceMarker", x1:fixed(x(balanceIndex)), x2:fixed(x(balanceIndex)), y1:pad.top, y2:height - pad.bottom}));
    svg.append(svgNode("circle", {cx:fixed(x(balanceIndex)), cy:fixed(y(chosen.holding)), r:4.5, fill:"white", stroke:"#3d4a5e", "stroke-width":2}));
    svg.append(svgNode("circle", {cx:fixed(x(balanceIndex)), cy:fixed(y(chosen.own)), r:4, fill:"var(--blue)", stroke:"white", "stroke-width":1.5}));
    const pick = event => {
      const bounds = svg.getBoundingClientRect(), at = (event.clientX - bounds.left) * width / bounds.width;
      const index = points.length === 1 ? 0 : Math.round((at - pad.left) * (points.length - 1) / (width - pad.left - pad.right));
      inspectBalance(Math.max(0, Math.min(points.length - 1, index)));
    };
    svg.addEventListener("pointerdown", pick);
    svg.addEventListener("pointermove", event => { if (event.pointerType === "mouse" || event.buttons) pick(event); });
    box.replaceChildren(svg);
  }
  function inspectBalance(index) {
    if (index === balanceIndex && element("balanceSvg")) return;
    balanceIndex = index;
    const point = balanceView.points[index], slider = element("balanceDay");
    slider.value = index;
    const state = point.gap > 0 ? dollars(point.gap) + " ahead of" : point.gap < 0 ? dollars(-point.gap) + " behind" : "level with";
    slider.setAttribute("aria-valuetext", dateLabel(point.date) + ", " + labels[model] + " " + dollars(point.own) + ", " + state + " buy and hold");
    const link = document.createElement("a");
    link.id = "balanceDayLink";
    link.href = "?" + new URLSearchParams({study, strategy:model, date:point.date}) + "#ledger";
    link.textContent = dateLabel(point.date);
    element("balanceReadout").replaceChildren(link, " · " + labels[model] + " " + dollars(point.own) + " · Buy and hold " + dollars(point.holding) + " · Gap " + dollars(point.gap, true));
    element("balanceReadout").dataset.date = point.date;
    drawBalances();
  }
  function renderBalances(monthName) {
    balanceView = balancePath();
    element("balanceAll").setAttribute("aria-pressed", String(!balanceByMonth));
    element("balanceMonth").setAttribute("aria-pressed", String(balanceByMonth));
    element("balanceMonth").textContent = monthName;
    element("balanceFigures").hidden = !balanceView;
    if (!balanceView) {
      element("balancePeriod").textContent = "Balance comparison unavailable. The two accounts need one closing balance for each of the same trading dates.";
      return;
    }
    const {points, summary} = balanceView, benchmark = model === "buy_hold", count = points.length;
    element("balanceOwnLabel").textContent = element("balanceOwnHead").textContent = labels[model];
    element("balanceHoldingLegend").lastChild.textContent = benchmark ? "Buy and hold benchmark (the same account)" : "Buy and hold";
    const period = balanceByMonth ? monthName : "the full study";
    element("balancePeriod").textContent = studies[study].title + " · " + (balanceByMonth ? monthName : "Full study") + " · " + count + " closing " + (count === 1 ? "balance" : "balances") + " from " + shortDate(points[0].date) + " to " + shortDate(points[count - 1].date) +
      (balanceByMonth && !summary.fromStart ? ". Balances carry on from the start of the study." : ".");
    element("balanceAhead").textContent = summary.ahead + " of " + count;
    element("balanceTied").textContent = summary.tied + " of " + count;
    element("balanceBehind").textContent = summary.behind + " of " + count;
    element("balanceEndLabel").textContent = "Gap at the last close (" + shortDate(points[count - 1].date) + ")";
    element("balanceEnd").textContent = dollars(summary.end, true);
    element("balanceEnd").className = color(summary.end);
    element("balanceChange").textContent = dollars(summary.change, true) + (summary.fromStart ? " from the $10,000 start" : " from the prior close");
    element("balanceChange").className = color(summary.change);
    const extreme = (id, point) => {
      const link = document.createElement("a");
      link.href = "?" + new URLSearchParams({study, strategy:model, date:point.date}) + "#ledger";
      link.textContent = shortDate(point.date);
      element(id).replaceChildren(dollars(point.gap, true) + " on ", link);
      element(id).dataset.date = point.date;
    };
    extreme("balanceHigh", summary.high); extreme("balanceLow", summary.low);
    element("balanceHighLabel").textContent = summary.high.gap > 0 ? "Largest lead" : summary.high.gap === 0 ? "Highest observed gap (level, never ahead)" : "Highest observed gap (still behind)";
    element("balanceLowLabel").textContent = summary.low.gap < 0 ? "Furthest behind" : summary.low.gap === 0 ? "Lowest observed gap (level, never behind)" : "Lowest observed gap (still ahead)";
    const note = element("balanceNote");
    note.dataset.state = benchmark ? "benchmark" : summary.ahead ? "led" : "never";
    note.textContent = benchmark ? "Buy and hold is the benchmark, so both lines are the same account and every close is tied."
      : summary.ahead ? labels[model] + " closed ahead of buy and hold on " + summary.ahead + " of " + count + " sessions in " + period + ", first on " + shortDate(summary.firstAhead) + " and last on " + shortDate(summary.lastAhead) + "."
      : labels[model] + " never closed ahead of buy and hold in " + period + ". Its highest observed gap was " + dollars(summary.high.gap, true) + ", which is " + (summary.high.gap === 0 ? "level, not a lead." : "its smallest shortfall, not a lead.");
    element("balanceCaption").textContent = labels[model] + " and buy and hold, " + period;
    element("balanceRows").replaceChildren(...points.map(point => {
      const link = document.createElement("a");
      link.href = "?" + new URLSearchParams({study, strategy:model, date:point.date}) + "#ledger";
      link.textContent = shortDate(point.date);
      return tableRow([link, dollars(point.own), dollars(point.holding), dollars(point.gap, true)]);
    }));
    const slider = element("balanceDay");
    slider.max = count - 1;
    slider.disabled = count === 1;
    const selected = points.findIndex(point => point.date === day);
    balanceIndex = null;
    inspectBalance(selected >= 0 ? selected : count - 1);
  }
  element("balanceAll").onclick = () => { balanceByMonth = false; renderBalances(element("monthTitle").textContent); };
  element("balanceMonth").onclick = () => { balanceByMonth = true; renderBalances(element("monthTitle").textContent); };
  element("balanceDay").oninput = event => inspectBalance(Number(event.target.value));
  let balanceWidth = 0;
  window.addEventListener("resize", () => {
    const width = element("balanceChart").clientWidth;
    if (balanceView && width !== balanceWidth) { balanceWidth = width; drawBalances(); }
  });
  // ---- completed trades: every buy fill paired with the sale that closed it, from the embedded fills only
  let tradesByMonth = params.get("trades") === "month";
  let tradePick = /^[1-9]\d*$/.test(params.get("trade") || "") ? Number(params.get("trade")) : null;
  let tradePage = 0;
  const TRADES_PER_PAGE = 25;
  const tradeCache = new Map();
  // "What if I sold my remaining shares at this close?" A hypothetical for one close: one extra sell order per stock
  // still held after the recorded closing fills, each at that stock's recorded close and paying the run's order fee.
  // Returns {problem} when the fee, a holding or a closing price was not recorded; nothing is guessed.
  function sellAtClose(current) {
    const entry = studies[study], recorded = entry.config && entry.config.fee != null ? entry.config.fee : entry.fee;
    const fee = entry.exact ? (typeof recorded === "bigint" ? recorded : null) : (typeof recorded === "number" && Number.isFinite(recorded) ? recorded : null);
    if (fee === null) return {problem: "this report does not record the fee per filled order"};
    if (current.equity == null) return {problem: "this day has no recorded closing balance"};
    const held = [];
    let proceeds = zero();
    for (const position of current.stocks) {
      if (!Number.isInteger(position.shares) || position.shares < 0) return {problem: position.symbol + " has no recorded share count at this close"};
      if (position.shares === 0) {
        if (position.value != null && position.value !== zero()) return {problem: position.symbol + " has a recorded position value with no shares"};
        continue;
      }
      if (position.close == null) return {problem: position.symbol + " has no recorded closing price for this day"};
      const amount = times(position.shares, position.close);
      if (position.value != null && position.value !== amount) return {problem: position.symbol + "’s recorded value is not its shares at its closing price"};
      held.push({symbol: position.symbol, shares: position.shares, close: position.close, amount});
      proceeds += amount;
    }
    if (current.cash != null && current.cash + proceeds !== current.equity) return {problem: "cash and holdings do not add to the recorded closing balance"};
    const first = models[model].days[0], start = entry.config && entry.config.start != null && typeof entry.config.start === typeof current.equity ? entry.config.start : first.equity - first.pnl;
    const fees = times(held.length, fee), cash = current.equity - fees;
    return {held, fee, fees, proceeds, cash, net: cash - start, start, before: current.cash != null ? current.cash : current.equity - proceeds,
      closed: held.length === 0 && current.fills.some(fill => fill.session === "close" && fill.shares < 0)};
  }
  function renderSellAll(current) {
    if (!element("sellAll")) return;
    const result = sellAtClose(current), box = element("sellAll"), unavailable = Boolean(result.problem);
    const count = unavailable ? 0 : result.held.length, shares = unavailable ? 0 : result.held.reduce((sum, row) => sum + row.shares, 0);
    box.dataset.state = unavailable ? "unavailable" : count ? "held" : result.closed ? "sold" : "cash";
    box.dataset.orders = unavailable ? "" : String(count);
    for (const [id, value, signed] of [["sellAllOrders", unavailable ? null : String(count)], ["sellAllFees", unavailable ? null : dollars(result.fees)],
      ["sellAllCash", unavailable ? null : dollars(result.cash)], ["sellAllNet", unavailable ? null : dollars(result.net, true), true]]) {
      element(id).textContent = value === null ? "Unavailable" : value;
      element(id).className = signed && !unavailable ? color(result.net) : "";
    }
    const plural = (n, word) => n + " " + word + (n === 1 ? "" : "s");
    element("sellAllNote").textContent = unavailable ? "Unavailable for this day: " + result.problem + "."
      : count ? "After the recorded orders the account still held " + plural(shares, "share") + " in " + plural(count, "stock") + " and " + dollars(result.before) + " in cash. Selling them at this day’s closing prices would bring in " +
        dollars(result.proceeds) + " and take " + plural(count, "more sell order") + " at " + dollars(result.fee) + " each, " + dollars(result.fees) + " in fees. Cash would be " + dollars(result.cash) +
        ", which is " + dollars(result.net, true) + " against the " + dollars(result.start) + " start. The recorded closing balance, with the shares still held, is " + dollars(current.equity) + "."
      : result.closed ? "The run itself sold every remaining share at this close, its final session, and those fees are already in the recorded result. There is nothing left to sell: cash is " + dollars(result.cash) + ", " + dollars(result.net, true) + " against the " + dollars(result.start) + " start."
      : "The account held no shares after this close, so it was entirely in cash. Nothing would be sold and no fee paid: cash stays " + dollars(result.cash) + ", " + dollars(result.net, true) + " against the " + dollars(result.start) + " start.";
    element("sellAllBox").hidden = !count;
    element("sellAllRows").replaceChildren(...(unavailable ? [] : result.held.map(row => tableRow([row.symbol, String(row.shares), dollars(row.close), dollars(row.amount), dollars(result.fee)]))));
  }
  function renderClosingPnl(current) {
    const {closed, basis, problem} = completedTrades().asOf.get(current.date);
    const first = models[model].days[0];
    const total = current.equity - (first.equity - first.pnl);
    const marked = current.stocks.reduce((value, position) => value + position.value, zero());
    const open = marked - basis;
    const reconciled = !problem && closed + open === total;
    element("closingPnlAmounts").hidden = !reconciled;
    element("closingPnl").dataset.reconciled = String(reconciled);
    element("closingPnlNote").textContent = reconciled
      ? "Closed trades include both order fees. Open positions use the closing value less their purchase cost and entry fees."
      : "The saved positions and fills do not reconcile to closing equity for this date. The profit breakdown is unavailable.";
    for (const [id, value] of [["closedNet", closed], ["openNet", open], ["sinceStartNet", total]]) {
      element(id).textContent = reconciled ? dollars(value, true) : "Unavailable";
      element(id).className = reconciled ? color(value) : "";
    }
  }
  function completedTrades() {
    const key = study + "|" + model;
    if (tradeCache.has(key)) return tradeCache.get(key);
    const account = models[model], waiting = new Map(), trades = [], asOf = new Map();
    const count = shares => studies[study].exact ? BigInt(shares) : shares;
    let problem = "", orders = 0;
    let closed = zero(), basis = zero();
    for (const row of account.days) {
      for (const fill of row.fills) {
        orders++;
        if (fill.shares > 0) {
          if (waiting.has(fill.symbol)) problem ||= fill.symbol + " was bought again on " + row.date + " before its earlier position was sold";
          waiting.set(fill.symbol, {date: row.date, fill});
          basis += count(fill.shares) * fill.price + fill.fee;
        } else {
          const entry = waiting.get(fill.symbol);
          if (!entry || entry.fill.shares !== -fill.shares) { problem ||= "the sale of " + fill.symbol + " on " + row.date + " does not close one whole earlier purchase"; continue; }
          waiting.delete(fill.symbol);
          const gross = count(fill.shares * -1) * (fill.price - entry.fill.price), fees = entry.fill.fee + fill.fee;
          basis -= count(entry.fill.shares) * entry.fill.price + entry.fill.fee;
          closed += gross - fees;
          trades.push({id: trades.length + 1, symbol: fill.symbol, bought: entry.date, sold: row.date, session: fill.session, shares: -fill.shares,
            entry: entry.fill.price, exit: fill.price, entryFee: entry.fill.fee, exitFee: fill.fee, gross, fees, net: gross - fees,
            nights: Math.round((Date.parse(row.date + "T00:00:00Z") - Date.parse(entry.date + "T00:00:00Z")) / 86400000)});
        }
      }
      asOf.set(row.date, {closed, basis, problem});
    }
    if (waiting.size) problem ||= [...waiting.keys()].join(", ") + " was bought and never sold";
    const total = trades.reduce((sum, trade) => sum + trade.net, zero()), paid = trades.reduce((sum, trade) => sum + trade.fees, zero());
    if (!problem && (total !== account.net || paid !== account.fees || orders !== 2 * trades.length)) problem = "the trades do not add up to this account’s net result and fees";
    const result = {trades, problem, orders, asOf};
    tradeCache.set(key, result);
    return result;
  }
  // An average of exact amounts, rounded to two more decimals than the amounts themselves and marked ≈ when it
  // is not exact. A nonzero average is never shown as zero.
  function meanText(total, howMany) {
    if (!howMany) return null;
    const unit = BigInt(unitOf()), n = BigInt(howMany), places = String(unit).length + 1, fine = unit * 100n;
    const top = (total < 0 ? -BigInt(total) : BigInt(total)) * 100n, exact = top % n === 0n;
    const rounded = (2n * top + n) / (2n * n);                 // nearest, halves away from zero
    const sign = total < 0 ? "−" : total > 0 ? "+" : "";
    if (rounded === 0n && !exact) return sign + "less than $" + "0." + "1".padStart(places, "0");
    let fraction = String(rounded % fine).padStart(places, "0");
    if (exact) fraction = fraction.replace(/0+$/, "").padEnd(2, "0");
    return (exact ? "" : "≈ ") + sign + "$" + String(rounded / fine).replace(/\B(?=(\d{3})+$)/g, ",") + "." + fraction;
  }
  const dayLink = (date, text) => {
    const link = document.createElement("a");
    link.href = "?" + new URLSearchParams({study, strategy:model, date}) + "#ledger";
    link.textContent = text || shortDate(date);
    return link;
  };
  const outcome = trade => trade.net > 0 ? "win" : trade.net < 0 ? "loss" : "flat";
  function tradeWindow() {
    const all = completedTrades().trades;
    return tradesByMonth ? all.filter(trade => trade.sold.startsWith(month)) : all;
  }
  function renderTradeDetail(shown) {
    const trade = shown.find(item => item.id === tradePick), box = element("tradeDetail");
    box.hidden = !trade;
    if (!trade) return;
    const kind = outcome(trade);
    element("tradeDetailTitle").textContent = "Trade " + trade.id + " · " + trade.symbol + " · " + (kind === "win" ? "win of " + dollars(trade.net) : kind === "loss" ? "loss of " + dollars(-trade.net) : "break-even") + " after fees";
    element("tradeBought").replaceChildren(dayLink(trade.bought, dateLabel(trade.bought)), " at the open");
    element("tradeSold").replaceChildren(dayLink(trade.sold, dateLabel(trade.sold)), trade.session === "close" ? " at the final close" : " at the open");
    element("tradeQty").textContent = trade.shares;
    for (const [id, value, signed] of [["tradeEntryPrice", trade.entry], ["tradeExitPrice", trade.exit], ["tradeEntryFee", trade.entryFee], ["tradeExitFee", trade.exitFee],
                                       ["tradeGross", trade.gross, true], ["tradeNet", trade.net, true]]) {
      element(id).textContent = dollars(value, Boolean(signed));
      element(id).className = signed ? color(value) : "";
    }
    element("tradeNights").textContent = trade.nights;
    const notes = [];
    if (trade.gross > 0 && trade.net <= 0) notes.push("The price moved in its favour by " + dollars(trade.gross) + ", but the two fees of " + dollars(trade.fees) + (trade.net < 0 ? " turned that into a loss." : " used up all of it."));
    if (trade.session === "close") notes.push("Sold in the compulsory sale at the study’s final close" + (trade.nights === 0 ? ", on the same day it was bought." : "."));
    notes.push(trade.shares + " × (" + dollars(trade.exit) + " − " + dollars(trade.entry) + ") = " + dollars(trade.gross, true) + "; minus " + dollars(trade.entryFee) + " and " + dollars(trade.exitFee) + " in fees = " + dollars(trade.net, true) + ".");
    element("tradeDetailNote").textContent = notes.join(" ");
    box.dataset.trade = trade.id;
  }
  function renderTradeList() {
    const period = tradeWindow(), filter = element("tradeFilter").value, symbol = element("tradeStock").value, sort = element("tradeSort").value;
    let shown = period.filter(trade => (!symbol || trade.symbol === symbol) && (filter === "all" || (filter === "final" ? trade.session === "close"
      : filter === "turned" ? trade.gross > 0 && trade.net <= 0 : outcome(trade) === filter)));
    if (sort === "best") shown = [...shown].sort((a, b) => order(b.net, a.net) || a.id - b.id);
    else if (sort === "worst") shown = [...shown].sort((a, b) => order(a.net, b.net) || a.id - b.id);
    else if (sort === "long") shown = [...shown].sort((a, b) => b.nights - a.nights || a.id - b.id);
    const pages = Math.max(1, Math.ceil(shown.length / TRADES_PER_PAGE));
    const picked = shown.findIndex(trade => trade.id === tradePick);
    if (tradePage === null) tradePage = picked >= 0 ? Math.floor(picked / TRADES_PER_PAGE) : 0;
    tradePage = Math.min(Math.max(0, tradePage), pages - 1);
    const first = tradePage * TRADES_PER_PAGE, slice = shown.slice(first, first + TRADES_PER_PAGE);
    element("tradeRows").replaceChildren(...slice.map(trade => {
      const button = document.createElement("button");
      button.textContent = "Trade " + trade.id;
      button.dataset.trade = trade.id;
      button.setAttribute("aria-pressed", String(trade.id === tradePick));
      button.setAttribute("aria-label", "Inspect trade " + trade.id + ", " + trade.symbol + ", " + dollars(trade.net, true));
      button.onclick = () => {
        tradePick = trade.id;
        const previous = element("tradeRows").querySelector('button[aria-pressed="true"]');
        if (previous) previous.setAttribute("aria-pressed", "false");
        button.setAttribute("aria-pressed", "true");
        renderTradeDetail(shown);
        const detail = element("tradeDetail");
        detail.focus({preventScroll:true});
        detail.scrollIntoView({block:"nearest"});
      };
      const net = document.createElement("span");
      net.textContent = dollars(trade.net, true); net.className = color(trade.net);
      const row = tableRow([button, trade.symbol, shortDate(trade.bought), shortDate(trade.sold) + (trade.session === "close" ? " (final close)" : ""), trade.shares, trade.nights, net]);
      row.cells[1].className = row.cells[2].className = row.cells[3].className = "";
      return row;
    }));
    element("tradeTable").hidden = !shown.length;
    element("tradeListNote").textContent = !period.length ? "" : !shown.length ? "No trades in this window match that choice. This is an empty group, not a result of $0.00."
      : "Showing " + (first + 1).toLocaleString("en-US") + " to " + (first + slice.length).toLocaleString("en-US") + " of " + shown.length.toLocaleString("en-US") + (shown.length === period.length ? " trades." : " matching trades out of " + period.length.toLocaleString("en-US") + " in this window.");
    element("tradeListNote").dataset.count = shown.length;
    element("tradePageLabel").textContent = "Page " + (tradePage + 1) + " of " + pages;
    element("tradePrev").disabled = tradePage === 0;
    element("tradeNext").disabled = tradePage >= pages - 1;
    document.querySelector("#trades .pager").hidden = pages === 1;
    renderTradeDetail(shown);
  }
  function renderTrades(monthName) {
    const found = completedTrades(), period = tradeWindow(), n = period.length;
    element("tradesAll").setAttribute("aria-pressed", String(!tradesByMonth));
    element("tradesMonth").setAttribute("aria-pressed", String(tradesByMonth));
    element("tradesMonth").textContent = monthName;
    element("tradesProblem").hidden = !found.problem;
    element("tradesBody").hidden = Boolean(found.problem);
    element("trades").dataset.available = String(!found.problem);
    if (found.problem) {
      element("tradesPeriod").textContent = studies[study].title + " · " + labels[model];
      element("tradesProblem").textContent = "Completed trades cannot be shown for this account: " + found.problem + ". The calendar, ledger and totals are unaffected.";
      return;
    }
    const where = studies[study].title + " · " + labels[model] + " · ";
    element("tradesPeriod").textContent = where + (tradesByMonth
      ? monthName + " · " + (n ? n.toLocaleString("en-US") + (n === 1 ? " trade" : " trades") + " sold in this month. A trade bought in an earlier month is counted whole, in the month of its sale."
          : "no trade was sold in this month.")
      : "Full study, " + shortDate(days[0]) + " to " + shortDate(days[days.length - 1]) + " · " + (n ? "all " + n.toLocaleString("en-US") + " completed " + (n === 1 ? "trade" : "trades") + " (" + found.orders.toLocaleString("en-US") + " orders)." : "no trade was made."));
    element("trades").dataset.window = tradesByMonth ? month : "all";
    const groups = {win: [], loss: [], flat: []};
    for (const trade of period) groups[outcome(trade)].push(trade);
    const sum = list => list.reduce((total, trade) => total + trade.net, zero());
    const share = list => n ? list.length.toLocaleString("en-US") + " of " + n.toLocaleString("en-US") : "0";
    element("tradesCount").textContent = n.toLocaleString("en-US");
    element("tradesWins").textContent = share(groups.win);
    element("tradesLosses").textContent = share(groups.loss);
    element("tradesFlat").textContent = share(groups.flat);
    const net = sum(period);
    for (const [id, total, list, empty] of [["tradesMeanNet", net, period, "No trades"], ["tradesMeanWin", sum(groups.win), groups.win, "No winning trades"], ["tradesMeanLoss", sum(groups.loss), groups.loss, "No losing trades"]]) {
      const text = meanText(total, list.length), cell = element(id);
      cell.textContent = text === null ? "— " + empty.toLowerCase() : text;
      cell.dataset.empty = String(text === null);
      cell.className = text === null ? "emptygroup" : color(total);
    }
    const nights = period.map(trade => trade.nights).sort((a, b) => a - b), middle = nights.length >> 1;
    const median = !n ? null : nights.length % 2 ? nights[middle] : (nights[middle - 1] + nights[middle]) / 2;
    element("tradesMedian").textContent = median === null ? "— no trades" : String(median);
    element("tradesMedian").dataset.empty = String(median === null);
    element("tradesMedian").className = median === null ? "emptygroup" : "";
    const gross = period.reduce((total, trade) => total + trade.gross, zero()), fees = period.reduce((total, trade) => total + trade.fees, zero());
    const turned = period.filter(trade => trade.gross > 0 && trade.net <= 0).length, sameDay = period.filter(trade => trade.nights === 0).length;
    const final = period.filter(trade => trade.session === "close");
    element("tradesMore").textContent = !n ? "Nothing to average in this window: the counts are zero and the averages are empty, which is different from an average of $0.00."
      : "Price P&L before fees " + dollars(gross, true) + ", fees " + dollars(fees) + ", net " + dollars(net, true) + ". " + (groups.win.length ? "Wins added " + dollars(sum(groups.win), true) : "There were no winning trades") + " and " + (groups.loss.length ? "losses " + dollars(sum(groups.loss), true) : "there were no losing trades") + ". " +
        turned.toLocaleString("en-US") + (turned === 1 ? " trade had" : " trades had") + " a price gain that the fees turned into a loss or break-even. " +
        sameDay.toLocaleString("en-US") + (sameDay === 1 ? " was" : " were") + " bought and sold on the same day. " +
        (final.length ? final.length + (final.length === 1 ? " trade ended" : " trades ended") + " in the compulsory sale at the final close, for " + dollars(sum(final), true) + " of the net." : "None ended in the compulsory sale at the final close.");
    element("tradesMore").dataset.net = String(net);
    const symbols = [...new Set(period.map(trade => trade.symbol))].sort(), chosen = element("tradeStock").value;
    element("tradeStock").replaceChildren(new Option("All stocks", ""), ...symbols.map(symbol => new Option(symbol, symbol)));
    element("tradeStock").value = symbols.includes(chosen) ? chosen : "";
    tradePage = null;                       // open on the page that holds the selected trade, else the first
    renderTradeList();
  }
  element("tradesAll").onclick = () => { tradesByMonth = false; renderTrades(element("monthTitle").textContent); };
  element("tradesMonth").onclick = () => { tradesByMonth = true; renderTrades(element("monthTitle").textContent); };
  for (const id of ["tradeFilter", "tradeStock", "tradeSort"]) element(id).onchange = () => { tradePage = 0; renderTradeList(); };
  element("tradePrev").onclick = () => { tradePage--; renderTradeList(); };
  element("tradeNext").onclick = () => { tradePage++; renderTradeList(); };
  // Full-period closing equity including the starting cash. Only the plot coordinates are rounded.
  function drawTrend(account) {
    const svg = element("trend");
    const values = [account.days[0].equity - account.days[0].pnl, ...account.days.map(d => d.equity)];
    const low = values.reduce((a, b) => a < b ? a : b), high = values.reduce((a, b) => a > b ? a : b);
    const y = value => {
      if (high === low) return 24;
      const ratio = typeof value === "bigint" ? Number((high - value) * 10000n / (high - low)) / 10000 : (high - value) / (high - low);
      return +(4 + 40 * ratio).toFixed(2);
    };
    const points = values.map((v, i) => (4 + i * 112 / (values.length - 1)).toFixed(2) + "," + y(v)).join(" ");
    const start = y(values[0]);
    svg.setAttribute("class", color(account.net));
    svg.replaceChildren(
      svgNode("line", {x1:3, x2:117, y1:start, y2:start, stroke:"currentColor", opacity:0.35, "stroke-dasharray":"3 3"}),
      svgNode("polyline", {points, fill:"none", stroke:"currentColor", "stroke-width":2, "stroke-linejoin":"round"}),
      svgNode("circle", {cx:116, cy:y(values[values.length - 1]), r:3, fill:"currentColor"})
    );
  }

  function render() {
    const account = models[model];
    const months = [...new Set(days.map(d => d.slice(0,7)))];
    const monthLabel = m => new Intl.DateTimeFormat("en-US", {month:"long",year:"numeric",timeZone:"UTC"}).format(new Date(m+"-01T12:00:00Z"));
    element("study").value = study;
    const builderParams = new URLSearchParams({view:"builder"});
    if (model !== "buy_hold") builderParams.set("strategy", model);
    element("builderEntry").href = "?" + builderParams;
    if (element("replayEntry")) element("replayEntry").href = "?" + new URLSearchParams(Object.keys(studies).length > 1 ? {view: "replay", study} : {view: "replay"});
    const local = Boolean(studies[study].local);
    document.body.classList.toggle("local-run", local);
    if (local) element("localRun").textContent = studies[study].local;
    element("localRun").hidden = !local;
    element("studyFilter").hidden = Object.keys(studies).length === 1;
    element("sourceInfo").hidden = !local;
    element("sourceTitle").textContent = sourceLabel();
    const nStocks = Object.keys(account.attribution).length;
    element("studyDescription").textContent = shortDate(days[0]) + " – " + shortDate(days[days.length - 1]) +
      " · " + nStocks + (nStocks === 1 ? " stock" : " stocks") + " · " + dollars(account.days[0].equity - account.days[0].pnl) + " per strategy";
    element("studyDescription").title = studies[study].title;
    element("month").replaceChildren(...months.map(m => new Option(monthLabel(m),m)));
    element("monthFilter").hidden = months.length === 1;
    element("month").value = month;
    element("monthTitle").textContent = monthLabel(month);
    const monthDays=account.days.filter(row=>row.date.startsWith(month));
    const monthNet=monthDays.reduce((sum,row)=>sum+row.pnl,zero());
    const monthHolding=models.buy_hold.days.filter(row=>row.date.startsWith(month)).reduce((sum,row)=>sum+row.pnl,zero());
    const monthFees=monthDays.flatMap(row=>row.fills).reduce((sum,fill)=>sum+fill.fee,zero());
    element("monthNet").textContent=dollars(monthNet,true);
    element("monthEdge").textContent=dollars(monthNet-monthHolding,true);
    element("monthFees").textContent=dollars(monthFees);
    element("strategy").value = model;
    element("net").textContent = dollars(account.net, true);
    element("edge").textContent = dollars(account.net-models.buy_hold.net, true);
    element("fees").textContent = dollars(account.fees);
    for (const [id, amount] of [["net", account.net], ["edge", account.net - models.buy_hold.net], ["monthNet", monthNet], ["monthEdge", monthNet - monthHolding]]) {
      element(id).dataset.tone = color(amount);
    }
    drawTrend(account);
    element("dd").textContent = (100*account.drawdown).toFixed(2)+"%";
    element("dd").setAttribute("aria-label","Inspect maximum closing drawdown of "+element("dd").textContent);
    renderDrawdown(account);
    const byDate = new Map(account.days.map(row => [row.date,row]));
    const cells = [], relative = calendarMetric === "holding", tally = {ahead:0, level:0, behind:0};
    element("calendarPnl").setAttribute("aria-pressed", String(!relative));
    element("calendarHolding").setAttribute("aria-pressed", String(relative));
    element("calendarKicker").textContent = relative ? "Daily net versus buy and hold" : "Daily profit and loss";
    element("calendarNote").textContent = relative
      ? "Daily net P&L minus buy and hold’s. A positive gap means the strategy did better that day."
      : "Select a trading day to see how the account used its cash.";
    element("days").setAttribute("aria-label", relative ? "Daily net change minus buy and hold’s, by day" : "Daily net profit and loss");
    element("days").dataset.metric = calendarMetric;
    const [year,number] = month.split("-").map(Number);
    const offset = (new Date(Date.UTC(year,number-1,1)).getUTCDay()+6)%7;
    const length = new Date(Date.UTC(year,number,0)).getUTCDate();
    const slots = 7*Math.ceil((offset+length)/7);
    for (let slot=0; slot<slots; slot++) {
      const n = slot-offset+1;
      const inMonth = n>=1 && n<=length;
      const iso = month+"-"+String(n).padStart(2,"0");
      const row = byDate.get(iso);
      const cell = document.createElement(row ? "button" : "div");
      const gap = row && relative ? versusHolding(row) : null, shown = !row ? null : relative ? gap : row.pnl;
      cell.className = "cell "+(row ? (shown === null ? "na" : color(shown)) : inMonth ? "na" : "blank");
      if (inMonth) {
        const label = document.createElement("b"); label.textContent = n;
        const amount = document.createElement("span"); amount.className="amt";amount.textContent=shown === null ? "—" : dollars(shown,true);
        cell.append(label,amount);
        if (amount.textContent.length > 9) amount.classList.add("long");
        if (row && relative && shown !== null) { const tag = document.createElement("small"); tag.className = "vs"; tag.textContent = "vs hold"; cell.append(tag); }
      }
      if (row) {
        const spoken = !relative ? dollars(row.pnl,true) : gap === null ? "no buy-and-hold record for this day" : dollars(gap,true)+" versus buy and hold, "+standing(gap);
        if (relative && gap !== null) tally[gap > 0 ? "ahead" : gap < 0 ? "behind" : "level"] += 1;
        cell.dataset.day = iso; cell.dataset.metric = calendarMetric; cell.setAttribute("aria-label",dateLabel(iso)+", "+spoken); cell.title = spoken;
        cell.onclick = () => {
          day=iso;
          renderDay();
          renderRanks();
          if (balanceView) inspectBalance(balanceView.points.findIndex(point => point.date === day));
        };
      }
      cells.push(cell);
    }
    element("days").replaceChildren(...cells);
    const days_ = n => n + (n === 1 ? " trading day" : " trading days");
    element("calendarCounts").textContent = !relative ? "" : model === "buy_hold"
      ? "Buy and hold compared with itself is $0.00 on every day."
      : monthLabel(month) + ": " + labels[model] + " was ahead of buy and hold on " + days_(tally.ahead) + ", level on " + tally.level + " and behind on " + tally.behind + ". These are counts of days, not a measure of how much.";
    Object.assign(element("calendarCounts").dataset, tally);
    renderStandings(); renderRanks(); renderLastLeader(); renderDay(); renderCosts(monthLabel(month)); renderBalances(monthLabel(month)); renderTrades(monthLabel(month));
  }
  // Four-strategy standings for the whole saved period, from the page's own days and fills. Every amount stays a whole
  // number of the study's units (BigInt in an exact local run), so nothing is rounded before it is compared. Each
  // account is rebuilt here: the first balance is the first close minus that day's change, each close must follow from
  // the one before, the fees of all fills must be the saved fee total, the last close minus the first balance must be
  // the saved net, and gross minus fees must be that net. If anything disagrees the comparison says it is unavailable
  // and the rest of the page carries on. Session replay removes this whole view, so it never shows there.
  function standings() {
    const exact = Boolean(studies[study].exact), whole = value => exact ? typeof value === "bigint" : Number.isSafeInteger(value);
    const rows = [];
    let start = null;
    if (days.some((date, i) => i && date <= days[i - 1])) return {problem: "The saved trading dates are duplicated or out of order."};
    for (const key of strategies) {
      const account = models[key], name = labels[key];
      if (!account || !Array.isArray(account.days) || !account.days.length) return {problem: name + " has no saved days."};
      if (![account.net, account.gross, account.fees].every(whole)) return {problem: name + "’s saved totals are not exact amounts."};
      if (account.days.length !== days.length || account.days.some((row, index) => row.date !== days[index])) return {problem: name + " does not have one saved close for each of the same trading dates as buy and hold."};
      let equity = null, first = null, fees = zero(), orders = 0;
      let fillGross = 0n;
      const positions = new Map();
      for (const row of account.days) {
        if (!whole(row.equity) || !whole(row.pnl) || !Array.isArray(row.fills)) return {problem: name + " has an incomplete record for " + row.date + "."};
        if (equity === null) first = row.equity - row.pnl;
        else if (row.equity - equity !== row.pnl) return {problem: name + "’s closing balance on " + row.date + " does not follow from the previous close and that day’s change."};
        for (const fill of row.fills) {
          if (!whole(fill.fee) || fill.fee < 0) return {problem: name + " has a fill without an exact fee on " + row.date + "."};
          if (!Number.isSafeInteger(fill.shares) || fill.shares === 0 || !whole(fill.price) || fill.price <= 0 || !fill.symbol)
            return {problem: name + " has an invalid filled quantity, price or stock on " + row.date + "."};
          const quantity = (positions.get(fill.symbol) || 0) + fill.shares;
          if (quantity < 0) return {problem: name + " sold more shares than it held on " + row.date + "."};
          positions.set(fill.symbol, quantity);
          fillGross -= BigInt(fill.shares) * BigInt(fill.price);
          fees += fill.fee; orders += 1;
        }
        equity = row.equity;
      }
      const last = account.days[account.days.length - 1];
      if (last.cash != null && Array.isArray(last.stocks) && (!whole(last.cash) || last.stocks.some(position => !whole(position.value))
          || last.cash + last.stocks.reduce((sum, position) => sum + position.value, zero()) !== equity))
        return {problem: name + "’s final cash and holdings do not add up to its final closing balance."};
      if (!(first > 0)) return {problem: name + " has no positive starting balance."};
      if (start === null) start = first;
      else if (first !== start) return {problem: "The four accounts did not start with the same balance, so their results cannot be ranked side by side."};
      if (fees !== account.fees) return {problem: name + "’s fills carry " + dollars(fees) + " in order fees, but its saved fee total is " + dollars(account.fees) + "."};
      if (equity - first !== account.net) return {problem: name + "’s final closing balance minus its starting balance is " + dollars(equity - first, true) + ", but its saved net is " + dollars(account.net, true) + "."};
      if (account.gross - account.fees !== account.net) return {problem: name + "’s saved price P&L minus fees is not its saved net."};
      if ([...positions.values()].some(quantity => quantity !== 0)) return {problem: name + "’s trades leave shares after the final sale."};
      if (fillGross !== BigInt(account.gross)) return {problem: name + "’s trade prices and quantities do not reproduce the saved gross price P&L."};
      rows.push({key, start: first, gross: account.gross, fees, net: account.net, end: equity, orders});
    }
    const recorded = studies[study].config && studies[study].config.start;
    if (whole(recorded) && recorded !== start) return {problem: "The run records a starting balance of " + dollars(recorded) + ", but the closing balances start from " + dollars(start) + "."};
    const holding = rows.find(row => row.key === "buy_hold").net;
    for (const row of rows) {
      row.rank = 1 + rows.filter(other => other.net > row.net).length;
      row.tied = rows.filter(other => other.net === row.net).length > 1;
      row.gap = row.net - holding;
    }
    rows.sort((a, b) => order(b.net, a.net) || strategies.indexOf(a.key) - strategies.indexOf(b.key));
    return {rows, start};
  }
  // Net as a percentage of the starting balance, to hundredths of a percent, rounded half away from zero with whole
  // numbers only. A return too small to show as 0.01% says so instead of reading as zero.
  function returnText(net, start) {
    const amount = BigInt(net), base = BigInt(start), positive = amount < 0n ? -amount : amount, sign = amount < 0n ? "−" : amount > 0n ? "+" : "";
    const hundredths = (positive * 20000n + base) / (2n * base);
    if (hundredths === 0n) return amount === 0n ? "0.00%" : sign + "less than 0.01%";
    return sign + String(hundredths / 100n).replace(/\B(?=(\d{3})+$)/g, ",") + "." + String(hundredths % 100n).padStart(2, "0") + "%";
  }
  const nameList = keys => { const names = keys.map(key => labels[key]); return names.length < 3 ? names.join(" and ") : names.slice(0, -1).join(", ") + " and " + names[names.length - 1]; };
  function syncAddress(hash) {
    const query = new URLSearchParams(location.search);
    for (const key of ["study", "strategy", "date", "calendar", "scope", "rank", "basis", "stock"]) query.delete(key);
    for (const [key, value] of calendarQuery()) query.set(key, value);
    try { history.replaceState(null, "", "?" + query + (hash == null ? location.hash : hash)); } catch (error) { /* the view still switched */ }
  }
  // Each standings link opens that strategy's calendar on the day now selected, with the other calendar choices kept.
  function standingLinks() {
    if (!element("strategies")) return;
    for (const link of element("strategies").querySelectorAll("a[data-strategy]")) {
      const query = calendarQuery();
      query.set("strategy", link.dataset.strategy);
      if (!Object.hasOwn(models[link.dataset.strategy].attribution || {}, query.get("stock") || "")) query.delete("stock");
      link.href = "?" + query + "#calendar";
    }
  }
  function pickStanding(key, toCalendar) {
    model = key; tradePick = null;
    render();                       // the selected day and month stay as they are
    syncAddress(toCalendar ? "#calendar" : null);
    if (toCalendar) {
      element("calendar").scrollIntoView();
      element("monthTitle").tabIndex = -1; element("monthTitle").focus({preventScroll: true});
    } else {
      const again = element("strategies").querySelector('button[data-strategy="' + key + '"]');
      if (again) again.focus({preventScroll: true});
    }
  }
  function renderStandings() {
    const box = element("standings");
    if (!box) return;
    let found;
    try { found = standings(); } catch (error) { found = {problem: "The saved records could not be read as exact amounts."}; }
    const failed = Boolean(found.problem);
    box.dataset.state = failed ? "unavailable" : "ready";
    element("standingsProblem").hidden = !failed;
    element("standingsBox").hidden = failed;
    element("standingsNotes").replaceChildren();
    element("standingsIntro").textContent = failed ? "" : "The whole saved period, " + dateLabel(days[0]) + " to " + dateLabel(days[days.length - 1]) + ", for all four strategies on the same stocks and dates. Highest net after fees first.";
    if (failed) {
      element("strategies").replaceChildren();
      element("standingsProblem").textContent = "Four-strategy comparison unavailable. " + found.problem + " The figures could not be reconciled to the saved fills and closing balances, so no ranking is shown. The rest of this page is unaffected.";
      return;
    }
    const {rows, start} = found;
    element("strategies").replaceChildren(...rows.map(entry => {
      const row = document.createElement("tr"), head = document.createElement("th"), button = document.createElement("button"), link = document.createElement("a");
      const cell = (text, className) => { const td = row.insertCell(); td.textContent = text; td.className = "num" + (className ? " " + className : ""); return td; };
      row.dataset.strategy = entry.key; row.dataset.rank = entry.rank; row.dataset.tied = String(entry.tied);
      if (entry.key === model) row.className = "current";
      cell(entry.rank + (entry.tied ? " (tied)" : ""));
      head.scope = "row"; button.type = "button"; button.textContent = labels[entry.key]; button.dataset.strategy = entry.key;
      button.setAttribute("aria-pressed", String(entry.key === model));
      button.title = "Show " + labels[entry.key] + " in this page, keeping the selected day";
      button.onclick = () => pickStanding(entry.key, false);
      head.append(button); row.append(head);
      cell(dollars(entry.start)); cell(dollars(entry.gross, true), color(entry.gross)); cell(dollars(entry.fees)); cell(dollars(entry.net, true), color(entry.net));
      cell(dollars(entry.end)); cell(returnText(entry.net, entry.start), color(entry.net));
      cell(entry.key === "buy_hold" ? "baseline" : dollars(entry.gap, true), entry.key === "buy_hold" ? "" : color(entry.gap));
      link.textContent = "Calendar"; link.dataset.strategy = entry.key;
      link.setAttribute("aria-label", labels[entry.key] + ": open its calendar on the selected day");
      link.onclick = event => { if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return; event.preventDefault(); pickStanding(entry.key, true); };
      row.insertCell().append(link);
      return row;
    }));
    standingLinks();
    const notes = [], say = (text, id) => { const p = document.createElement("p"); p.textContent = text; p.dataset.note = id; notes.push(p); };
    const groups = [...new Set(rows.filter(row => row.tied).map(row => row.rank))].map(rank => rows.filter(row => row.rank === rank));
    for (const group of groups) say(nameList(group.map(row => row.key)) + " finished with exactly the same net, " + dollars(group[0].net, true) + ", so they share place " + group[0].rank
      + (group[0].rank + group.length <= rows.length ? " and the next place is " + (group[0].rank + group.length) : "") + ". Strategies in a tie are listed in the page’s usual order, which says nothing about which is better.", "tie");
    const leaders = rows.filter(row => row.rank === 1), top = leaders[0].net;
    if (top < 0) say("Every strategy lost money over this period. " + nameList(leaders.map(row => row.key)) + (leaders.length > 1 ? " rank first because they" : " ranks first because it") + " lost the least, " + dollars(top, true) + ". First place compares these four accounts with each other. It is not a profit.", "losing-first");
    else if (top === zero()) say("No strategy finished with a gain. " + nameList(leaders.map(row => row.key)) + (leaders.length > 1 ? " rank" : " ranks") + " first at " + dollars(top) + " net.", "flat-first");
    if (leaders.length === 1 && leaders[0].key === "buy_hold") say("Buy and hold finished first, so none of the three trading rules beat simply holding after fees in this period.", "holding-first");
    say("Each account started with " + dollars(start) + ", so ranking by net and by return gives the same order. Net is price P&L minus order fees, and the ending balance is the starting balance plus net, after every remaining share was sold at the final close. "
      + "Place is one plus the number of accounts with a strictly higher net. This describes one saved period and does not predict another.", "method");
    element("standingsNotes").replaceChildren(...notes);
  }
  element("study").replaceChildren(...Object.entries(studies).map(([k,s]) => new Option(s.title,k)));
  element("study").onchange = event => {
    tradePick = null;
    study=event.target.value;models=studies[study].models;days=models.buy_hold.days.map(row=>row.date);
    day=days[0];month=day.slice(0,7);render();
  };
  element("month").onchange = event => {
    month=event.target.value;day=days.find(d=>d.startsWith(month));render();
  };
  element("strategy").replaceChildren(...strategies.map(key => new Option(labels[key],key)));
  element("strategy").onchange = event => {model=event.target.value;tradePick=null;render();};
  if (element("exerciseLink")) element("exerciseLink").onclick = event => {
    // from the calendar straight to the exercise for the selected day, with its text ready to copy
    event.preventDefault();
    element("exercise").scrollIntoView();
    const area = element("exerciseText");
    if (area.hidden) { element("exerciseHead").tabIndex = -1; element("exerciseHead").focus({preventScroll:true}); } else area.focus({preventScroll:true});
    try { history.replaceState(null, "", location.search + "#exercise"); } catch (error) { /* the jump itself already happened */ }
  };
  if (element("exerciseCopy")) { element("exerciseCopy").onclick = copyExercise; element("exerciseText").onfocus = event => event.target.select(); }
  const showCalendar = metric => {
    calendarMetric = metric;
    render();                       // the selected day, month and strategy stay as they are
    const query = new URLSearchParams(location.search);
    for (const key of ["study", "strategy", "date", "calendar", "scope", "rank", "basis", "stock"]) query.delete(key);
    for (const [key, value] of calendarQuery()) query.set(key, value);
    try { history.replaceState(null, "", "?" + query + location.hash); } catch (error) { /* the view still switched */ }
  };
  element("calendarPnl").onclick = () => showCalendar("pnl");
  element("calendarHolding").onclick = () => showCalendar("holding");
  element("whyStock").onchange = event => {whyPick = event.target.value; renderWhy();};
  element("winners").onclick = () => {gainers=true;renderRanks();};
  element("rankScope").onchange=renderRanks;
  element("rankBasis").onchange = event => { rankBasis = event.target.value === "gap" ? "gap" : "own"; renderRanks(); };
  element("losers").onclick = () => {gainers=false;renderRanks();};
  render();
  function openLinkedComparison() {
    const current = location.hash || "#calendar";
    for (const a of document.querySelectorAll(".top nav a")) {
      if (a.hash === current && a.hash) a.setAttribute("aria-current", "location");
      else a.removeAttribute("aria-current");
    }
    if (location.hash === "#drawdownDetails") element("drawdownDetails").open = true;
    if (location.hash === "#costCompare") element("costCompare").open = true;
    if (location.hash === "#closingPnl") element("closingPnl").open = true;
    if (location.hash === "#lastLeader" && element("lastLeader")) element("lastLeader").open = true;
    if (location.hash === "#sellAll" && element("sellAll")) element("sellAll").open = true;
  }
  openLinkedComparison();
  window.addEventListener("hashchange",openLinkedComparison);
})();

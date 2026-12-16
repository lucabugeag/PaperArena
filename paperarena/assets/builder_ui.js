function startBuilder(study, dollars, returnText, initial) {
  "use strict";
  const $ = id => document.getElementById(id);
  const form = $("rules"), controls = form.elements, rows = study.models.buy_hold.days;
  const {options, simulate, presets} = StrategyBuilder;
  const {unit} = study, signed = amount => dollars(amount, true);
  const day = iso => new Date(iso + "T12:00:00Z").toLocaleDateString("en-US",
    {month:"short", day:"numeric", year:"numeric", timeZone:"UTC"});
  const signals = {
    up: "Gains more than", down: "Falls at least",
    above: "Above average", below: "At or below average",
    high: "New closing high", low: "New closing low"
  };
  const fields = ["entry","entryDays","entryPct","exit","exitDays","exitPct","start","fee"];
  const sides = ["entry","exit"];
  let result;
  const source = study.local || "Local prices";
  $("builderPeriod").textContent = [day(rows[0].date) + " – " + day(rows[rows.length - 1].date),
    rows.length + " sessions", rows[0].stocks.map(item => item.symbol).join(", ")].join(" · ");
  $("ruleSource").textContent = source + " Any account settings above apply only to this test.";
  document.title = "Strategy builder | PaperArena";
  document.body.classList.add("builder-view");
  $("dashboardView").remove();
  $("builder").hidden = false;
  document.querySelector("a.brand").href = "?";
  document.querySelector("a.skip").href = "#rules";
  document.querySelector("a.skip").textContent = "Skip to strategy rules";

  for (const side of sides) {
    for (const [key, text] of Object.entries(signals)) controls[side].add(new Option(text, key));
  }

  function explain() {
    for (const side of sides) {
      const kind = controls[side].value, n = controls[side + "Days"].value;
      const change = controls[side + "Pct"], hasChange = kind === "up" || kind === "down";
      change.parentElement.hidden = !hasChange;
      const count = n + (n === "1" ? " session" : " sessions");
      const conditions = {
        up: "The close rises more than " + change.value + "% over " + count + ".",
        down: change.value && Number(change.value) === 0 ? "The close is flat or down over " + count + "."
          : "The close falls at least " + change.value + "% over " + count + ".",
        above: "The close beats the average of the last " + count + ", including today.",
        below: "The close is at or below the average of the last " + count + ", including today.",
        high: "The close beats every close in the prior " + count + ".",
        low: "The close is below every close in the prior " + count + "."
      };
      $(side + "Hint").textContent = conditions[kind];
    }
  }

  function preset(key) {
    const rule = presets[key];
    if (!rule) return;
    controls.preset.value = key;
    sides.forEach((side, i) => {
      controls[side].value = rule[i * 2];
      controls[side + "Days"].value = rule[i * 2 + 1];
      controls[side + "Pct"].value = "0";
    });
  }

  function invalidate() {
    $("ruleError").hidden = true;
    $("dirty").hidden = false;
    $("resultPanel").hidden = true;
    $("builderOrders").hidden = true;
    result = null;
  }

  form.addEventListener("input", event => {
    const key = event.target.name;
    if (key === "preset") preset(controls.preset.value);
    else if (key !== "start" && key !== "fee") {
      controls.preset.value = "custom";
      if (sides.includes(key) && ["above","below"].includes(event.target.value)
          && controls[key + "Days"].value === "1") controls[key + "Days"].value = "5";
    }
    explain();
    invalidate();
  });

  function addRow(body, values) {
    const row = body.insertRow();
    for (const value of values) row.insertCell().textContent = value;
  }

  function ledger() {
    if (!result || !$("builderOrders").open) return;
    const account = result[$("logAccount").value];
    $("orderNote").textContent = account.fills.length + " orders filled. " + account.missed +
      " buy requests received no shares. Each fill incurs one fee.";
    $("tradeLog").replaceChildren();
    for (const item of account.fills) addRow($("tradeLog"), [item.date, item.session, item.symbol,
      item.shares > 0 ? "Buy" : "Sell", Math.abs(item.shares), dollars(item.price), dollars(item.fee), dollars(item.cash)]);
  }

  function chart() {
    if (!result) return;
    const box = $("raceChart"), {mine, hold} = result;
    const width = Math.max(230, box.clientWidth), h = width < 440 ? 170 : 205;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    function draw(tag, attrs, label = "") {
      const node = document.createElementNS(svg.namespaceURI, tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      node.textContent = label;
      svg.append(node);
      return node;
    }
    svg.setAttribute("viewBox", "0 0 " + width + " " + (h + 32));
    svg.setAttribute("role","img");
    svg.setAttribute("aria-label","Cumulative profit after fees. Inspect individual closes with the slider below.");
    let lo = 0n, hi = 0n;
    for (const account of [mine, hold]) for (const {net} of account.days) {
      if (net < lo) lo = net;
      if (net > hi) hi = net;
    }
    if (lo === hi) { lo -= unit; hi += unit; }
    const x = index => 6 + index / rows.length * (width - 12);
    const y = net => 20 + Number((hi - net) * 100000n / (hi - lo)) / 100000 * (h - 36);
    const axis = {fill:"var(--muted)","font-size":12};
    for (const level of [hi, hi - (hi - lo) / 2n, lo]) {
      draw("line", {x1:6, x2:width - 6, y1:y(level), y2:y(level), stroke:"var(--line)"});
    }
    draw("line",{x1:6,x2:width-6,y1:y(0n),y2:y(0n),stroke:"#60706e","stroke-dasharray":"3 5"});
    for (const level of [hi,lo]) {
      const amount = Number(level * 100n / unit) / 100;
      draw("text",{...axis,x:6,y:y(level)+(level === lo ? 15 : -6)}, amount.toLocaleString("en-US",
        {style:"currency",currency:"USD",notation:"compact",maximumFractionDigits:2}));
    }
    draw("text",{...axis,x:6,y:h+21},"Start");
    draw("text",{...axis,x:width-6,y:h+21,"text-anchor":"end"}, day(rows[rows.length-1].date));
    for (const account of [hold, mine]) {
      const points = ["6," + y(0n), ...account.days.map((row,i)=>x(i+1)+","+y(row.net))];
      draw("polyline", {points:points.join(" "),fill:"none",stroke:account === mine ? "var(--accent)" : "var(--benchmark)",
        "stroke-width":2.6,"stroke-linecap":"round","stroke-linejoin":"round"});
    }
    const guide = draw("line",{y1:12,y2:h-7,stroke:"var(--muted)","stroke-dasharray":"3 5"});
    const markers = ["var(--benchmark)","var(--accent)"].map(fill=>draw("circle",{r:5,fill,stroke:"var(--surface)","stroke-width":2}));
    const slider = $("inspectRun");
    function inspect(){
      const i = Number(slider.value), a = mine.days[i], b = hold.days[i];
      const xPos = x(i+1);
      guide.setAttribute("x1", xPos);
      guide.setAttribute("x2", xPos);
      [b,a].forEach((row,j)=>{
        markers[j].setAttribute("cx",xPos);
        markers[j].setAttribute("cy",y(row.net));
      });
      const readout = day(a.date) + " · Yours " + signed(a.net) + " · Hold " + signed(b.net);
      $("inspectValues").textContent = readout;
      slider.setAttribute("aria-valuetext",readout);
    }
    box.replaceChildren(svg);
    slider.oninput = inspect;
    box.onpointermove = box.onpointerdown = event => {
      if (event.type === "pointermove" && event.pointerType === "touch") return;
      slider.value = Math.round((event.clientX - box.getBoundingClientRect().left - 6) / (width - 12) * rows.length) - 1;
      inspect();
    };
    inspect();
  }

  function showFees() {
    if (!result || !$("feeImpact").open) return;
    const {settings} = result;
    const zero = settings.fee === 0n;
    $("feeImpact").querySelector("dl").hidden = $("feeOrders").hidden = zero;
    if (zero) {
      $("feeResult").textContent = "Both accounts already pay $0 per order. Try a positive fee to see its effect.";
      return;
    }
    result.impact ??= StrategyBuilder.feeImpact(study, settings, result);
    const {paidGap, freeGap, direct, allocation, change, mineBuy, holdBuy} = result.impact;
    const magnitude = dollars(change < 0n ? -change : change);
    $("feeResult").textContent = change === 0n ? "Your result relative to buy and hold stays the same without fees." :
      "Without fees, your result relative to buy and hold " +
      (change > 0n ? "improves" : "worsens") + " by " + magnitude + ".";
    for (const [id, value] of Object.entries({gapPaid:paidGap, gapFree:freeGap, gapFees:direct, gapOrders:allocation})) {
      $(id).textContent = signed(value);
      $(id).className = value > 0n ? "gain" : value < 0n ? "loss" : "zero";
    }
    const describe = (name, buy) => "On " + day(buy.date) + ", " + name + " bought " +
      buy.free + " " + buy.symbol + (buy.free === 1 ? " share" : " shares") +
      " without fees and " + buy.paid + " with fees.";
    const changes = [];
    if (mineBuy) changes.push(describe("your strategy", mineBuy));
    if (holdBuy) changes.push(describe("buy and hold", holdBuy));
    $("feeOrders").textContent = changes.length ?
      changes.join(" ") : "Both accounts made exactly the same trades as before.";
  }

  function render(settings) {
    const {mine, hold} = result;
    const gap = mine.net - hold.net;
    $("dirty").hidden = $("ruleError").hidden = true;
    $("resultPanel").hidden = $("builderOrders").hidden = false;
    $("outcome").className = gap > 0 ? "gain" : gap < 0 ? "loss" : "zero";
    $("outcome").textContent = gap === 0n ? "Tied with buy and hold" :
      dollars(gap < 0 ? -gap : gap) + (gap < 0 ? " behind" : " ahead of") + " buy and hold";
    $("yourNet").textContent = signed(mine.net);
    $("holdNet").textContent = signed(hold.net);
    const table = $("resultStats").tBodies[0];
    table.replaceChildren();
    for (const [name, format] of [
      ["Ending cash", a => dollars(a.cash)],
      ["Net return", a => returnText(a.net, settings.start)],
      ["Filled orders", a => a.fills.length],
      ["Fees paid", a => dollars(a.fees)],
      ["Max drawdown", a => (Number(a.drawdown) / 100).toFixed(2) + "%"]
    ]) addRow(table,[name, format(mine), format(hold)]);
    $("ruleSummary").textContent = (!mine.fills.length ? "Your strategy made no trades. " : "") +
      (!hold.fills.length ? "Buy and hold could not afford any shares. " : "") +
      "Up to " + study.config.cap + " shares per stock. Both accounts sell any remaining shares at the final close.";
    $("inspectRun").max = rows.length - 1;
    $("inspectRun").value = rows.length - 1;
    chart();
    ledger();
    showFees();
  }

  function run(updateAddress = true) {
    const values = {};
    for (const key of fields) {
      const input = controls[key];
      values[key] = input.parentElement.hidden ? "0" : input.value.trim();
    }
    let settings;
    try {
      settings = options(values, unit);
      result = {settings, mine:simulate(study, settings), hold:simulate(study, settings, true)};
    } catch (error) {
      invalidate();
      $("ruleError").textContent = error.message;
      $("ruleError").hidden = false;
      return;
    }
    render(settings);
    $("ruleLink").href = "?view=builder#" + new URLSearchParams(values);
    $("ruleLink").hidden = location.protocol === "file:";
    $("ruleLink").textContent = navigator.clipboard ? "Copy test link" : "Link to this test";
    if (updateAddress && !$("ruleLink").hidden) {
      try { history.replaceState(null, "", $("ruleLink").href); } catch { /* Link remains available. */ }
    }
    return true;
  }

  function reset() {
    preset("momentum1");
    for (const key of ["start","fee"]) controls[key].value = dollars(study.config[key]).replace(/[$,]/g, "");
    $("logAccount").value = "mine";
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    if (!run()) return;
    form.dispatchEvent(new Event("paperarena:comparison"));
    if (matchMedia("(max-width: 860px)").matches) {
      $("comparison").focus({preventScroll:true});
      $("comparison").scrollIntoView({block:"start"});
    }
  });
  $("clearRules").onclick = () => {reset(); explain(); run();};
  $("ruleLink").onclick = async event => {
    if (!navigator.clipboard) return;
    event.preventDefault();
    try {
      await navigator.clipboard.writeText($("ruleLink").href);
      $("ruleLink").textContent = "Link copied";
    } catch {
      $("ruleLink").textContent = "Hold or right-click to copy";
    }
  };
  $("logAccount").onchange = ledger;
  $("builderOrders").ontoggle = ledger;
  $("feeImpact").ontoggle = showFees;
  window.addEventListener("resize", chart);

  function restore() {
    reset();
    if (Object.hasOwn(presets, initial)) preset(initial);
    const saved = new URLSearchParams(location.hash.slice(1));
    if (saved.has("entry")) {
      controls.preset.value = "custom";
      for (const key of fields) controls[key].value = saved.get(key) || "";
      for (const [key, [entry, n, exit, m]] of Object.entries(presets)) {
        if (saved.get("entry") === entry && Number(saved.get("entryDays")) === n &&
            saved.get("exit") === exit && Number(saved.get("exitDays")) === m &&
            Number(saved.get("entryPct")) === 0 && Number(saved.get("exitPct")) === 0) controls.preset.value = key;
      }
    }
    explain();
    // Keep the incoming link intact until a visitor changes the test.
    run(false);
  }
  window.addEventListener("hashchange", () => {
    if (location.hash.startsWith("#entry=")) restore();
  });
  restore();
}

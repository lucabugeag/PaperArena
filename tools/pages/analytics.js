// Hosted demo only. Keep every reported label fixed, regardless of the current URL or selection.
(() => {
  "use strict";
  if (location.origin !== "https://lucabugeag.github.io" ||
      !["/PaperArena/", "/PaperArena/index.html"].includes(location.pathname) ||
      navigator.globalPrivacyControl || navigator.doNotTrack === "1" ||
      window.doNotTrack === "1" || window.top !== window || !window.fetch) return;

  const sent = new Set();
  function count(label, event = true) {
    if (sent.has(label)) return;
    sent.add(label);
    const url = "https://lucabugeag.goatcounter.com/count?p=" +
      encodeURIComponent(label) + (event ? "&e=1" : "");
    // Never forward cookies, the referring page or the current URL. No remote code.
    window.fetch(url, {
      mode: "no-cors", credentials: "omit", referrerPolicy: "no-referrer",
      cache: "no-store", keepalive: true
    }).catch(() => {}); // Blocking counts must never interrupt the demo.
  }

  count("/PaperArena/", false);
  const source = new URLSearchParams(location.search).get("from");
  switch (source) {
    case "github": count("from-github"); break;
    case "reddit": count("from-reddit"); break;
    case "hn": count("from-hn"); break;
    case "linkedin": count("from-linkedin"); break;
    case "discord": count("from-discord"); break;
  }

  const on = (selector, type, label) =>
    document.querySelector(selector)?.addEventListener(type, () => count(label), {once: true});
  on("#repoLink", "click", "open-github");
  if (document.body.classList.contains("builder-view")) {
    count("open-builder");
    // Only a successful manual submission emits this event. No form data is read.
    on("#rules", "paperarena:comparison", "run-comparison");
  } else if (document.body.classList.contains("replay-view")) {
    count("open-replay");
    // The status changes for both button clicks and keyboard steps.
    const observer = new MutationObserver(() => {
      observer.disconnect();
      count("step-replay");
    });
    observer.observe(document.querySelector("#replayStatus"), {childList: true});
  } else {
    on("#strategy", "change", "change-strategy");
    on("#calendarHolding", "click", "compare-holding");
    on('.top a[href="#standings"]', "click", "open-standings");
  }
})();

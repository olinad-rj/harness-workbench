const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");

const root = process.argv[2];
const html = fs.readFileSync(path.join(root, "ui/index.html"), "utf8");
const appJs = fs.readFileSync(path.join(root, "ui/app.js"), "utf8");
const errors = [];
const calls = [];

const state = {
  providers: { openrouter: { hasKey: true, enabled: false } }, superFallbackEnabled: true, multiAgentsEnabled: true,
  catalog: { nvidia: [{ id: "nvidia/x-model", name: "X Model", ctx: 131072, tier: 1 }], openrouter: [], hermes: [], opencode: [] },
  activeTargetsCount: 0, chainPreview: "", usage: {}, superChain: []
};
const api = new Proxy({}, {
  get: (_, name) => async (...args) => {
    calls.push([name, ...args]);
    if (name === "get_state") return JSON.parse(JSON.stringify(state));
    return { success: true, message: "ok" };
  }
});

const dom = new JSDOM(html.replace(/<script src="app\.js"><\/script>/, ""), {
  runScripts: "outside-only", pretendToBeVisual: true, url: "http://localhost/"
});
const { window } = dom;
window.pywebview = { api };
window.addEventListener("error", (e) => errors.push(String(e.message)));
window.console.error = (...a) => errors.push(a.map(String).join(" "));
window.confirm = () => true;
window.eval(appJs);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  await wait(300);
  const doc = window.document;

  // 1. Clicking a provider row opens its modal
  doc.querySelector(".prov-nvidia").click();
  const modalNvidia = doc.getElementById("modalNvidia");
  console.log("modal opens on row click:", modalNvidia.classList.contains("open"));

  // 2. Clicking inside the switch area must not open the modal (data-stop)
  modalNvidia.classList.remove("open");
  const sw = doc.getElementById("switchOpenRouter");
  sw.click();
  console.log("switch click does not open modal:", !doc.getElementById("modalOpenRouter").classList.contains("open"));

  // 3. Changing a switch calls the toggle with the checked state
  sw.checked = true;
  sw.dispatchEvent(new window.Event("change", { bubbles: true }));
  await wait(50);
  const toggle = calls.find((c) => c[0] === "toggle_provider");
  console.log("toggle_provider call:", JSON.stringify(toggle));

  // 4. Backdrop click closes the modal, inner click does not
  modalNvidia.classList.add("open");
  modalNvidia.querySelector(".modal-box").click();
  console.log("inner click keeps modal open:", modalNvidia.classList.contains("open"));
  modalNvidia.click();
  console.log("backdrop click closes modal:", !modalNvidia.classList.contains("open"));

  // 5. Enter on the manual-model input calls add_manual_model
  const input = doc.getElementById("manualIdNvidia");
  input.value = "meta/llama-3.1-405b-instruct";
  input.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  await wait(50);
  console.log("add_manual_model call:", JSON.stringify(calls.find((c) => c[0] === "add_manual_model")));

  // 6. Keyboard activation on a provider row (Enter on the row itself)
  calls.length = 0;
  const row = doc.querySelector(".prov-openrouter");
  row.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  console.log("row Enter opens modal:", doc.getElementById("modalOpenRouter").classList.contains("open"));

  // 7. Manual token toggle works on its first click (hidden attribute start state)
  const box = doc.getElementById("manualTokenBox");
  const btn = [...doc.querySelectorAll("[data-action='toggleManualToken']")][0];
  console.log("token box starts hidden:", box.hidden);
  btn.click();
  console.log("token box visible after first click:", !box.hidden && box.style.display === "block");

  // 8. Table header sorting is wired
  const th = doc.querySelector("th[data-action='setTableSort']");
  console.log("table header wired:", !!th);

  console.log("errors:", errors.length ? errors.slice(0, 5) : "none");
  process.exit(errors.length ? 1 : 0);
})();

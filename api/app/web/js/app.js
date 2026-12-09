import { session, get } from "./api.js";
import { h, clear, errMsg } from "./ui.js";
import overview from "./pages/overview.js";
import runs from "./pages/runs.js";
import datasets from "./pages/datasets.js";
import evaluators from "./pages/evaluators.js";
import annotate from "./pages/annotate.js";
import recommendations from "./pages/recommendations.js";
import failureModes from "./pages/failure-modes.js";
import traces from "./pages/traces.js";

const ROUTES = [
  ["overview", "Overview", overview], ["runs", "Runs", runs], ["datasets", "Datasets", datasets],
  ["evaluators", "Evaluators", evaluators], ["annotate", "Annotation queue", annotate],
  ["recommendations", "Recommendations", recommendations], ["failure-modes", "Failure modes", failureModes],
  ["traces", "Traces", traces],
];
const $ = (id) => document.getElementById(id);
let cleanup = null;

// theme
const root = document.documentElement;
const saved = localStorage.getItem("ep_theme");
if (saved) root.dataset.theme = saved;
$("theme").addEventListener("click", () => {
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  localStorage.setItem("ep_theme", root.dataset.theme);
});

function showSignin(msg = "") {
  $("shell").hidden = true; $("signin").hidden = false;
  $("signin-error").textContent = msg;
  $("si-key").focus();
}

async function enter() {
  $("signin").hidden = true; $("shell").hidden = false;
  clear($("nav")).append(...ROUTES.map(([id, label]) => h("a", { href: "#/" + id, dataset: { r: id } }, label)));
  try {
    const me = await get("/v1/projects/me");
    $("whoami").textContent = [me.name || me.project?.name, me.role || me.key_role].filter(Boolean).join(" · ");
    sessionStorage.setItem("ep_role", me.role || me.key_role || "");
  } catch (e) { $("whoami").textContent = ""; }
  render();
}

async function render() {
  if (cleanup) { cleanup(); cleanup = null; }
  const [, id = "overview", ...rest] = location.hash.replace(/^#/, "").split("/");
  const route = ROUTES.find((r) => r[0] === id) || ROUTES[0];
  document.querySelectorAll("#nav a").forEach((a) => (a.dataset.r === route[0] ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  const main = clear($("main"));
  document.title = `${route[1]} · EvalPlane`;
  main.append(h("h1", {}, route[1]));
  try {
    const c = await route[2](main, rest.map(decodeURIComponent));
    if (typeof c === "function") cleanup = c;
  } catch (e) { main.append(h("p", { class: "banner bad", role: "alert" }, errMsg(e))); }
  main.focus({ preventScroll: true });
}

$("signin-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = new FormData(ev.target);
  session.set(f.get("key").trim(), f.get("base").trim());
  try { await get("/v1/projects/me"); ev.target.reset(); await enter(); }
  catch (e) { session.clear(); showSignin(errMsg(e)); }
});
$("signout").addEventListener("click", () => { session.clear(); showSignin(); });
window.addEventListener("ep-unauthorized", () => { session.clear(); showSignin("Session expired or key invalid."); });
window.addEventListener("hashchange", () => { if (session.key) render(); });

if (session.key) enter(); else showSignin();

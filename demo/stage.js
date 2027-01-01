// Draws the film at any moment t. Everything is a pure function of t, so frames can be made in any order.
const E = (x) => { x = Math.min(1, Math.max(0, x)); return 1 - Math.pow(1 - x, 3.2); };
const io = (x) => { x = Math.min(1, Math.max(0, x)); return x < .5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2; };
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
let line, scenes, facts, items = [], runs = [];

// "2+0.4" is 0.4 s after sentence 2 of the scene starts, "2e" is when it ends, "end" is the scene's end.
function at(scene, when) {
  if (when === undefined) return Infinity;
  const [, n, e, plus] = /^(end|\d+)(e?)([+-][\d.]+)?$/.exec(when);
  const base = n === "end" ? scene.end : n === "0" ? scene.start : scene.sentences[n - 1][e ? "end" : "start"];
  return base + Number(plus || 0);
}

const effects = {
  up: (el, p) => { el.style.opacity = p; el.style.translate = `0 ${(1 - p) * 34}px`; },
  left: (el, p) => { el.style.opacity = p; el.style.translate = `${(1 - p) * -50}px 0`; },
  right: (el, p) => { el.style.opacity = p; el.style.translate = `${(1 - p) * 70}px 0`; },
  fade: (el, p) => { el.style.opacity = p; },
  pop: (el, p) => { el.style.opacity = Math.min(1, p * 1.6); el.style.scale = 1.22 - .22 * p; },
  draw: (el, p) => { el.style.opacity = p > 0 ? 1 : 0; el.style.strokeDashoffset = 1 - p; },
  type: (el, p, raw) => { el.textContent = el.dataset.full.slice(0, Math.round(raw * el.dataset.full.length)); },
  count: (el, p) => { el.textContent = Math.round(p * Number(el.dataset.full)).toLocaleString("en-US"); },
};

window.prepare = async (timeline, found) => {
  line = timeline; facts = found;
  for (const el of $$("[data-fact]")) el.textContent = el.dataset.fact.split(".").reduce((o, k) => o[k], facts);
  scenes = timeline.scenes.map((s) => ({ ...s, el: $("#" + s.id) }));
  for (const scene of scenes) {
    for (const el of $$("[data-in]", scene.el)) {
      const fx = el.dataset.fx || "up";
      if (fx === "type" || fx === "count") el.dataset.full = el.textContent;
      if (fx === "draw") { el.setAttribute("pathLength", 1); el.style.strokeDasharray = 1; }
      items.push({ el, fx, in: at(scene, el.dataset.in), out: at(scene, el.dataset.out), long: Number(el.dataset.long || .7) });
    }
    if (scene.el.dataset.run) runs.push(playerOf(scene));
  }
  await document.fonts.ready;
};

// A scene with data-run plays a recorded run. data-clock says which minute of the run is shown when.
const W = 1010, H = 500;
function playerOf(scene) {
  const el = scene.el, run = facts[el.dataset.run], what = el.dataset.what, top = Number(el.dataset.top), end = Number(el.dataset.end);
  const clock = el.dataset.clock.split("|").map((x) => { const [when, minute] = x.trim().split(" "); return [at(scene, when), Number(minute)]; });
  const x = (m) => (m / end) * W, y = (v) => H - (v / top) * H;
  const svg = $(".plot", el), word = el.dataset.unit || "";
  let grid = "";
  for (const v of [0, .5, 1]) grid += `<line x1="0" x2="${W}" y1="${y(v * top)}" y2="${y(v * top)}" stroke="#2C3856" stroke-width="2"/><text x="-18" y="${y(v * top) + 8}" text-anchor="end">${word ? v * 100 + word : Math.round(v * top)}</text>`;
  for (let m = 0; m <= end; m += 10) grid += `<text x="${x(m)}" y="${H + 42}" text-anchor="middle">${m} min</text>`;
  if (what === "share") grid += `<line x1="0" x2="${W}" y1="${y(facts.limit)}" y2="${y(facts.limit)}" stroke="#F2C879" stroke-width="4" stroke-dasharray="14 10"/><text x="${W}" y="${y(facts.limit) - 16}" text-anchor="end" style="fill:#F2C879">Limit: ${facts.limit * 100}% for 5 min</text>`;
  svg.innerHTML = grid + `<g class="fault"><line x1="${x(run.fault)}" x2="${x(run.fault)}" y1="-14" y2="${H}" stroke="#FF9A8B" stroke-width="4"/><text x="${x(run.fault) + 16}" y="12" style="fill:#FF9A8B">We change the answers</text></g>`
    + `<path class="area" fill="#FF9A8B" opacity=".16"/><path class="curve" fill="none" stroke="#FF9A8B" stroke-width="7" stroke-linejoin="round"/><circle class="tip" r="11" fill="#FF9A8B"/>`;
  return { scene, el, run, what, clock, x, y };
}

function drawRun({ scene, el, run, what, clock, x, y }, t) {
  let i = Math.max(0, clock.findLastIndex((c) => c[0] <= t));
  const a = clock[i], b = clock[i + 1] || a, minute = b === a ? a[1] : a[1] + (b[1] - a[1]) * Math.min(1, (t - a[0]) / (b[0] - a[0]));
  const shown = run.rows.filter((r) => r.minute <= minute), last = shown.at(-1) || run.rows[0];
  const points = (shown.length ? shown : [last]).map((r) => `${x(r.minute).toFixed(1)} ${y(r[what]).toFixed(1)}`);
  if (minute > last.minute) points.push(`${x(minute).toFixed(1)} ${y(last[what]).toFixed(1)}`);
  $(".curve", el).setAttribute("d", "M" + points.join("L"));
  $(".area", el).setAttribute("d", `M0 ${H}L` + points.join("L") + `L${points.at(-1).split(" ")[0]} ${H}Z`);
  const [cx, cy] = points.at(-1).split(" "); $(".tip", el).setAttribute("cx", cx); $(".tip", el).setAttribute("cy", cy);
  $(".fault", el).style.opacity = E((minute - run.fault + .05) / .8);
  const say = { minute: Math.floor(minute), up: last.up ? "Yes" : "No", failed: Math.round(last.failed * 100) + "%", seconds: last.seconds.toFixed(1) + " s" };
  for (const s of $$("[data-live]", el)) s.textContent = say[s.dataset.live];
  for (const s of $$("[data-alert]", el)) { const p = run.alert && minute >= run.alert ? E((t - timeOf(clock, run.alert)) / .6) : 0; const shown = s.dataset.alert === "yes" ? p : 1 - p; s.style.opacity = shown; if (s.dataset.alert === "yes") s.style.translate = `${(1 - p) * 60}px 0`; }
}

function timeOf(clock, minute) {
  const i = clock.findIndex((c) => c[1] >= minute), b = clock[i], a = clock[i - 1];
  return a[0] + (b[0] - a[0]) * (minute - a[1]) / (b[1] - a[1]);
}

window.seek = (t) => {
  let said = "";
  scenes.forEach((s, i) => {
    const first = i === 0, last = i === scenes.length - 1;
    const p = Math.min(first ? E(t / .8) : E((t - s.start) / .5), last ? E((s.end - t) / 1.2) : E((s.end - t) / .35));
    s.el.style.opacity = p; s.el.style.visibility = p > 0 ? "visible" : "hidden";
    for (const x of s.sentences) if (t >= x.start - .08 && t < x.end + .28) said = x.text;
  });
  for (const x of items) {
    const p = E((t - x.in) / x.long), raw = Math.min(1, Math.max(0, (t - x.in) / x.long));
    effects[x.fx](x.el, p, raw);
    if (t > x.out) { x.el.style.opacity = 1 - E((t - x.out) / .4); }
  }
  for (const r of runs) if (t > r.scene.start - 1 && t < r.scene.end + 1) drawRun(r, t);
  const caption = $("#caption span"); caption.textContent = said; caption.style.visibility = said ? "visible" : "hidden";
  $("#bar").style.width = (t / line.seconds) * 100 + "%";
  $("#bg").style.transform = `scale(1.12) translate(${Math.sin(t / 17) * 28}px, ${Math.cos(t / 13) * 20}px)`;
  $("#mark").style.opacity = E((t - scenes[2].start) / .6) * E((scenes.at(-1).sentences[1].start - t) / .5);
};

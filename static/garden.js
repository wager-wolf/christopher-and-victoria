/* Enchanted-garden botanical drawings shared by every guest page */
{
const $ = s => document.querySelector(s);
/* ---------- botanical library (watercolor style) ---------- */
const NS = document.querySelector("svg defs");
const PAL = {
  blush: ["#a85f5b", "#d4908a", "#f0c4bc", "#fbe6e0", "#8e4a48"],
  cream: ["#c9ad83", "#e8d6b6", "#f7eedd", "#fffbf3", "#b8966a"],
  mauve: ["#8d5a66", "#b98390", "#dcb2ba", "#f3dde0", "#74424f"]
};
let defsHtml = "";
for (const k in PAL) {
  const [d, m, l, t, c] = PAL[k];
  defsHtml += `<linearGradient id="gP-${k}" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="${d}"/><stop offset=".45" stop-color="${m}"/><stop offset=".85" stop-color="${l}"/><stop offset="1" stop-color="${t}"/></linearGradient>
  <radialGradient id="gC-${k}" cx=".5" cy=".5" r=".6"><stop offset="0" stop-color="${c}"/><stop offset=".7" stop-color="${d}"/><stop offset="1" stop-color="${m}"/></radialGradient>`;
  const petal = (sc, rot, op) => `<path d="M0 -1.5C-12 -3 -14.5 -18 -6 -21.5C-2 -23 2 -23 6 -21.5C14.5 -18 12 -3 0 -1.5Z" fill="url(#gP-${k})" stroke="${d}" stroke-width=".35" stroke-opacity=".55" opacity="${op}" transform="rotate(${rot}) scale(${sc})"/>`;
  let g = `<g id="rose-${k}">`;
  for (let i = 0; i < 9; i++) g += petal(1, i * 40, .96);
  for (let i = 0; i < 7; i++) g += petal(.76, i * 51 + 22, 1);
  for (let i = 0; i < 5; i++) g += petal(.52, i * 72 + 10, 1);
  for (let i = 0; i < 4; i++) g += petal(.32, i * 90 + 40, 1);
  g += `<circle r="4.2" fill="url(#gC-${k})"/><path d="M-2.6 1.2C-3.2-2 1-3.6 3-1.2C4.6 1 2.2 3.6-.4 3M-1 .4C-.6-1.2 1.4-1 1.2.6" fill="none" stroke="${m}" stroke-width=".6" stroke-linecap="round" opacity=".55"/></g>`;
  defsHtml += g;
  /* rosebud */
  defsHtml += `<g id="bud-${k}"><path d="M0 0C-3 -2-3.5-6-2-9C-1-6 0-4 0-2C0-4 1-6 2-9C3.5-6 3-2 0 0Z" fill="#4a7256"/><path d="M0-4C-5-6-5.5-13-1.5-16.5C0-17.4 1-17.4 2-16.5C5.5-13 5-6 0-4Z" fill="url(#gP-${k})" stroke="${d}" stroke-width=".3"/><path d="M-1.5-14C0-12 1-9 .5-5.5" fill="none" stroke="${d}" stroke-width=".5" opacity=".6"/></g>`;
}
defsHtml += `<g id="leafA"><path d="M0 0C7-5.6 20-6.8 31 0C20 6.8 7 5.6 0 0Z" fill="url(#gLeafA)"/><path d="M1 0Q16-.9 29 0M8-.3l4-3.2M14-.5l4.5-3.4M20-.4l4-2.6M8 .3l4 3.2M14 .5l4.5 3.4M20 .4l4 2.6" fill="none" stroke="#d9e8d6" stroke-width=".45" stroke-opacity=".5"/></g>
<g id="leafB"><path d="M0 0C7-5.6 20-6.8 31 0C20 6.8 7 5.6 0 0Z" fill="url(#gLeafB)"/><path d="M1 0Q16-.9 29 0M9-.3l4-3M16-.5l4-3M9 .3l4 3M16 .5l4 3" fill="none" stroke="#cfe0cc" stroke-width=".45" stroke-opacity=".45"/></g>
<g id="euc"><path d="M0 0Q20-2.5 42 0" fill="none" stroke="#7d8f80" stroke-width=".9"/>${[6, 14, 22, 30, 37].map((x, i) => { const r = 5.2 - i * .55; return `<ellipse cx="${x}" cy="${-r * .75}" rx="${r * 1.15}" ry="${r * .8}" fill="url(#gEuc)" stroke="#5f7b6b" stroke-width=".3" opacity=".95" transform="rotate(-18 ${x} ${-r * .75})"/><ellipse cx="${x + 2}" cy="${r * .75}" rx="${r * 1.15}" ry="${r * .8}" fill="url(#gEuc)" stroke="#5f7b6b" stroke-width=".3" opacity=".95" transform="rotate(18 ${x + 2} ${r * .75})"/>`; }).join("")}<ellipse cx="43" cy="0" rx="2.6" ry="2.3" fill="url(#gEuc)"/></g>
<g id="fern"><path d="M0 0Q22-1.5 44 0" fill="none" stroke="#3f6449" stroke-width=".7"/>${Array.from({ length: 9 }, (_, i) => { const x = 4 + i * 4.6, s = 1 - i * .08; return `<path d="M${x} 0q3-${5 * s} ${7 * s}-${6 * s}q-2 ${3 * s}-${7 * s} ${6 * s}zM${x} 0q3 ${5 * s} ${7 * s} ${6 * s}q-2-${3 * s}-${7 * s}-${6 * s}z" fill="#4f7a5c"/>`; }).join("")}</g>
<g id="blossom">${[0, 72, 144, 216, 288].map(r => `<path d="M0 0C-5.2-2.5-5.6-9.2 0-10.6C5.6-9.2 5.2-2.5 0 0Z" fill="url(#gBlossom)" stroke="#d8c3ad" stroke-width=".3" transform="rotate(${r})"/>`).join("")}<circle r="2" fill="#d8b25a"/>${[0, 72, 144, 216, 288].map(r => `<circle cx="0" cy="-3.2" r=".55" fill="#a8813a" transform="rotate(${r + 36})"/>`).join("")}</g>
<g id="bb"><path d="M0 0Q4-8 2-16M0 0Q-5-6-9-11M1-7Q6-10 9-14M-4-5Q-3-11-5-15" fill="none" stroke="#8aa08f" stroke-width=".45"/>${[[2, -16], [-9, -11], [9, -14], [-5, -15], [4, -18], [-1, -19], [11, -11], [-11, -14], [6, -12]].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="1.3" fill="#fffdf8" stroke="#d9d2c4" stroke-width=".25"/>`).join("")}</g>`;
NS.insertAdjacentHTML("beforeend", defsHtml);

const U = (id, x, y, rot = 0, s = 1) => `<use href="#${id}" transform="translate(${(+x).toFixed(1)} ${(+y).toFixed(1)}) rotate(${(+rot).toFixed(0)}) scale(${(+s).toFixed(2)})"/>`;
const at = (a, r) => { const t = a * Math.PI / 180; return [200 + r * Math.cos(t), 200 + r * Math.sin(t)]; };
let seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;

/* greenery ring */
let G = `<circle cx="200" cy="200" r="171" fill="none" stroke="#5b7a62" stroke-width="1.1" opacity=".8"/>`;
for (let i = 0; i < 64; i++) {
  const a = i * 5.625 + rnd() * 3, out = i % 2, r = 171 + (out ? 2 : -2);
  const [x, y] = at(a, r);
  G += U(i % 3 ? "leafA" : "leafB", x, y, a + 90 + (out ? -34 : 34) + (rnd() * 14 - 7), .42 + rnd() * .22);
}
for (const a of [82, 160, 280, 330]) { const [x, y] = at(a, 172); G += U("euc", x, y, a + 90, .55); }
if ($("#green")) $("#green").innerHTML = `<g filter="url(#softL)">${G}</g>`;

/* two flower clusters, Canva style: heavy top-left, lighter bottom-right */
const cluster = (A, k) => {
  let o = "", p = (da, dr) => at(A + da, 171 + dr);
  const greens = [["euc", -24, 2, -90, 1.05], ["euc", 24, -2, 90, 1.05], ["fern", -16, 8, -100, .95], ["fern", 18, -8, 80, .9],
                  ["leafB", -10, 16, -60, .75], ["leafA", 12, 16, 60, .7], ["leafA", -6, -18, -130, .7], ["leafB", 8, -16, 130, .65],
                  ["euc", -4, 20, 0, .8], ["euc", 4, -22, 180, .75]];
  greens.forEach(([id, da, dr, rot, s]) => { const [x, y] = p(da * k, dr); o += U(id, x, y, A + rot, s * k); });
  [[-20, -6], [22, 6], [-2, 22]].forEach(([da, dr]) => { const [x, y] = p(da * k, dr); o += U("bb", x, y, A + 90 + da * 3, .9 * k); });
  const flowers = [["bud-blush", -17, -3, -70, .95], ["bud-cream", 18, 4, 100, .85],
    ["rose-cream", -9, 6, 10, 1.0], ["rose-mauve", 9, -5, 40, .78], ["rose-blush", 0, 0, 0, 1.38],
    ["rose-cream", 13, 9, 70, .6], ["blossom", -14, -13, 0, .8], ["blossom", 4, 19, 30, .9], ["blossom", 19, -7, 15, .7], ["blossom", -21, 9, 50, .65]];
  flowers.forEach(([id, da, dr, rot, s]) => { const [x, y] = p(da * k, dr * k); o += U(id, x, y, A + rot, s * k); });
  return o;
};
let F = cluster(218, 1) + cluster(36, .78);
[[300, 0], [128, 0], [332, 4], [104, -3]].forEach(([a, dr], i) => { const [x, y] = at(a, 171 + dr); F += U(i % 2 ? "bb" : "blossom", x, y, a + 90, i % 2 ? .7 : .6); });
if ($("#flowers")) $("#flowers").innerHTML = F;

const leaf = (x, y, rot, s, fill) => U(/2f5640|leaf2/.test(fill) ? "leafB" : "leafA", x, y, rot, s * .85);
const rose = (x, y, s) => `<g filter="url(#soft)">${U("rose-blush", x, y, 0, s * .62)}</g>`;
const bloom = (x, y, s) => U("blossom", x, y, 0, s * .75);
/* section flourish: a stem with leaves and a rose in the middle */
const orn = (() => { let o = `<path d="M8 22C50 6 70 34 95 20C120 6 140 34 182 18" fill="none" stroke="var(--gold)" stroke-width="1.2"/>`;
  for (let i = 0; i < 8; i++) { const x = 18 + i * 21 + (i > 3 ? 14 : 0) - (i > 3 ? 0 : 6); if (Math.abs(x - 95) < 16) continue; const y = 20 + Math.sin(x / 14) * 7; o += leaf(x, y, (i % 2 ? -40 : 140) + (x > 95 ? 180 : 0), .62, i % 2 ? "var(--leaf)" : "var(--leaf2)"); }
  return o + rose(95, 20, .82) + bloom(72, 15, .7) + bloom(118, 26, .7); })();
const REG = !!document.querySelector(".regstage");
document.querySelectorAll(".orn").forEach(s => { s.setAttribute("viewBox", "0 0 190 40"); s.innerHTML = `<image href="/static/img/${REG ? "reg-divider" : "rose-divider"}.png" x="0" y="0" width="190" height="40" preserveAspectRatio="xMidYMid meet"/>`; });
/* hanging vines from the top corners of the hero */
const vine = (() => { let v = "", pts = [];
  for (let t = 0; t <= 1.0001; t += .04) { const x = 300 * (1 - t) ** 3 * 0 + 3 * (1 - t) ** 2 * t * 140 + 3 * (1 - t) * t * t * 40 + t ** 3 * 70, y = 3 * (1 - t) ** 2 * t * 20 + 3 * (1 - t) * t * t * 120 + t ** 3 * 280; pts.push([x, y]); }
  v += `<path d="M${pts.map(p => p.map(n => n.toFixed(1)).join(" ")).join("L")}" fill="none" stroke="#3b5f48" stroke-width="2"/>`;
  pts.forEach(([x, y], i) => { if (i % 1 === 0 && i > 0) v += leaf(x, y, (i % 2 ? 20 : 160) + i * 4, .9 - i * .015, i % 3 ? "#4f7d61" : "#2f5640"); });
  const p2 = []; for (let t = 0; t <= 1.0001; t += .06) p2.push([240 * (1 - t) + 110 * t + Math.sin(t * 5) * 14, 160 * t * t]);
  v += `<path d="M0 6C80 20 160 4 300 2" fill="none" stroke="#3b5f48" stroke-width="2.4"/>`;
  for (let x = 10; x < 300; x += 18) v += leaf(x, 8 + Math.sin(x / 30) * 5, x % 36 ? 60 : 120, .8, x % 54 ? "#4f7d61" : "#2f5640");
  [[pts[6], .9], [pts[14], .75], [pts[22], .6]].forEach(([p, s]) => v += rose(p[0].toFixed(1), p[1].toFixed(1), s));
  [[180, 12], [96, 26], [pts[10][0] + 8, pts[10][1]], [pts[18][0] - 6, pts[18][1]]].forEach(([x, y]) => v += bloom(x.toFixed ? x.toFixed(1) : x, y.toFixed ? y.toFixed(1) : y, .9));
  return v; })();
document.querySelectorAll(".vine").forEach(s => { s.setAttribute("viewBox", "0 0 300 300"); s.innerHTML = `<image href="/static/img/${REG ? "reg-corner" : "rose-corner"}.png" x="0" y="0" width="300" height="300" preserveAspectRatio="xMinYMin meet"/>`; });
/* corner sprigs on the RSVP card */
const corner = (() => { let c = `<path d="M10 10C30 12 48 22 64 40M10 10C12 30 22 48 40 64" fill="none" stroke="var(--gold)" stroke-width="1"/>`;
  [[26, 12, 20], [44, 22, 32], [12, 26, 70], [22, 44, 58]].forEach(([x, y, r], i) => c += leaf(x, y, r + (i % 2 ? 0 : 180), .7, i % 2 ? "var(--leaf)" : "var(--leaf2)"));
  return c + rose(14, 14, .9) + bloom(30, 30, .6); })();
document.querySelectorAll(".corner").forEach(s => s.innerHTML = corner);
/* fireflies */
document.querySelectorAll(".ffz").forEach(sec => {
  const n = sec.id === "top" ? 26 : 14;
  for (let i = 0; i < n; i++) {
    const f = document.createElement("i"); f.className = "ff";
    f.style.cssText = `left:${(Math.random() * 100).toFixed(1)}%;top:${(Math.random() * 100).toFixed(1)}%;--d:${(6 + Math.random() * 8).toFixed(1)}s;--w:${(-Math.random() * 10).toFixed(1)}s;--x:${(Math.random() * 80 - 40).toFixed(0)}px;--y:${(Math.random() * 60 - 40).toFixed(0)}px;transform:scale(${(.5 + Math.random() * .8).toFixed(2)})`;
    sec.prepend(f);
  }
});
/* countdown: <div class="count" data-date="2027-06-11T17:30:00"> */
document.querySelectorAll(".count[data-date]").forEach(el => {
  const target = new Date(el.dataset.date).getTime();
  const tick = () => {
    const d = target - Date.now();
    if (!(d > 0)) { el.innerHTML = isNaN(target) ? "" : "<div><b>Just married</b></div>"; return; }
    let r = d;
    el.innerHTML = [["days", 864e5], ["hours", 36e5], ["minutes", 6e4]].map(([n, ms]) => { const v = Math.floor(r / ms); r -= v * ms; return `<div><b>${v}</b><span>${n}</span></div>`; }).join("");
  };
  tick(); setInterval(tick, 30000);
});
}

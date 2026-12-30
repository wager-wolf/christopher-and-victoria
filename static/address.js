/* Address search: as someone types a street address, real matching addresses (U.S. Census Bureau
   lookup, the same one Roof Report Buddy uses) drop down below the field. Picking one fills the
   street, city, state and ZIP and marks the address as verified. Typing over it again clears the mark.
   Markup: <input data-addr data-city="#city" data-state="#state" data-zip="#zip" data-verified="#addrVerified"> */
(function () {
  var css = document.createElement("style");
  css.textContent =
    ".addr-wrap{position:relative}" +
    ".addr-list{position:absolute;left:0;right:0;top:calc(100% + 4px);z-index:50;margin:0;padding:6px;list-style:none;background:#fff;border:1px solid #d8ceb8;border-radius:10px;box-shadow:0 12px 28px rgba(20,30,22,.18);max-height:280px;overflow:auto}" +
    ".addr-list[hidden]{display:none}" +
    ".addr-list li{margin:0}" +
    ".addr-list button{display:block;width:100%;text-align:left;background:none;border:0;border-radius:7px;padding:9px 12px;cursor:pointer;font:15px/1.3 system-ui,-apple-system,'Segoe UI',sans-serif;color:#1f2b22}" +
    ".addr-list button small{display:block;font-size:13px;color:#6c6a5a;margin-top:1px}" +
    ".addr-list button:hover,.addr-list button.on{background:#eef4ec}" +
    ".addr-list .addr-none{padding:9px 12px;font:14px system-ui,-apple-system,sans-serif;color:#6c6a5a}" +
    ".addr-ok{display:inline-flex;align-items:center;gap:5px;margin:6px 0 0;font:600 13px system-ui,-apple-system,sans-serif;color:#2f6b45}" +
    ".addr-ok[hidden]{display:none}";
  document.head.appendChild(css);

  function wire(el) {
    if (el.dataset.addrWired) return; el.dataset.addrWired = "1";
    var pick = function (sel) { return sel ? document.querySelector(sel) : null; };
    var city = pick(el.dataset.city), state = pick(el.dataset.state), zip = pick(el.dataset.zip), ver = pick(el.dataset.verified);
    var streetF = pick(el.dataset.street);   // one-line mode: the street part is kept here, the box shows the whole address
    var oneLine = function () { return !!streetF && el.dataset.manual !== "1"; };
    var session = "";
    var newSession = function () { session = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2)); };
    var target = pick(el.dataset.fill);   // optional single field (textarea) to receive the whole address
    el.setAttribute("autocomplete", "off");
    el.setAttribute("role", "combobox"); el.setAttribute("aria-autocomplete", "list"); el.setAttribute("aria-expanded", "false");
    var wrap = document.createElement("div"); wrap.className = "addr-wrap";
    el.parentNode.insertBefore(wrap, el); wrap.appendChild(el);
    var list = document.createElement("ul"); list.className = "addr-list"; list.hidden = true; list.setAttribute("role", "listbox");
    list.id = (el.id || "addr") + "-list"; el.setAttribute("aria-controls", list.id);
    wrap.appendChild(list);
    var ok = document.createElement("p"); ok.className = "addr-ok"; ok.hidden = true;
    ok.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12l5 5L20 7"/></svg>Verified address';
    (target || zip || el).closest("div, label").insertAdjacentElement("afterend", ok);

    var timer, items = [], on = -1, last = "", picked = "";
    var setVerified = function (yes) { if (ver) ver.value = yes ? "1" : ""; ok.hidden = !yes; };
    var close = function () { list.hidden = true; el.setAttribute("aria-expanded", "false"); on = -1; };
    var show = function () {
      list.innerHTML = "";
      if (!items.length) { close(); return; }
      items.forEach(function (a, i) {
        var li = document.createElement("li"), b = document.createElement("button");
        b.type = "button"; b.setAttribute("role", "option"); b.id = list.id + "-" + i;
        b.textContent = a.l1; var sm = document.createElement("small"); sm.textContent = a.l2; b.appendChild(sm);
        b.addEventListener("mousedown", function (e) { e.preventDefault(); });
        b.addEventListener("click", function () { choose(a); });
        li.appendChild(b); list.appendChild(li);
      });
      list.hidden = false; el.setAttribute("aria-expanded", "true");
    };
    var apply = function (m, verified) {
      if (oneLine()) { el.value = m.street + (m.l2 ? ", " + m.l2 : ""); streetF.value = m.street; }
      else { el.value = m.street; if (streetF) streetF.value = m.street; }
      if (city) city.value = m.city || "";
      if (state) state.value = m.state || "";
      if (zip) zip.value = m.zip || "";
      if (target) target.value = m.street + "\n" + (m.l2 || "");
      picked = el.value; setVerified(!!verified);
      [el, city, state, zip, target].forEach(function (x) { if (x) x.dispatchEvent(new Event("change", { bubbles: true })); });
    };
    var choose = function (a) {
      close();
      if (a.google) {
        // Google: fetch the full verified address for this suggestion
        el.value = a.l1 + (a.l2 ? ", " + a.l2 : ""); picked = el.value;
        fetch("/api/address/place?id=" + encodeURIComponent(a.id) + "&session=" + encodeURIComponent(session))
          .then(function (r) { return r.json(); })
          .then(function (d) { if (d && d.ok) apply(d.match, true); })
          .catch(function () {});
        newSession();
        return;
      }
      apply(a, a.verified);
      if (!a.verified) {
        // a suggestion from partial typing: confirm it with the Census before calling it verified
        fetch("/api/address/verify?q=" + encodeURIComponent([a.street, a.city, a.state, a.zip].filter(Boolean).join(", ")))
          .then(function (r) { return r.json(); }).then(function (d) {
            if (d && d.ok && picked === el.value) apply(d.match, true);
          }).catch(function () {});
      }
    };
    var look = function () {
      var q = el.value.trim();
      if (!oneLine() && city && city.value && !picked) q += " " + city.value;
      if (q.length < 5 || !/\d/.test(q) || q === last) return;
      last = q;
      if (!session) newSession();
      fetch("/api/address?q=" + encodeURIComponent(q) + "&session=" + encodeURIComponent(session)).then(function (r) { return r.json(); }).then(function (d) {
        if (el.value.trim() === "" ) return;
        items = Array.isArray(d) ? d : []; on = -1; show();
      }).catch(function () {});
    };
    el.addEventListener("input", function () {
      if (picked && el.value !== picked) { picked = ""; setVerified(false); if (oneLine()) { streetF.value = ""; [city, state, zip].forEach(function (x) { if (x) x.value = ""; }); } }
      clearTimeout(timer); timer = setTimeout(look, 280);
    });
    [city, state, zip].forEach(function (x) { if (x) x.addEventListener("input", function () { if (picked) { picked = ""; setVerified(false); } }); });
    el.addEventListener("keydown", function (e) {
      if (list.hidden) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        on = (on + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        [].forEach.call(list.querySelectorAll("button"), function (b, i) { b.classList.toggle("on", i === on); });
        el.setAttribute("aria-activedescendant", list.id + "-" + on);
      } else if (e.key === "Enter" && on >= 0) { e.preventDefault(); choose(items[on]); }
      else if (e.key === "Escape") close();
    });
    el.addEventListener("blur", function () { setTimeout(close, 150); });
    el.addEventListener("focus", function () { if (!session) newSession(); if (items.length && !picked) show(); });
  }
  function scan() { document.querySelectorAll("input[data-addr]").forEach(wire); }
  window.addrScan = scan;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", scan); else scan();
})();

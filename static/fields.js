/* Mobile and email fields on the guest pages.
   Mobile: digits only, shown as (610) 555-0123 while typing. A number that starts with + or 00
   is treated as international and kept as + and digits.
   Email: no spaces, lower case. */
(function () {
  function fmtPhone(v) {
    v = String(v || "");
    var d = v.replace(/\D/g, "");
    // international: typed with + or 00 (US area codes never start with 0)
    if (/^\s*\+/.test(v) || d.slice(0, 2) === "00") {
      if (d.slice(0, 2) === "00" && !/^\s*\+/.test(v)) d = d.slice(2);
      return "+" + d.slice(0, 15);
    }
    if (d === "0") return "0";               // could be the start of 00
    if (d[0] === "1") d = d.slice(1);        // a US number typed with its leading 1
    d = d.slice(0, 10);
    if (d.length === 0) return "";
    if (d.length < 4) return "(" + d;
    if (d.length < 7) return "(" + d.slice(0, 3) + ") " + d.slice(3);
    return "(" + d.slice(0, 3) + ") " + d.slice(3, 6) + "-" + d.slice(6);
  }
  function phoneOk(v) {
    v = String(v || "");
    var d = v.replace(/\D/g, "");
    if (/^\s*\+/.test(v)) return d.length >= 8 && d.length <= 15;
    if (d.slice(0, 2) === "00") return d.length - 2 >= 8;
    if (d[0] === "1") d = d.slice(1);
    return d.length === 10;
  }
  window.fmtPhone = fmtPhone;
  window.phoneOk = phoneOk;

  function wire(el) {
    if (el.dataset.fmt) return; el.dataset.fmt = "1";
    if (el.type === "tel") {
      el.setAttribute("inputmode", "tel");
      el.setAttribute("maxlength", "22");
      var apply = function () {
        var before = el.value, atEnd = el.selectionStart === before.length;
        var after = fmtPhone(before);
        if (after !== before) {
          // keep the cursor after the same number of digits
          var digitsLeft = before.slice(0, el.selectionStart || 0).replace(/\D/g, "").length;
          el.value = after;
          if (!atEnd && document.activeElement === el) {
            var i = 0, seen = 0;
            while (i < after.length && seen < digitsLeft) { if (/\d/.test(after[i])) seen++; i++; }
            try { el.setSelectionRange(i, i); } catch (e) {}
          }
        }
      };
      el.addEventListener("input", apply);
      el.addEventListener("blur", function () { if (el.value === "+" || el.value === "(") el.value = ""; });
      if (el.value) el.value = fmtPhone(el.value);
    } else if (el.type === "email") {
      el.setAttribute("autocapitalize", "off");
      el.setAttribute("autocorrect", "off");
      el.setAttribute("spellcheck", "false");
      el.setAttribute("inputmode", "email");
      el.addEventListener("input", function () {
        var v = el.value.replace(/\s+/g, "");
        if (v !== el.value) el.value = v;
      });
      el.addEventListener("blur", function () { el.value = el.value.trim().toLowerCase(); });
    }
  }
  function scan() { document.querySelectorAll('input[type="tel"], input[type="email"]').forEach(wire); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", scan); else scan();
})();

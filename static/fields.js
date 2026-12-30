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
  var EMAIL = /^[A-Za-z0-9!#$%&'*+\/=?^_`{|}~-]+(\.[A-Za-z0-9!#$%&'*+\/=?^_`{|}~-]+)*@([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$/;
  function emailOk(v) { return EMAIL.test(String(v || "").trim()); }
  // common slips in the provider part -> the address they meant
  var FIX = { "gmial.com": "gmail.com", "gmai.com": "gmail.com", "gmal.com": "gmail.com", "gamil.com": "gmail.com", "gnail.com": "gmail.com",
    "gmail.co": "gmail.com", "gmail.con": "gmail.com", "gmail.cm": "gmail.com", "gmail.om": "gmail.com", "gmail.comm": "gmail.com",
    "yaho.com": "yahoo.com", "yahooo.com": "yahoo.com", "yahoo.con": "yahoo.com", "yahoo.co": "yahoo.com",
    "hotmal.com": "hotmail.com", "hotmial.com": "hotmail.com", "hotmail.con": "hotmail.com", "hotmail.co": "hotmail.com",
    "outlok.com": "outlook.com", "outlook.con": "outlook.com", "iclod.com": "icloud.com", "icloud.con": "icloud.com",
    "aol.con": "aol.com", "comcast.ner": "comcast.net", "verizon.ner": "verizon.net" };
  function emailFix(v) {
    var m = String(v || "").trim().toLowerCase().match(/^(.+)@(.+)$/);
    return m && FIX[m[2]] ? m[1] + "@" + FIX[m[2]] : "";
  }
  window.emailOk = emailOk; window.emailFix = emailFix;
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
      var hint = document.createElement("p");
      hint.className = "fhint"; hint.setAttribute("aria-live", "polite"); hint.hidden = true;
      el.insertAdjacentElement("afterend", hint);
      var check = function () {
        var v = el.value.trim();
        hint.hidden = true; hint.textContent = ""; el.removeAttribute("aria-invalid");
        if (!v) return;
        var fix = emailFix(v);
        if (fix) {
          hint.hidden = false; hint.innerHTML = 'Did you mean <button type="button" class="fhint-fix"></button>?';
          var b = hint.querySelector("button"); b.textContent = fix;
          b.addEventListener("click", function () { el.value = fix; check(); el.focus(); });
        } else if (!emailOk(v)) {
          hint.hidden = false; el.setAttribute("aria-invalid", "true");
          hint.textContent = "Please enter a valid email address, like name@gmail.com.";
        }
      };
      el.addEventListener("blur", function () { el.value = el.value.trim().toLowerCase(); check(); });
      el.addEventListener("input", function () { if (!hint.hidden && emailOk(el.value)) { hint.hidden = true; el.removeAttribute("aria-invalid"); } });
    }
  }
  function scan() { document.querySelectorAll('input[type="tel"], input[type="email"]').forEach(wire); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", scan); else scan();
})();

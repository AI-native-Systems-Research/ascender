// The case page's small helpers: filters, copy, the timeline filter, the
// "who" name kept in this browser, and the check for changes on disk.
// No outside scripts; nothing leaves this machine.
(function () {
  "use strict";
  var WHO = "ascender-ui-who";
  var EVERY = 15000;

  // Filters live in the link: a change submits the filter form.
  document.querySelectorAll(".autosubmit").forEach(function (el) {
    el.addEventListener("change", function () { el.form && el.form.submit(); });
  });

  // Copy buttons copy the <pre> beside them.
  document.querySelectorAll("button.copy").forEach(function (b) {
    b.addEventListener("click", function () {
      var pre = b.parentNode.querySelector("pre");
      if (!pre || !navigator.clipboard) { return; }
      navigator.clipboard.writeText(pre.textContent).then(function () {
        b.textContent = "Copied";
        setTimeout(function () { b.textContent = "Copy"; }, 1500);
      });
    });
  });

  // Hide the many "attached" events.
  document.querySelectorAll("input.hide-attached").forEach(function (box) {
    box.addEventListener("change", function () {
      var table = box.parentNode.parentNode.querySelector("table.timeline");
      if (!table) { return; }
      table.querySelectorAll('tr[data-kind="attached"]').forEach(function (tr) {
        tr.classList.toggle("hidden", box.checked);
      });
    });
  });

  // "Who" is filled from the last name used here, and can be changed.
  var last = "";
  try { last = localStorage.getItem(WHO) || ""; } catch (e) { last = ""; }
  document.querySelectorAll("input.who").forEach(function (i) { if (!i.value) { i.value = last; } });
  document.querySelectorAll("form").forEach(function (f) {
    f.addEventListener("submit", function () {
      var w = f.querySelector("input.who") || f.querySelector('input[name="who"]');
      if (w && w.value) { try { localStorage.setItem(WHO, w.value); } catch (e) { /* none */ } }
    });
  });

  // The hand-offs checklist and the routine approvals: say how many are
  // ticked.
  var ticks = document.querySelectorAll("input.ship-tick, input.routine-tick");
  var count = document.querySelector(".ship-bar .ticked");
  function counted() {
    var n = document.querySelectorAll("input.ship-tick:checked, input.routine-tick:checked").length;
    if (count) { count.textContent = n ? n + " ticked" : ""; }
  }
  ticks.forEach(function (t) { t.addEventListener("change", counted); });
  counted();

  // Has anything changed on disk? Reload, unless a form is open or being
  // confirmed, a hand-off is ticked or a routine item unticked: then show
  // the bar instead, so nothing typed or ticked is lost.
  var fp = document.body.getAttribute("data-fp");
  var bar = document.getElementById("changed-bar");
  // Typing in any form counts too (a go's "who" field sits in no fold).
  // So does a fold you opened or closed yourself (the Findings page's, or a
  // finding page's): a
  // reload would draw it as the link says, and lose your place.
  var folds = document.querySelectorAll("details.all-fold, details.more, details.fold");
  var drawn = [];
  folds.forEach(function (d) { drawn.push(d.open); });
  function moved() {
    for (var i = 0; i < folds.length; i++) { if (folds[i].open !== drawn[i]) { return true; } }
    return false;
  }
  function busy() {
    var a = document.activeElement;
    return document.querySelector("details.action[open]") ||
      document.querySelector(".confirm") || (a && a.form) || moved() ||
      document.querySelector("input.ship-tick:checked") ||
      document.querySelector("input.routine-tick:not(:checked)");
  }
  function check() {
    fetch("/_changed", { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (!j || !fp || j.fingerprint === fp) { return; }
        if (busy()) { if (bar) { bar.hidden = false; } } else { location.reload(); }
      })
      .catch(function () { /* the server stopped: leave the page as it is */ });
  }
  if (fp) { setInterval(check, EVERY); }
  if (bar) {
    bar.querySelector("a.reload").addEventListener("click", function (ev) {
      ev.preventDefault(); location.reload();
    });
  }
})();

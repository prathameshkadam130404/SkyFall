// Reports what this test page holds to the local eval server: every field's value, plus any
// extra facts the page sets in window.__extra (clicked, submitted, player time...).
(function () {
  const page = document.body.dataset.page;
  window.__extra = window.__extra || {};
  let last = "";

  function snapshot() {
    const state = {};
    document.querySelectorAll("input, select, textarea").forEach(function (el) {
      const key = el.name || el.id;
      if (!key) return;
      if (el.type === "checkbox") state[key] = el.checked;
      else if (el.type === "radio") {
        if (el.checked) state[key] = el.value;
        else if (!(key in state)) state[key] = null;
      } else state[key] = el.value;
    });
    return Object.assign(state, window.__extra);
  }

  window.report = function (extra) {
    Object.assign(window.__extra, extra || {});
    const body = JSON.stringify(snapshot());
    if (body === last) return;
    last = body;
    fetch("/state/" + page, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body,
    }).catch(function () {});
  };

  // Prefill from the address: ?first_name=Adda&city=Pune
  new URLSearchParams(location.search).forEach(function (value, key) {
    const el = document.querySelector('[name="' + key + '"]');
    if (!el) return;
    if (el.type === "checkbox") el.checked = value === "1" || value === "true";
    else el.value = value;
  });

  document.addEventListener("input", function () { window.report(); });
  document.addEventListener("change", function () { window.report(); });
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!form.checkValidity()) {
        form.reportValidity();
        window.report({ submit_blocked: true });
        return;
      }
      window.report({ submitted: true });
      const done = document.getElementById("done");
      if (done) done.hidden = false;
    });
  });
  // Values set by accessibility APIs do not always raise input events: poll as well.
  setInterval(function () { window.report(); }, 400);
  window.report();
})();

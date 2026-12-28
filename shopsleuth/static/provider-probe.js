(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const quota = new Set(["brave", "web_risk", "urlscan", "phishtank", "urlhaus", "checkphish", "urlscan_private", "nzbn", "gleif", "companies_house", "abn", "siren", "us_ny", "us_co","us_tx"]);
  for (const button of document.querySelectorAll("[data-provider-probe]")) {
    button.addEventListener("click", async () => {
      if (button.disabled) return;
      const card = button.closest("details");
      const form = card.querySelector("form[data-provider]");
      const status = card.querySelector("[data-provider-probe-status]");
      const name = button.dataset.providerProbe;
      const fields = form.elements;
      if (fields.secret?.value || ["enabled","scan_enabled"].some(field => fields[field] && !fields[field].disabled && String(fields[field].checked) !== fields[field].dataset.initial) || ["endpoint", "model", "daily_limit", "request_limit", "scan_monthly_limit"].some(field =>
          fields[field] && !fields[field].disabled && fields[field].value !== fields[field].dataset.initial)) {
        status.textContent = "Save your changed settings before testing.";
        return;
      }
      button.disabled = true;
      try {
        if (quota.has(name) && !await window.confirmAction("Test this connection?",
            name === "checkphish" ? "This submits example.com to CheckPhish using the saved key. It uses one scan from your quota and may incur a charge." : ["nzbn","gleif","companies_house","abn","siren","us_ny","us_co","us_tx"].includes(name) ? "This uses a fixed public register example and counts toward your daily quota. No shopper data is sent." : "This sends a test request using the saved shared key. It may count toward your quota or incur a charge.", "Run test")) return;
        status.textContent = "Checking connection...";
        const response = await fetch("/api/admin/provider-test", {method: "POST",
          headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
          body: JSON.stringify({provider: name, ...(quota.has(name) ? {confirmed: true} : {})})});
        const data = await response.json();
        status.textContent = response.ok ? data.message : data.error || "Connection test failed.";
        let time = card.querySelector("[data-test-time]");
        if (!time) {
          time = document.createElement("small");
          time.setAttribute("data-test-time", "");
          status.after(time);
        }
        time.textContent = "Tested at " + new Date().toLocaleTimeString("en-NZ") + " (this page).";
      } catch (_) {
        status.textContent = "Could not run the test. Check your connection and try again.";
      } finally {
        button.disabled = button.dataset.locked === "1";
        document.dispatchEvent(new Event("security-usage-refresh"));
      }
    });
  }
})();

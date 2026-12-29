const statusText = document.querySelector("#settings-status");
const forms = Array.from(document.querySelectorAll(".integration-settings[data-provider]"));
const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
const editableFields = ["model", "input_usd_per_million", "output_usd_per_million",
  "max_estimated_usd", "endpoint", "priority", "monthly_limit", "daily_limit", "request_limit", "scan_monthly_limit", "api_version"];
const numberFields = new Set(["priority", "monthly_limit", "daily_limit", "request_limit", "scan_monthly_limit"]);
const sourceLabels = {env: "deployment environment (.env / Compose)", admin: "admin panel",
  default: "built-in default", unset: "not set"};
const fieldLabels = {model: "Model", input_usd_per_million: "Input price", output_usd_per_million: "Output price",
  max_estimated_usd: "Cost cap", endpoint: "Endpoint", priority: "Priority", monthly_limit: "Monthly cap", daily_limit: "Daily scan cap", request_limit: "Request cap", scan_monthly_limit: "Monthly scan cap", api_version: "API version"};
let revision = null;
const appearance = document.querySelector("#appearance-form");
const appearanceStatus = document.querySelector("#appearance-status");
const appForm = document.querySelector("#app-settings");
const appStatus = document.querySelector("#app-settings-status");
const resetAppLimits = document.querySelector("#reset-app-limits");
const appFields = ["max_active_jobs", "jobs_per_hour", "retailer_read_seconds"];
const healthDetails = document.querySelector("#health-details");
const healthStatus = document.querySelector("#health-status");
const refreshHealth = document.querySelector("#refresh-health");

const localProviders = new Set(["searxng", "ollama", "firecrawl", "browserless"]);
const securityProviders = new Set(["web_risk", "urlscan", "urlscan_private", "checkphish", "phishtank", "urlhaus", "dns_context", "rdap_context", "archive_context", "nzbn", "gleif", "companies_house", "abn", "siren", "us_ny", "us_co","us_tx"]);

function lockField(control, variable, editable, hint = null, detail = "", source = "unset", credential = null) {
  if (!control) return;
  const locked = Boolean(variable || detail);
  control.dataset.locked = locked || !editable ? "1" : "0";
  control.disabled = locked || !editable;
  showFieldSource(control, {source, variable, detail, hint, credential, unavailable: !editable});
}

function updateEndpoint(form, provider) {
  if (!localProviders.has(form.dataset.provider)) return;
  let input = form.elements.endpoint;
  if (!input) {
    const label = document.createElement("label");
    label.textContent = "Approved endpoint";
    input = document.createElement("select");
    input.name = "endpoint";
    label.append(input);
    form.elements.enabled.closest("label").after(label);
  }
  const renderer = ["firecrawl", "browserless"].includes(form.dataset.provider);
  const approved = provider.endpoint_choices || [];
  if (renderer) {
    const help = form.querySelector("[data-renderer-url-help]");
    const pinned = Boolean(provider.locked.endpoint);
    help.textContent = pinned
      ? ""
      : approved.length
        ? "Choose a deployment-approved, network-isolated URL."
        : "Leave the provider off to save a private URL as a draft. Rendering requires deployment-approved isolation; test access is separate.";
    const select = !pinned && approved.length > 0;
    if (select && input.tagName !== "SELECT") {
      fieldFeedback.clear(input);
      const replacement = document.createElement("select");
      replacement.name = "endpoint";
      input.replaceWith(replacement);
      input = replacement;
    } else if (!select && input.tagName === "SELECT") {
      fieldFeedback.clear(input);
      const replacement = document.createElement("input");
      replacement.type = "url";
      replacement.maxLength = 150;
      replacement.name = "endpoint";
      replacement.setAttribute("list", form.dataset.provider + "-approved");
      input.replaceWith(replacement);
      input = replacement;
    }
    if (select) {
      const draft = provider.endpoint_draft;
      input.replaceChildren(new Option("Choose an approved service URL", ""), ...approved.map(value => new Option('Isolated service · ' + value, value)));
      if (draft && !approved.includes(draft)) {
        const option = new Option(draft + " (saved draft — not approved)", draft);
        option.disabled = true;
        input.add(option);
      }
      return;
    }
  }
  const options = new Set(["", ...approved]);
  if (provider.endpoint) options.add(provider.endpoint);
  if (input.tagName === "INPUT") {
    const list = document.getElementById(input.getAttribute("list"));
    list.replaceChildren(...Array.from(options).filter(Boolean).map(value => new Option(value, value)));
  } else {
    input.replaceChildren(...Array.from(options, value => new Option(value || "Not configured", value)));
  }
}

function restoreForm(form) {
  for (const control of form.elements) control.disabled = control.dataset.locked === "1";
}

function lockAppButtons(form, enabled) {
  for (const control of form.querySelectorAll("button")) {
    control.dataset.locked = enabled ? "0" : "1";
    control.disabled = !enabled;
  }
}

function renderSecurityUsage(form, provider, selector = "[data-security-usage]") {
  const element = form.querySelector(selector);
  if (!element) return;
  const usage = provider.usage;
  if (!usage) { element.textContent = "Usage unavailable."; return; }
  const daily = usage.period.length === 10;
  if (usage.month !== undefined) {
    element.textContent = usage.count + " / " + provider.daily_limit + " today · " +
      usage.monthly_count + " / " + provider.scan_monthly_limit + " this month. Resets at midnight / first day (UTC).";
  } else {
    element.textContent = usage.count + " / " + provider.request_limit + " used " + (daily ? "today" : "this month") +
      " · resets " + (daily ? "at midnight UTC" : "on the first day (UTC)") + ".";
  }
  if ((usage.month !== undefined && (usage.count >= provider.daily_limit || usage.monthly_count >= provider.scan_monthly_limit)) ||
      (usage.month === undefined && usage.count >= provider.request_limit)) element.textContent += " ShopSleuth allowance used; new requests of this type will not be sent.";
}
async function refreshSecurityUsage() {
  try {
    const response = await fetch("/api/admin/settings");
    if (!response.ok) return;
    const data = await response.json();
    for (const form of forms) {
      renderSecurityUsage(form,data.providers[form.dataset.provider]);
      if (form.dataset.provider === "urlscan") renderSecurityUsage(form,data.providers.urlscan_private,"[data-scan-usage]");
    }
  } catch (_) { /* Keep saved form edits and existing usage snapshot. */ }
}
document.addEventListener("security-usage-refresh",refreshSecurityUsage);
function show(settings) {
  // One save must not erase edits in a different renderer. Retain volatile
  // drafts only if the saved baseline and ownership have not changed.
  const drafts = revision === null ? [] : forms.filter(form => form.classList.contains("renderer-form"))
    .map(form => ({form, fields: Object.entries(collectProviderChanges(form)).map(([field,value]) => {
      const control = form.elements[field];
      return {field,value,baseline:field === "secret" ? control.dataset.configured : control.dataset.initial};
    })})).filter(draft => draft.fields.length);
  revision = settings.revision;
  const overview = document.querySelector("#overview-actions");
  const summary = document.querySelector("#overview-summary");
  if (overview && summary) {
    overview.replaceChildren();
    const issues = forms.map(form => [form,settings.providers[form.dataset.provider]]).filter(([form,p]) =>
      p.conflict || p.credential_conflict || (p.enabled && !p.configured) ||
      (form.dataset.provider === "urlscan" && settings.providers.urlscan_private.enabled && !settings.providers.urlscan_private.configured));
    summary.textContent = !settings.editable ? "Saved settings are unavailable. Check deployment configuration." :
      issues.length ? issues.length + (issues.length === 1 ? " provider needs configuration." : " providers need configuration.") :
      "No incomplete enabled provider settings were detected.";
    if (settings.editable) for (const [form,p] of issues) {
      const item = document.createElement("li"), link = document.createElement("a");
      link.href = "#" + form.closest("[data-admin-section]").dataset.adminSection;
      link.textContent = form.closest("details").querySelector("summary > span").textContent.trim();
      link.addEventListener("click", () => { form.closest("details").open = true; });
      item.append(link, p.credential_conflict ? " - conflicting keys" : p.conflict ? " - conflicting provider selections" : " - incomplete setup");
      overview.append(item);
    }
  }
  appForm.hidden = false;
  appearance.hidden = false;
  const login = settings.app.login_button_text;
  appearance.elements.login_button_text.value = login.value;
  document.querySelector("#login-label-preview").textContent = login.value;
  const labelHint = document.querySelector("#login-label-source");
  lockField(appearance.elements.login_button_text, login.env, settings.editable, labelHint,
    login.env && login.invalid ? "The app is using a safe default because this value is invalid." : "", login.source);
  if (!login.env && settings.editable) {
    labelHint.hidden = false;
    labelHint.textContent = login.source === "admin" ? "Saved in the admin panel." : "Using the built-in default label.";
  }
  lockAppButtons(appearance, settings.editable && !login.env);
  for (const field of appFields) {
    const control = appForm.elements[field];
    const value = settings.app[field];
    control.value = value.value;
    control.dataset.initial = control.value;
    const hint = appForm.querySelector(`[data-origin="${field}"]`);
    lockField(control, value.env, settings.editable, hint,
      value.env && value.invalid ? "The app is using a safe default because this value is invalid." : "", value.source);

  }
  lockAppButtons(appForm, settings.editable && appFields.some(field => !settings.app[field].env));
  for (const form of forms) {
    const provider = settings.providers[form.dataset.provider];
    renderSecurityUsage(form,provider);
    const scanProvider = form.dataset.provider === "urlscan" ? settings.providers.urlscan_private : null;
    if (scanProvider) renderSecurityUsage(form,scanProvider,"[data-scan-usage]");

    form.hidden = false;
    const card = form.closest("details");
    card.hidden = false;
    const chip = card.querySelector(".provider-state");
    const security = securityProviders.has(form.dataset.provider);
    const braveStandby = form.dataset.provider === "brave" && provider.enabled && provider.configured && settings.providers.searxng.active;
    chip.textContent = !settings.editable ? "Unavailable" : provider.conflict ? "Conflicting env"
      : provider.active ? (security ? "On" : "Active")
      : provider.enabled ? (security ? "Needs setup" : "Not ready") : "Off";
    if (scanProvider && settings.editable) chip.textContent = provider.credential_conflict ? "Check key" : provider.active || scanProvider.active ? "On" : provider.enabled || scanProvider.enabled ? "Needs setup" : "Off";
    if (form.classList.contains("renderer-form") && settings.editable) chip.textContent = provider.active ? "Enabled" : provider.enabled ? "Needs setup" : "Off";
    if (braveStandby && settings.editable) chip.textContent = "Standby";
    chip.dataset.active = String(provider.active || Boolean(scanProvider?.active));
    chip.dataset.status = ["Active", "On", "Enabled"].includes(chip.textContent) ? "active"
      : chip.textContent === "Off" ? "off" : "warning";
    const status = form.querySelector(".provider-status");
    const details = [!settings.editable ? "Storage unavailable" : provider.active ? "Active"
      : provider.enabled ? "Enabled but not available" : "Off"];
    details.push("Switch: " + sourceLabels[provider.enabled_source]);
    if (provider.conflict) details.push("Choose only one AI provider in deployment.");
    updateEndpoint(form, provider);
    if (provider.field_sources.secret) {
      details.push("Credential: " + (provider.credential_configured ? "set" : "not set")
        + " (" + sourceLabels[provider.field_sources.secret] + ")");
    }
    if (provider.mode) details.push("Mode: " + provider.mode);
    if (provider.endpoint_draft) details.push("Saved draft: " + provider.endpoint_draft + (provider.probe_only ? " (connection test approved; rendering not approved)" : " (not approved for use)"));
    else if (provider.probe_only) details.push("Connection test approved; rendering requires network isolation.");
    else if (provider.endpoint_draft_allowed && provider.endpoint_requires_allowlist) details.push("Save a private URL as a draft. Deployment approval and isolation are required to use it.");
    for (const [name, label] of Object.entries(fieldLabels)) {
      const source = provider.field_sources[name];
      if (!source) continue;
      const value = provider[name];
      details.push(label + ": " + (value === "" ? "not set" : String(value)) + " (" + sourceLabels[source] + ")");
    }
    if (["firecrawl", "browserless"].includes(form.dataset.provider)) {
      status.textContent = !settings.editable ? "Settings unavailable." :
        provider.active ? "Enabled for checks; not a connection test." :
        provider.configured ? "Ready to enable." :
        provider.endpoint_draft ? "Saved draft: " + provider.endpoint_draft + (provider.probe_only ? " · Test approved; rendering blocked." : " · Awaiting approval.") :
        "Choose or save a service URL.";
    } else if (form.dataset.provider === "browserless_cloud") {
      status.textContent = !settings.editable ? "Settings unavailable." :
        provider.active ? "Enabled for checks; not a connection test." :
        provider.credential_configured ? "Token saved; ready to enable when configured." : "Add an account token before testing.";
    } else if (braveStandby) {
      status.textContent = "Configured but not used while local SearXNG search is active. Brave is not an automatic fallback if local search fails.";
    } else if (["openrouter", "openai", "groq"].includes(form.dataset.provider)) {
      status.textContent = (provider.active ? "Active." : "Off.") + " " +
        (provider.missing.length ? "Required before enabling: " + provider.missing.join(", ") + "." : (provider.active ? "Configuration complete. Test the connection to check the saved account." : "Configuration complete. Enable this provider to use it."));
    } else if (scanProvider) {
      status.textContent = provider.credential_conflict ? (provider.locked.secret || scanProvider.locked.secret ?
        "Two different keys are set. Remove the conflicting URLScan keys from .env / Compose, redeploy, then enter one key here for both checks." :
        "Two different keys are saved. Enter one valid API key above, choose Save changes, then Test connection. This replaces both old keys.") : "Previous scans: " + (provider.active ? "On" : provider.enabled ? "Needs setup" : "Off") + ". New scans: " + (scanProvider.active ? "On" : scanProvider.enabled ? "Needs setup" : "Off") + ".";
    } else if (security) {
      if (!settings.editable) status.textContent = "Settings are unavailable.";
      else if (provider.active) status.textContent = "On: configured for checks. Test the saved connection to verify the service is working.";
      else if (provider.enabled) status.textContent = "Needs setup: check the API key and any required limits before testing.";
      else if (provider.configured) status.textContent = "Off: ready to use when enabled.";
      else status.textContent = "Off: add an API key before enabling this provider.";
    } else status.textContent = details.join(" · ");
    form.elements.enabled.checked = provider.enabled;
    form.elements.enabled.dataset.initial = String(provider.enabled);
    if (scanProvider) {
      form.elements.scan_enabled.checked = scanProvider.enabled;
      form.elements.scan_enabled.dataset.initial = String(scanProvider.enabled);
    }
    if (form.elements.secret) {
      form.elements.secret.value = "";
      form.elements.secret.dataset.configured = String(provider.credential_saved ?? provider.credential_configured);
    }

    for (const field of editableFields) {
      const input = form.elements[field];
      if (!input) continue;
      if (field === "model" && input.matches("[data-openrouter-model-list]") && provider.model &&
          !Array.from(input.options).some(option => option.value === provider.model)) {
        input.add(new Option(provider.model + " (saved model)", provider.model));
      }
      const record = scanProvider && ["daily_limit","scan_monthly_limit"].includes(field) ? scanProvider : provider;
      input.value = field === "endpoint" && provider.endpoint_draft ? provider.endpoint_draft : record[field] ?? "";
      input.dataset.initial = input.value;
      if (field === "endpoint" && input.tagName === "SELECT" &&
          ["firecrawl", "browserless"].includes(form.dataset.provider) &&
          !provider.endpoint && !provider.endpoint_draft && provider.endpoint_choices.length === 1) {
        input.value = provider.endpoint_choices[0];
      }
    }
    for (const item of form.elements) {
      if (!item.name) continue;
      const field = item.name;
      const endpointHint = field === "endpoint" && provider.endpoint_requires_allowlist && !provider.endpoint_draft_allowed
        ? "No approved endpoint. Set SHOPSLEUTH_" + form.dataset.provider.toUpperCase() + "_ALLOWED_URLS in deployment."
        : "";
      const record = scanProvider && ["scan_enabled","daily_limit","scan_monthly_limit"].includes(field) ? scanProvider : provider;
      const ownerField = field === "scan_enabled" ? "enabled" : field;
      const source = ownerField === "enabled" ? record.enabled_source :
        field === "endpoint" && provider.endpoint_draft ? "admin" : record.field_sources[ownerField];
      lockField(item, record.locked[ownerField], settings.editable, null, endpointHint, source,
        field === "secret" ? (provider.credential_saved ?? provider.credential_configured) : null);
      if (security && !record.locked[ownerField] && settings.editable) {
        const tag = document.getElementById("ownership-" + form.dataset.provider + "-" + field);
        if (tag) tag.hidden = true;
      }
    }
    const keyHint = form.querySelector("[data-security-key-hint]");
    if (keyHint) keyHint.hidden = !settings.editable || Boolean(provider.locked.secret) || provider.credential_conflict || !(provider.credential_saved ?? provider.credential_configured);
    if (provider.credential_conflict && form.elements.secret) {
      const note = document.getElementById("ownership-" + form.dataset.provider + "-secret");
      if (note && !provider.locked.secret) note.hidden = true;
    }
    lockAppButtons(form, settings.editable && Array.from(form.elements).some(item => item.name && !item.disabled));
    const connectionTest = form.querySelector("[data-provider-probe]");
    if (connectionTest) {
      connectionTest.dataset.locked = settings.editable ? "0" : "1";
      connectionTest.disabled = !settings.editable;
    }
    const directPicker = form.querySelector("[data-direct-model-picker]");
    if (directPicker) {
      directPicker.disabled = form.elements.model.disabled || directPicker.options.length < 2;
      directPicker.dataset.locked = directPicker.disabled ? "1" : "0";
      form.dataset.catalogConfigured = (form.dataset.provider === "ollama" ? Boolean(provider.endpoint) : provider.credential_configured) ? "1" : "0";
      directPicker.dispatchEvent(new Event("direct-sync"));
    }
    const probe = form.querySelector("[data-probe]");
    if (probe) {
      probe.dataset.locked = settings.editable ? "0" : "1";
      probe.disabled = !settings.editable;
      if (form.classList.contains("renderer-form")) {
        probe.dataset.locked = !settings.editable || !provider.probe_endpoint ? "1" : "0";
        probe.disabled = probe.dataset.locked === "1";
      }
    }
    for (const button of form.querySelectorAll("[data-openrouter-prices], [data-save-openrouter-draft]")) {
      button.dataset.locked = settings.editable ? "0" : "1";
      button.disabled = !settings.editable;
    }
    const modelList = form.querySelector("[data-openrouter-model-list]");
    if (modelList) {
      modelList.dataset.locked = !settings.editable || Boolean(provider.locked.model) ? "1" : "0";
      modelList.disabled = modelList.dataset.locked === "1";
      for (const control of form.querySelectorAll("[data-openrouter-filter], [data-openrouter-refresh]")) {
        control.dataset.locked = modelList.dataset.locked;
        control.disabled = modelList.disabled;
      }
      modelList.dispatchEvent(new Event("catalog-sync"));
    }
    const cloudTest = form.querySelector("[data-cloud-test]");
    if (cloudTest) {
      cloudTest.dataset.locked = !settings.editable || !provider.credential_configured || !provider.endpoint ? "1" : "0";
      cloudTest.disabled = cloudTest.dataset.locked === "1";
    }
    const disable = form.querySelector("[data-disable]");
    const remove = form.querySelector("[data-remove]");
    disable.dataset.locked = !settings.editable || !(provider.enabled || scanProvider?.enabled) || Boolean(scanProvider ? provider.locked.enabled && provider.enabled || scanProvider.locked.enabled && scanProvider.enabled : provider.locked.enabled) ? "1" : "0";
    disable.disabled = disable.dataset.locked === "1";
    if (remove) {
      remove.dataset.locked = !settings.editable || !(provider.credential_saved ?? provider.credential_configured) || Boolean(provider.locked.secret || (provider.locked.enabled && provider.enabled) || (scanProvider?.locked.enabled && scanProvider.enabled)) ? "1" : "0";
      remove.disabled = remove.dataset.locked === "1";
    }
  }
  for (const form of forms.filter(item => item.classList.contains("renderer-form"))) {
    const provider = settings.providers[form.dataset.provider];
    const enable = form.querySelector(".renderer-enable");
    enable.hidden = provider.enabled;
    const lock = form.querySelector("[data-enabled-lock]");
    lock.hidden = !(provider.enabled && provider.locked.enabled);
    lock.textContent = lock.hidden ? "" : "Enabled by " + provider.locked.enabled + " in .env / Compose. Remove it and redeploy to change.";
    const danger = form.querySelector(".renderer-danger");
    danger.hidden = [...danger.querySelectorAll("button")].every(button => button.disabled);
    for (const button of danger.querySelectorAll("button")) button.hidden = button.disabled;
    const test = form.querySelector("[data-probe], [data-cloud-test]");
    const message = form.querySelector(".renderer-test-result");
    if (test.disabled) message.textContent = form.dataset.provider === "browserless_cloud" ? "Save a region and token before testing." : "Save a URL approved for testing first.";
    else if (message.textContent.startsWith("Save ")) message.textContent = "";
  }
  for (const draft of drafts) {
    let conflict = false, retained = false;
    for (const {field,value,baseline} of draft.fields) {
      const control = draft.form.elements[field];
      if (!control || control.disabled || baseline !== (field === "secret" ? control.dataset.configured : control.dataset.initial)) {
        conflict = true;
        continue;
      }
      if (field === "enabled") control.checked = value;
      else control.value = String(value);
      retained = true;
    }
    if (conflict || retained) draft.form.querySelector(".provider-save-status").textContent = conflict ?
      "Some settings changed while editing. Review the latest values before saving." :
      "Unsaved changes retained. Save changes to apply them.";
  }
  showTiers(settings);
  if (!settings.editable) {
    statusText.textContent = "Encrypted settings are unavailable. Check the deployment key; no provider is active.";
  }
}

async function settingsRequest(options) {
  const response = await fetch("/api/admin/settings", options);
  if (response.status === 401 || response.status === 403) {
    throw new Error("Administrator permission is required. If your provider group has changed, use Sync account in Users and sign-in; if signed out, sign in again.");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(body.error || "The settings request failed.");
    error.fields = body.fields || {};
    error.provider = body.provider;
    error.status = response.status;
    throw error;
  }
  return body;
}

settingsRequest().then(settings => {
  statusText.textContent = "";
  show(settings);
}).catch(error => { statusText.textContent = error.message; });

function collectProviderChanges(form) {
  const changes = {};
  const enabled = form.elements.enabled;
  if (!enabled.disabled && String(enabled.checked) !== enabled.dataset.initial) changes.enabled = enabled.checked;
  const scan = form.elements.scan_enabled;
  if (scan && !scan.disabled && String(scan.checked) !== scan.dataset.initial) changes.scan_enabled = scan.checked;
  if (form.elements.secret?.value && !form.elements.secret.disabled) changes.secret = form.elements.secret.value;
  for (const field of editableFields) {
    const input = form.elements[field];
    if (!input || input.disabled || input.value === input.dataset.initial) continue;
    changes[field] = numberFields.has(field) ? Number(input.value) : input.value.trim();
  }
  return changes;
}
for (const form of forms) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    fieldFeedback.clearForm(form);
    const enabled = form.elements.enabled;
    const changes = collectProviderChanges(form);
    if (!Object.keys(changes).length) {
      statusText.textContent = "No settings changed.";
      form.querySelector(".provider-save-status").textContent = "No settings changed.";
      return;
    }
    if (["openrouter", "openai", "groq"].includes(form.dataset.provider) && changes.enabled === true) {
      const f = form.elements;
      const missing = [], invalid = {};
      if (!f.secret.value && f.secret.dataset.configured !== "true") {missing.push("API credential"); invalid.secret = "Save a valid API credential before enabling.";}
      for (const [field, label] of [["model", "model identifier"], ["input_usd_per_million", "input price"], ["output_usd_per_million", "output price"], ["max_estimated_usd", "positive cost cap"]]) {
        if (!f[field].value.trim() || (field === "max_estimated_usd" && !(Number(f[field].value) > 0 && Number(f[field].value) <= .02))) {
          missing.push(label);
          invalid[field] = field === "max_estimated_usd" ? "Enter a positive cap of at most $0.02." : "Enter the required " + label + ".";
        }
      }
      if (missing.length) {
        form.querySelector(".provider-save-status").textContent = "Required before enabling: " + missing.join(", ") + ". Use Save configuration only to keep your draft.";
        fieldFeedback.show(form, invalid);
        return;
      }
    }
    const disabling = changes.enabled === false || changes.scan_enabled === false;
    const switchesAI = changes.enabled === true && ["ollama", "openrouter", "openai", "groq"].includes(form.dataset.provider);
    const replacesCredential = Boolean(changes.secret && form.elements.secret?.dataset.configured === "true");
    const clearsEndpoint = changes.endpoint === "";
    if ((replacesCredential || clearsEndpoint) && !await confirmAction(replacesCredential ? "Replace credential?" : "Remove saved endpoint?",
      "The saved configuration will be overwritten.", "Confirm change")) return;
    if ((disabling || switchesAI) && !await confirmAction(disabling ? "Disable provider?" : "Switch AI provider?",
      disabling ? "New investigations will no longer use this provider." : "Enabling this provider switches off the other AI providers.",
      disabling ? "Disable provider" : "Switch provider")) {
      enabled.checked = enabled.dataset.initial === "true";
      if (form.elements.scan_enabled) form.elements.scan_enabled.checked = form.elements.scan_enabled.dataset.initial === "true";
      return;
    }
    await saveProvider(form, changes, disabling || switchesAI || replacesCredential || clearsEndpoint);
  });
  form.querySelector("[data-save-openrouter-draft]")?.addEventListener("click", async () => {
    fieldFeedback.clearForm(form);
    const changes = collectProviderChanges(form);
    delete changes.enabled;
    const localStatus = form.querySelector(".provider-save-status");
    if (!form.reportValidity()) { localStatus.textContent = "Correct the highlighted settings, then save again."; return; }
    if (!Object.keys(changes).length) { localStatus.textContent = "No configuration changes to save."; return; }
    const replacing = Boolean(changes.secret && form.elements.secret.dataset.configured === "true");
    if (replacing && !await confirmAction("Replace credential?", "The saved configuration will be overwritten.", "Confirm change")) return;
    await saveProvider(form, changes, replacing);
  });
  const lookupButton = form.querySelector("[data-openrouter-prices]");
  if (lookupButton) {
    const fields = form.elements, status = form.querySelector("[data-openrouter-prices-status]");
    const prices = ["input_usd_per_million", "output_usd_per_million"];
    let lookupSequence = 0, lastAutoModel = null;
    async function lookupPrices(automatic = false) {
      const model = fields.model.value.trim();
      if (automatic && lastAutoModel === model) return;
      lastAutoModel = model;
      const sequence = ++lookupSequence;
      if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*\/[A-Za-z0-9][A-Za-z0-9_.:-]*$/.test(model)) {
        status.textContent = "Choose a model from the catalog.";
        return;
      }
      // Never silently carry an old model's editable prices over to a new model.
      if (automatic) for (const field of prices) if (!fields[field].disabled) fields[field].value = "";
      const initial = Object.fromEntries(prices.map(field => [field, fields[field].value]));
      lookupButton.disabled = true;
      status.textContent = "Looking up public model pricing.";
      try {
        const response = await fetch("/api/admin/openrouter-pricing", {
          method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrfToken},
          body: JSON.stringify({model})
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Price lookup failed.");
        if (sequence !== lookupSequence || fields.model.value.trim() !== model) return;
        for (const field of prices) {
          if (!fields[field].disabled && fields[field].value === initial[field]) fields[field].value = result[field];
        }
        if (!fields.max_estimated_usd.disabled && !fields.max_estimated_usd.value) fields.max_estimated_usd.value = "0.02";
        status.textContent = "Published token prices loaded. Review and save; environment-managed fields were not changed.";
      } catch (error) {
        if (sequence === lookupSequence) status.textContent = error.message;
      } finally { if (sequence === lookupSequence) lookupButton.disabled = lookupButton.dataset.locked === "1"; }
    }
    lookupButton.addEventListener("click", () => lookupPrices());
    fields.model.addEventListener("change", () => {
      if (fields.model.value.trim() !== fields.model.dataset.initial || lastAutoModel !== null) lookupPrices(true);
    });
    const list = form.querySelector("[data-openrouter-model-list]");
    const filter = form.querySelector("[data-openrouter-filter]");
    const refresh = form.querySelector("[data-openrouter-refresh]");
    const modelListStatus = document.querySelector("#openrouter-model-list-status");
    let catalog = null, loading = false, failed = false;
    function renderCatalog() {
      if (!catalog) return;
      const selected = list.value;
      const query = filter.value.trim().toLowerCase();
      const matches = catalog.filter(id => id.toLowerCase().includes(query));
      const displayed = [...matches];
      if (selected && !displayed.includes(selected)) displayed.unshift(selected);
      list.replaceChildren(new Option("Choose a model", ""), ...displayed.map(id => {
        const option = new Option(id, id);
        if (!catalog.includes(id)) {
          option.text = id + " (saved model — not in catalog)";
          option.disabled = true;
        }
        return option;
      }));
      list.value = selected;
      modelListStatus.textContent = (failed ? "Refresh unavailable. Showing last loaded catalog. " : "") +
        matches.length + " of " + catalog.length + " models shown." +
        (selected && !catalog.includes(selected) ? " Saved model is not in the current catalog; choose another to replace it." : "");
    }
    async function loadCatalog(force = false) {
      if (loading || list.dataset.locked === "1") return;
      loading = true;
      refresh.disabled = true;
      modelListStatus.textContent = "Loading public model catalog.";
      try {
        const response = await fetch("/api/admin/openrouter-models", {
          method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrfToken},
          body: JSON.stringify({refresh: force})
        });
        const result = await response.json();
        if (!response.ok) throw new Error("Model catalog unavailable.");
        catalog = result.models;
        failed = false;
        renderCatalog();
      } catch (_) {
        failed = true;
        if (catalog) renderCatalog();
        else modelListStatus.textContent = "Model catalog unavailable. Saved configuration is unchanged. Refresh to retry.";
      } finally {
        loading = false;
        refresh.disabled = refresh.dataset.locked === "1";
      }
    }
    form.closest("details").addEventListener("toggle", () => {
      if (form.closest("details").open) loadCatalog();
    });
    list.addEventListener("catalog-sync", () => {
      if (catalog) renderCatalog();
      else if (form.closest("details").open) loadCatalog();
    });
    filter.addEventListener("input", renderCatalog);
    refresh.addEventListener("click", () => loadCatalog(true));
  }
  for (const button of form.querySelectorAll("[data-disable], [data-remove]")) {
    button.addEventListener("click", async () => {
      if (button.disabled) return;
      const removing = button.hasAttribute("data-remove");
      const combined = form.dataset.provider === "urlscan";
      if (!await confirmAction(combined ? (removing ? "Remove urlscan.io key and turn off both checks?" : "Turn off both urlscan.io checks?") :
          (removing ? "Remove credential and disable provider?" : "Disable provider?"),
        combined ? (removing ? "The stored shared key will be removed and both features turned off." : "Both features will be off. Your saved key and limits will be kept.") :
          (removing ? "The saved credential will be permanently removed. New investigations will no longer use this provider." :
           "The saved configuration is retained, but new investigations will no longer use this provider."),
        removing ? "Remove and disable" : "Disable provider")) return;
      const changes = removing ? {clear_secret: true} : {enabled: false};
      if (form.dataset.provider === "urlscan") {
        if (form.elements.enabled.dataset.locked === "1") delete changes.enabled;
        if (form.elements.scan_enabled.dataset.locked !== "1") changes.scan_enabled = false;
      }
      if (removing && form.elements.enabled.dataset.locked !== "1") changes.enabled = false;
      await saveProvider(form, changes, true);
    });
  }
}
let providerSaving = false;
function providerUpdates(name, changes) {
  const main = {...changes};
  if (name !== "urlscan") return {[name]: main};
  const scan = {};
  for (const field of ["scan_enabled","daily_limit","scan_monthly_limit"]) {
    if (field in main) {
      scan[field === "scan_enabled" ? "enabled" : field] = main[field];
      delete main[field];
    }
  }
  return Object.fromEntries([["urlscan", main], ["urlscan_private", scan]].filter(([, update]) => Object.keys(update).length));
}
async function saveProvider(form, changes, confirmed = false) {
  if (providerSaving) return;
  providerSaving = true;
  const localStatus = form.querySelector(".provider-save-status");
  let validationError = null;
  fieldFeedback.clearForm(form);
  for (const control of form.elements) control.disabled = true;
  localStatus.textContent = statusText.textContent = "Saving settings.";
  try {
    const settings = await settingsRequest({
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken,
        ...(confirmed ? {"X-Confirm-Destructive": "yes"} : {}) },
      body: JSON.stringify({ revision, providers: providerUpdates(form.dataset.provider, changes) }),
    });
    show(settings);
    if (form.classList.contains("renderer-form") && Object.keys(changes).some(field => ["secret","clear_secret","endpoint","api_version","monthly_limit"].includes(field))) {
      const test = form.querySelector("[data-probe], [data-cloud-test]");
      if (!test.disabled) form.querySelector(".renderer-test-result").textContent = "Settings changed. Test the saved connection when ready.";
    }
    localStatus.textContent = statusText.textContent = "Settings saved.";
    if (form.dataset.provider === "browserless_cloud") loadFetchMetrics();
  } catch (error) {
    validationError = error.status === 400 ? error : null;
    localStatus.textContent = statusText.textContent = error.message + (validationError ? " No changes were saved." : " Your non-secret unsaved inputs remain here.");
  } finally {
    if (form.elements.secret && !validationError) form.elements.secret.value = "";
    restoreForm(form);
    if (validationError) fieldFeedback.show(form, validationError.fields);
    providerSaving = false;
  }
}

async function saveAppLimits(changes, form = appForm, status = appStatus, message = "App limits saved.", confirmed = false) {
  if (revision === null) return;
  if (!Object.keys(changes).length) {
    status.textContent = "No settings changed.";
    return;
  }
  let validationError = null;
  fieldFeedback.clearForm(form);
  for (const control of form.elements) control.disabled = true;
  status.textContent = "Saving settings.";
  try {
    const updated = await settingsRequest({
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken, ...(confirmed ? {"X-Confirm-Destructive": "yes"} : {}) },
      body: JSON.stringify({ revision, app: changes }),
    });
    show(updated);
    status.textContent = message;
  } catch (error) {
    status.textContent = error.message;
    validationError = error;
  } finally {
    if (revision !== null) restoreForm(form);
    if (validationError) fieldFeedback.show(form, validationError.fields);
  }
}

appForm.addEventListener("submit", event => {
  event.preventDefault();
  const changes = {};
  for (const field of appFields) {
    const input = appForm.elements[field];
    if (!input.disabled && input.value !== input.dataset.initial) changes[field] = Number(input.value);
  }
  saveAppLimits(changes);
});
resetAppLimits.addEventListener("click", async () => {
  if (await confirmAction("Restore deployment defaults?", "Saved app-limit overrides will be removed.", "Restore defaults")) saveAppLimits(Object.fromEntries(appFields.filter(field => !appForm.elements[field].disabled).map(field => [field, null])), appForm, appStatus, "App limits saved.", true);
});

appearance.addEventListener("submit", event => {
  event.preventDefault();
  saveAppLimits({login_button_text: appearance.elements.login_button_text.value.trim()},
    appearance, appearanceStatus, "Saved.");
});
document.querySelector("#reset-login-label").addEventListener("click", async () => {
  if (await confirmAction("Restore default label?", "The saved sign-in label will be removed.", "Restore default")) saveAppLimits({login_button_text: null}, appearance, appearanceStatus, "Default restored.", true);
});

async function iconRequest(body, confirmed = false) {
  const response = await fetch("/api/admin/login-icon", body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrfToken,
      ...(confirmed ? {"X-Confirm-Destructive": "yes"} : {})}, body: JSON.stringify(body)
  });
  const data = await response.json().catch(() => ({}));
  if ([401, 403].includes(response.status)) throw new Error("Administrator permission is required. Sync your account or sign in again.");
  if (!response.ok) throw new Error(data.error || "The icon could not be saved. Try again.");
  return data;
}

const iconForm = document.getElementById("login-icon-form");
const iconStatus = document.getElementById("login-icon-status");
let iconSettings;
function showIcon(data) {
  iconSettings = data;
  iconForm.hidden = false;
  const locked = Boolean(data.env);
  const file = document.getElementById("login-icon-file");
  const hint = document.getElementById("login-icon-source");
  lockField(file, data.env, true, hint, locked && !data.configured
    ? "The configured image is unavailable." : "", data.source === "WebUI" ? "admin" : data.source);
  if (!locked) {
    hint.hidden = false;
    hint.textContent = data.configured ? "Saved in the admin panel." : "No icon configured.";
  }
  document.getElementById("login-icon-preview").hidden = !data.configured;
  if (data.configured) document.getElementById("login-icon-preview").src = "/login-icon?v=" + Date.now();
  document.getElementById("login-icon-remove").disabled = locked || !data.configured;
  iconForm.querySelector('button[type="submit"]').disabled = locked;
}
async function setIcon(image, confirmed=false) {
  if (!iconSettings || iconSettings.env) return;
  iconStatus.textContent = "Saving icon.";
  try {
    showIcon(await iconRequest({image}, confirmed));
    document.getElementById("login-icon-file").value = "";
    iconStatus.textContent = image === null ? "Icon removed." : "Icon saved.";
  } catch (error) { iconStatus.textContent = error.message; }
}
iconForm.addEventListener("submit", async event => {
  event.preventDefault();
  const file = document.getElementById("login-icon-file").files[0];
  if (!file || file.size > 256 * 1024) {
    iconStatus.textContent = "Choose a PNG, JPEG or WebP image under 256 KB.";
    return;
  }
  const replacing = Boolean(iconSettings?.configured);
  if (replacing && !await confirmAction("Replace login icon?", "The current image will be replaced.", "Replace icon")) return;
  const reader = new FileReader();
  reader.onload = () => setIcon(String(reader.result).split(",")[1], replacing);
  reader.onerror = () => {iconStatus.textContent = "Could not read the image.";};
  reader.readAsDataURL(file);
});
document.getElementById("login-icon-remove").addEventListener("click", async () => {
  if (await confirmAction("Remove login icon?", "The saved image will be removed.", "Remove icon")) await setIcon(null, true);
});
iconRequest().then(showIcon).catch(error => {
  iconForm.hidden = false;
  iconStatus.textContent = error.message;
  for (const field of iconForm.elements) field.disabled = true;
});

const workerLabels = {
  recent: "Recently checked in",
  busy_unconfirmed: "Job marked running; check-in delayed",
  stale: "Check-in stale",
  not_seen: "No check-in recorded",
};

async function loadHealth() {
  refreshHealth.disabled = true;
  healthStatus.textContent = "Loading health.";
  try {
    const response = await fetch("/api/admin/health");
    if (response.status === 401 || response.status === 403) {
      throw new Error("Administrator permission is required. If your provider group has changed, use Sync account in Users and sign-in; if signed out, sign in again.");
    }
    if (!response.ok) throw new Error("Health is unavailable. Refresh to try again.");
    const health = await response.json();
    const values = {
      web_release: [health.version, health.web_release?.slice(0,12)].filter(Boolean).join(" · ") || "Not reported",
      worker_release: health.worker.release?.slice(0,12) || "Not reported",
      storage: health.storage === "ready" ? "Reachable" : "Unavailable",
      worker_status: (workerLabels[health.worker.status] || "Status unknown") + (health.worker.checked_at
        ? " · " + new Date(health.worker.checked_at * 1000).toLocaleString("en-NZ") : ""),
      queued: health.queue.queued,
      running: health.queue.running,
    };
    for (const [field, value] of Object.entries(values)) {
      healthDetails.querySelector(`[data-health="${field}"]`).textContent = value;
    }
    healthDetails.hidden = false;
    const workerNotes = {
      recent: "A worker recently checked in. This confirms it reached the database, not that every provider works.",
      busy_unconfirmed: "A job is marked running, but the latest worker check-in is delayed. It may be processing a slow request. Refresh before restarting anything.",
      stale: "No recent worker check-in. Searches may wait or stall. Check the worker container and its database connection.",
      not_seen: "No worker check-in has been recorded. Searches may remain queued. Check that a worker is running."
    };
    const active = health.queue.queued + health.queue.running;
    const queueNote = (health.queue.queued ? " Searches are waiting in the queue." : " No searches are currently queued.") +
      (health.queue_cap == null ? " Queue limit unknown." : active >= health.queue_cap ?
        " The queue limit has been reached; new searches may be rejected. Let queued work finish before changing limits." :
        " " + active + " of " + health.queue_cap + " active job slots in use.");
    healthStatus.textContent = (workerNotes[health.worker.status] || "Worker state is unknown.") + queueNote + " Snapshot refreshed at " + new Date().toLocaleTimeString("en-NZ") + ".";
  } catch (error) {
    healthDetails.hidden = true;
    healthStatus.textContent = error.message;
  } finally {
    refreshHealth.disabled = false;
  }
}

refreshHealth.addEventListener("click", loadHealth);
loadHealth();

const tierNames = ["firecrawl", "browserless", "browserless_cloud"];
const tierLabels = {firecrawl:"Firecrawl",browserless:"Browserless (self-hosted)",browserless_cloud:"Browserless Cloud"};
let order = [], priorities = {}, tierLocks = {}, tierSources = {};
function drawTiers() {
  const list = document.querySelector("#tier-list");
  list.replaceChildren();
  order.forEach((name, i) => {
    const li = document.createElement("li");
    const title = document.createElement("span"); title.className = "tier-name"; title.textContent = tierLabels[name]; li.append(title);
    const actions = document.createElement("span"); actions.className = "tier-actions";
    const badge = document.createElement("span");
    badge.className = "source-badge";
    badge.dataset.source = tierSources[name];
    badge.textContent = "Environment · locked";
    if (tierSources[name] === "env") {
      li.append(badge);
      const explanation = document.createElement("p");
      explanation.className = "field-help";
      explanation.textContent = "Configured by " + tierLocks[name] + " in .env / Compose. Remove it and redeploy to edit here.";
      li.append(explanation);
    }
    for (const [label, delta] of [["↑", -1], ["↓", 1]]) {
      const button = document.createElement("button");
      button.type = "button"; button.className = "secondary"; button.textContent = label;
      button.setAttribute("aria-label", "Move " + tierLabels[name] + (delta < 0 ? " up" : " down"));
      const other = order[i + delta];
      button.disabled = !other || Boolean(tierLocks[name] || tierLocks[other]);
      button.addEventListener("click", () => {
        [order[i], order[i + delta]] = [order[i + delta], order[i]];
        drawTiers();
        list.children[i + delta].querySelectorAll("button")[delta < 0 ? 0 : 1].focus();
      });
      actions.append(button);
    }
    li.append(actions);
    list.append(li);
  });
}
function showTiers(settings) {
  const form = document.querySelector("#tier-order"); form.hidden = false;
  priorities = Object.fromEntries(tierNames.map(name => [name, settings.providers[name].priority]));
  tierLocks = Object.fromEntries(tierNames.map(name => [name, settings.providers[name].locked.priority || (!settings.editable ? "Storage unavailable" : "")]));
  tierSources = Object.fromEntries(tierNames.map(name => [name, !settings.editable ? "unavailable" : settings.providers[name].field_sources.priority]));
  order = [...tierNames].sort((a,b) => priorities[a] - priorities[b]);
  drawTiers();
  form.querySelector("[type=submit]").disabled = !settings.editable || tierNames.filter(name => !tierLocks[name]).length < 2;
}
document.querySelector("#tier-order").addEventListener("submit", async event => {
  event.preventDefault();
  const message = document.querySelector("#tier-status");
  const updates = {};
  // Assign distinct ordered values around any fixed priorities. If a fixed value
  // leaves no room (e.g. 1 or 99), reject the impossible permutation.
  let next = 1;
  for (const name of order) {
    if (tierLocks[name]) {
      if (priorities[name] < next) { message.textContent = "The fixed priorities leave no room for this order."; return; }
      next = priorities[name] + 1;
    } else {
      if (next > 99) { message.textContent = "The fixed priorities leave no room for this order."; return; }
      if (priorities[name] !== next) updates[name] = {priority: next};
      next++;
    }
  }
  if (!Object.keys(updates).length) { message.textContent = "No changes to save."; return; }
  try {
    show(await settingsRequest({method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrfToken},
       body:JSON.stringify({revision,providers:updates})}));
    message.textContent = "Tier order saved.";
  } catch(error) { message.textContent = error.message; }
});
const diagnosticLabels = {
  success: ["Completed", "A product listing was found, or an AI explanation passed validation.", "This is evidence of a completed operation, not proof of a reliable shop.", "No action unless other outcomes need attention."],
  no_product: ["Page read; no product found", "The page returned but no recognizable product listing was found.", "Shop-only links and pages without structured product information can produce this result.", "Review whether product pages need an approved renderer; do not bypass a refusal."],
  refused: ["Request refused", "The retailer or renderer blocked or challenged the request.", "Some shops deliberately restrict automated reads; fewer product details may be available.", "Respect the refusal. Use independent sources; do not force another renderer."],
  rate_limit: ["Request limit reached", "The service is limiting requests (HTTP 429).", "Some details may be missing until the service allows requests again.", "Check provider usage and try later; avoid repeated tests."],
  auth: ["Access rejected", "A provider returned an authentication or access rejection.", "That source may be omitted from results.", "Check the saved credential, region and account permissions."],
  network: ["Connection unavailable", "The service could not be reached or the connection could not complete.", "Some evidence may be missing.", "Check the service address, DNS and permitted network route."],
  timeout: ["Timed out", "The request did not complete within its time limit.", "Results may rely on other evidence.", "Check service load and responsiveness. Do not repeatedly retry."],
  tls: ["Secure connection failed", "The retailer HTTPS connection could not be verified.", "The page was not read.", "Check certificate validity; do not disable certificate checks."],
  not_found: ["Page unavailable", "The requested page was not found or is no longer available.", "No product information was collected from that page.", "Check the public link is still valid."],
  unsafe: ["Blocked for safety", "The requested address did not pass safety checks.", "The page was not read.", "Use an ordinary public product or shop link. Do not relax safety checks."],
  budget: ["Configured limit reached", "The estimated AI cost or renderer allowance exceeded the configured cap.", "That operation was skipped rather than spending more.", "Review caps and saved prices or choose another approved model. No need to increase limits blindly."],
  account_limit: ["Provider account limit", "The provider reported that the account allowance is insufficient.", "That operation could not complete.", "Review account balance or plan."],
  output_limit: ["AI answer too long", "The model reached its completion-token limit before returning a complete explanation.", "The report uses verified evidence without that AI explanation.", "Review the configured model and cost estimate."],
  empty_response: ["No AI answer", "The model returned no visible explanation.", "The report uses verified evidence without that AI explanation.", "Review the configured model and test it only if necessary."],
  invalid_response: ["AI answer not usable", "The answer did not pass format or citation validation.", "An unsupported AI explanation was discarded.", "Review the selected model; try a compatible model if this happens repeatedly."],
  configuration: ["Configuration incomplete", "Required settings were missing or inconsistent.", "The operation was skipped.", "Open the provider settings and resolve missing fields."],
  routing_unavailable: ["AI route unavailable", "No route met the configured model, supported response controls or price ceiling.", "No higher-priced fallback was selected.", "Check model capability, price limits and provider availability."],
  provider_unavailable: ["AI provider unavailable", "The model request could not complete.", "The report uses verified evidence instead.", "Check the provider status and saved settings."],
  no_evidence: ["No evidence to summarize", "There was no usable evidence for the AI to explain.", "No unsupported recommendation was generated.", "Review the fetch and research sources."],
  connection_only: ["Connection test passed", "The readiness endpoint responded successfully.", "No retailer page was read or rendered by this test.", "Keep rendering disabled until network isolation is verified."],
  sample_loaded: ["Sample page loaded", "The provider successfully loaded the fixed sample page.", "A sample test does not establish that retailer pages will load.", "Review actual outcomes below."],
  unavailable: ["Unavailable", "The operation could not complete; the exact reason was not recorded.", "Other sources may still provide useful evidence.", "Review saved settings and service status."],
  failed: ["Failed", "The operation did not complete; the exact reason was not recorded.", "Some evidence may be missing.", "Review the other recorded outcomes and provider settings."]
};
function diagElement(tag, value) {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}
const diagnosticSuccess = new Set(["success", "connection_only", "sample_loaded"]);
const diagnosticNotFailure = new Set(["no_product", "no_evidence"]);
function diagnosticDetail(code, label, probe = false) {
  const detail = diagnosticLabels[code] || diagnosticLabels.unavailable;
  if (code === "success") return [detail[0], label === "AI explanations" ?
    "An AI explanation passed structure and citation validation." : "A live page returned recognizable product data.",
    "This is not proof that a retailer is reliable.", "No action unless other outcomes need attention."];
  if (!probe && label === "Direct page reads" && code === "rate_limit")
    return ["Request limit reached", "The retailer is limiting automated requests (HTTP 429).", "We may be unable to verify the original product or its price.", "Respect the limit. Use independent evidence and try later; do not force another renderer."];
  if (probe && code === "auth") return ["Access rejected", "The saved connection test was refused by the provider.", "This does not prove the credential or service is usable.", "Check the saved credential if required, and the account permissions or region."];
  if (probe && code === "network") return ["Connection test couldn't connect", "The service did not return a usable connection response. The recorded result cannot distinguish DNS, network or timeout.", "The test did not establish that the service is reachable.", "Check the configured address and allowed network route; check the service is running."];
  if (probe && code === "unavailable") return ["Connection test unsuccessful", "The service responded but did not pass its test; the exact response was not retained.", "The test did not establish that the service is ready.", "Check service health and the saved configuration before testing again."];
  return detail;
}
function diagnosticState(config, settingsAvailable) {
  if (!config) return null;
  if (!settingsAvailable) return ["Settings unavailable", "The current configuration cannot be read.", "Its current state is unknown.", "Check app health and encrypted settings storage."];
  if (config.conflict) return ["Conflicting settings", "The selections conflict.", "The provider may not be used as intended.", "Review the provider settings and resolve the conflict."];
  if (!config.enabled) return ["Off", "The provider is switched off.", "It is not selected for new work.", "No action unless you intend to use it."];
  if (config.probe_only) return ["Connection tests only", "Rendering is not approved for this service address.", "An actual page cannot be rendered, even if a connection test passes.", "Ask the deployment administrator to verify network isolation and approve rendering."];
  if (!config.configured) return ["Incomplete configuration", "Required settings are missing or invalid.", "The provider cannot run as configured.", "Review the provider settings and complete the required fields."];
  if (!config.active) return ["Not selected", "Settings exist but this provider is not selected.", "It may not be used for new work.", "No action unless you intend to use it."];
  return ["Configured to run", "The provider is selected and configured.", "Configuration does not confirm connectivity.", "Review recorded outcomes or run a test if needed."];
}
function diagnosticExplanation(detail, title, style = "neutral") {
  const entry = document.createElement("div");
  entry.className = "diagnostic-explanation";
  entry.dataset.tone = style;
  entry.append(diagElement("h5", title + ": " + detail[0]), diagElement("p", detail[1]));
  for (const [prefix, message] of [["Why it matters: ", detail[2]], ["What to do: ", detail[3]]]) {
    const line = document.createElement("p");
    line.append(diagElement("strong", prefix), document.createTextNode(message));
    entry.append(line);
  }
  return entry;
}
function diagnosticGroup(label, group, config, probe, settingsAvailable) {
  const section = document.createElement("section");
  section.className = "report diagnostic-card";
  section.append(diagElement("h4", label));
  const state = diagnosticState(config, settingsAvailable);
  if (state) {
    const requiresAction = !settingsAvailable || config.conflict || (config.enabled && !config.configured) || config.probe_only;
    if (requiresAction) section.append(diagnosticExplanation(state, "Current settings", "attention"));
    else section.append(diagElement("p", "Current settings: " + state[0] + ". " + state[2]));
    if (config.env_locked) section.append(diagElement("p", "Some settings are environment-controlled; change them in deployment configuration."));
  }
  if (probe) {
    const latest = probe.latest;
    if (latest) {
      section.append(diagnosticExplanation(diagnosticDetail(latest.outcome, label, true), "Last manual test", diagnosticSuccess.has(latest.outcome) ? "success" : "attention"));
      section.append(diagElement("small", new Date(latest.hour*1000).toLocaleString() + " (recorded hour). This test may predate current settings."));
    } else section.append(diagElement("p", "No saved-connection test recorded in the last seven days."));
    const tests = Object.values(probe.counts || {}).reduce((a,b) => a+b,0);
    if (tests) section.append(diagElement("p", tests + (tests === 1 ? " manual test outcome recorded" : " manual test outcomes recorded") + " in the last seven UTC calendar days."));
  }
  const counts = group?.counts || {};
  const total = Object.values(counts).reduce((a,b) => a+b,0);
  if (group?.latest) {
    const outcome = group.latest.outcome;
    section.append(diagnosticExplanation(diagnosticDetail(outcome, label), "Last actual outcome", diagnosticSuccess.has(outcome) ? "success" : diagnosticNotFailure.has(outcome) ? "neutral" : "attention"));
    section.append(diagElement("small", new Date(group.latest.hour*1000).toLocaleString() + " (recorded hour)."));
  } else section.append(diagElement("p", total ? "No recent timestamped outcome; counts below are historical." : "No recent applicable work recorded. This is not a failure or a health check."));
  if (total) section.append(diagElement("p", total + (total === 1 ? " recorded outcome" : " recorded outcomes") + " in the last seven UTC calendar days. Expand a count for details."));
  for (const [code,count] of Object.entries(counts)) {
    if (!diagnosticLabels[code]) continue;
    const detail = diagnosticDetail(code, label);
    const card = document.createElement("details");
    card.append(diagElement("summary", detail[0] + " · " + count));
    for (const message of detail.slice(1)) card.append(diagElement("p", message));
    section.append(card);
  }
  return section;
}
async function loadFetchMetrics() {
  const status = document.querySelector("#fetch-status");
  const list = document.querySelector("#fetch-metrics");
  const refresh = document.querySelector("#refresh-fetch");
  refresh.disabled = true;
  status.textContent = "Refreshing recorded outcomes…";
  try {
    const response = await fetch("/api/admin/fetch-health");
    if (response.status === 401 || response.status === 403) throw new Error("Your account cannot access troubleshooting. Check that you are signed in as an administrator.");
    if (!response.ok) throw new Error("Could not read the saved troubleshooting records. Check app health, then refresh this page. This does not establish a provider outage.");
    const data = await response.json();
    list.replaceChildren();
    for (const [key,label] of [["overall","Retailer results"],["direct","Direct page reads"],["firecrawl","Firecrawl"],["browserless","Browserless (self-hosted)"],["browserless_cloud","Browserless Cloud"]]) {
      list.append(diagnosticGroup(label,data.groups[key],data.providers[key],data.groups[key+"_probe"],data.settings_available));
    }
    const ai = diagnosticGroup("AI explanations",data.groups.ai);
    const overview = document.createElement("section");
    overview.className = "report diagnostic-overview";
    overview.append(diagElement("h4", "What to look at first"));
    let issueCount = 0;
    for (const [key,label] of [["overall","Retailer results"],["direct","Direct page reads"],["firecrawl","Firecrawl"],["browserless","Browserless"],["browserless_cloud","Browserless Cloud"],["ai","AI explanations"]]) {
      const config = data.providers[key];
      const last = data.groups[key]?.latest;
      const probe = data.groups[key+"_probe"]?.latest;
      const state = diagnosticState(config, data.settings_available);
      if (config && (!data.settings_available || config.conflict || (config.enabled && (!config.configured || config.probe_only)))) {
        overview.append(diagnosticExplanation(state, label + " — current settings", "attention")); issueCount++;
      }
      // Do not imply a historical outcome is a current fault in an off provider.
      if (config && (!data.settings_available || !config.enabled)) continue;
      for (const [result,type] of [[last,"last actual outcome"],[probe,"last manual test"]]) {
        if (result && !diagnosticSuccess.has(result.outcome) && !diagnosticNotFailure.has(result.outcome)) {
          overview.append(diagnosticExplanation(diagnosticDetail(result.outcome, label, type === "last manual test"), label + " — " + type, "attention")); issueCount++;
        }
      }
    }
    if (!issueCount) overview.append(diagElement("p", "No issue identified in the latest applicable records. Providers without recent work have not been verified healthy."));
    overview.append(diagElement("small", "Recorded outcomes, not live tests. Check each source below for its timestamp, counts and current settings."));
    list.prepend(overview);
    for (const [key,label] of [["openrouter","OpenRouter"],["openai","OpenAI"],["groq","Groq"],["ollama","Ollama"]]) {
      const info=data.providers[key];
      if (info) ai.append(diagElement("p",label + ": " + (!data.settings_available ? "Unknown" : info.conflict ? "Conflicting selections" : !info.enabled ? "Off" : !info.configured ? "Incomplete settings" : info.active ? "Selected (not tested)" : "Not selected") + (info.env_locked ? " · Environment controlled" : "")));
    }
    const usage=data.ai_usage;
    if (usage && usage.requests) {
      const totals=document.createElement("details");
      totals.append(diagElement("summary","AI usage (last seven UTC days)"));
      totals.append(diagElement("p",usage.requests+" requests · "+usage.responses+" completed model responses. Aggregated only, with no user or search details."));
      if (usage.token_reports) totals.append(diagElement("p",usage.prompt_tokens.toLocaleString()+" input · "+usage.completion_tokens.toLocaleString()+" completion tokens from "+usage.token_reports+" provider receipts."));
      if (usage.reasoning_reports) totals.append(diagElement("p",usage.reasoning_tokens.toLocaleString()+" reasoning · "+usage.visible_tokens.toLocaleString()+" visible tokens from "+usage.reasoning_reports+" receipts."));
      if (usage.cost_reports) totals.append(diagElement("p","Provider-reported cost: US$"+usage.known_cost_usd.toFixed(6)+" ("+usage.cost_reports+" of "+usage.requests+" receipts). This is "+(usage.cost_reports===usage.requests?"the reported total.":"a partial total; unavailable receipts are not assumed free.")));
      else totals.append(diagElement("p","Providers have not supplied charge records for these requests. Actual cost is unknown."));
      ai.append(totals);
    }
    list.append(ai);
    const cap = data.cloud_cap === 0 ? "Cloud requests are disabled by the zero cap." : data.cloud_requests >= data.cloud_cap ?
      "Monthly request cap reached. New Cloud renders cannot start until the next UTC month or an administrator changes the limit." :
      "Within ShopSleuth’s request cap. Provider account limits may still apply.";
    const capCard=document.createElement("section");
    capCard.className="report";
    capCard.append(diagElement("h4","Browserless Cloud allowance"),diagElement("p",data.cloud_requests + " of " + data.cloud_cap + " requests reserved this UTC month (including manual tests)."),diagElement("p",cap));
    list.append(capCard);
    status.textContent="Snapshot refreshed at " + new Date().toLocaleTimeString() + ". No provider tests were run.";
    document.querySelector("#cloud-usage").textContent = data.cloud_requests + " of " + data.cloud_cap + " ShopSleuth attempts this UTC month.";
  } catch(error) { list.replaceChildren(); status.textContent = error.message; document.querySelector("#cloud-usage").textContent = "Monthly usage unavailable."; }
  finally { refresh.disabled = false; }
}
document.querySelector("#refresh-fetch").addEventListener("click",loadFetchMetrics);
loadFetchMetrics();

for (const button of document.querySelectorAll("[data-probe]")) {
  button.addEventListener("click", async () => {
    const status = document.querySelector('[data-probe-status="' + button.dataset.probe + '"]');
    if (button.disabled) return;
    if (Object.keys(collectProviderChanges(button.form)).length) {
      status.textContent = "Save your changes before testing.";
      return;
    }
    button.disabled = true;
    status.textContent = "Checking connection...";
    try {
      const response = await fetch("/api/admin/renderer-probe", {
        method:"POST", headers:{"Content-Type":"application/json","X-CSRF-Token":csrfToken},
        body:JSON.stringify({provider:button.dataset.probe})
      });
      const result = await response.json();
      status.textContent = response.ok ? result.message : (result.error || "Could not connect. Try again later.");
    } catch (_) { status.textContent = "Could not connect. Try again later."; }
    finally { button.disabled = button.dataset.locked === "1"; }
  });
}

const cloudTest = document.querySelector("[data-cloud-test]");
cloudTest.addEventListener("click", async () => {
  const status = document.querySelector("[data-cloud-test-status]");
  const fields = cloudTest.form.elements;
  if (fields.secret.value || fields.endpoint.value !== fields.endpoint.dataset.initial ||
      fields.monthly_limit.value !== fields.monthly_limit.dataset.initial) {
    status.textContent = "Save your changed region, token or monthly cap before testing.";
    return;
  }
  if (!await confirmAction("Test Browserless Cloud?", "This loads a sample page using the saved token. It uses one monthly request and may consume Browserless account units.", "Run test")) return;
  cloudTest.disabled = true;
  status.textContent = "Checking connection...";
  try {
    const response = await fetch("/api/admin/browserless-cloud-test", {
      method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrfToken},
      body: JSON.stringify({confirmed: true})
    });
    const result = await response.json();
    status.textContent = response.ok ? result.message : (result.error || "Could not connect. Try again later.");
    await loadFetchMetrics();
  } catch (_) { status.textContent = "Could not connect. Try again later."; }
  finally { cloudTest.disabled = cloudTest.dataset.locked === "1"; }
});


for (const form of forms) {
  const button = form.querySelector("[data-direct-models]");
  if (!button) continue;
  const picker = form.querySelector("[data-direct-model-picker]");
  const notice = form.querySelector("[data-direct-model-status]");
  let pricedModel = null;
  function clearStalePrices() {
    const field = form.elements.model, model = field.value.trim();
    if (pricedModel === model || (pricedModel === null && model === field.dataset.initial)) return;
    pricedModel = model;
    for (const name of ["input_usd_per_million", "output_usd_per_million"]) {
      if (form.elements[name] && !form.elements[name].disabled) form.elements[name].value = "";
    }
    notice.textContent = form.dataset.provider === "ollama" ? "Local model selected. Save when ready." : "Model changed. Enter current direct-provider token prices before enabling.";
  }
  form.elements.model.addEventListener("change", clearStalePrices);
  picker.addEventListener("change", () => {
    if (picker.value && !form.elements.model.disabled) {
      form.elements.model.value = picker.value;
      clearStalePrices();
    }
  });
  let loading = false, pendingSync = false;
  const model = form.elements.model;
  async function loadModels(force = false) {
    if (loading) { pendingSync = true; return; }
    if (model.disabled || form.dataset.catalogConfigured !== "1") {
      picker.replaceChildren(new Option("Save the provider configuration first", ""));
      picker.disabled = true;
      picker.dataset.locked = "1";
      model.readOnly = false;
      return;
    }
    loading = true;
    button.disabled = picker.disabled = true;
    model.readOnly = true;
    picker.replaceChildren(new Option("Loading models", ""));
    notice.textContent = "Loading provider models.";
    try {
      const response = await fetch("/api/admin/direct-models", {
        method: "POST", headers: {"Content-Type":"application/json", "X-CSRF-Token": csrfToken},
        body: JSON.stringify({provider: form.dataset.provider, refresh: force})
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Model listing unavailable.");
      if (pendingSync) return;
      const present = result.models.includes(model.value);
      picker.replaceChildren(new Option("Select a listed model", ""),
        ...result.models.map(model => new Option(model, model)));
      if (present) picker.value = model.value;
      picker.disabled = model.disabled || result.models.length === 0;
      picker.dataset.locked = picker.disabled ? "1" : "0";
      model.readOnly = result.models.length > 0 && (!model.value || present);
      notice.textContent = result.models.length
        ? (form.dataset.provider === "ollama" ? "Select a locally installed model." : "Select a listed model. Check current pricing and JSON-mode compatibility before enabling.") +
          (!model.readOnly ? " Saved model was not listed; manual entry remains available." : "")
        : "No candidate models returned. Enter a supported model manually.";
    } catch (error) {
      model.readOnly = false;
      picker.replaceChildren(new Option("Model listing unavailable", ""));
      picker.dataset.locked = "1";
      notice.textContent = error.message;
    } finally {
      loading = false;
      button.disabled = button.dataset.locked === "1";
      if (pendingSync) { pendingSync = false; loadModels(); }
    }
  }
  button.addEventListener("click", () => loadModels(true));
  form.closest("details").addEventListener("toggle", () => {
    if (form.closest("details").open) loadModels();
  });
  picker.addEventListener("direct-sync", () => {
    if (form.closest("details").open) loadModels();
  });
}

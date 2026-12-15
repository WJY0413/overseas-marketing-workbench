// Run with node scripts/test_signature_preview.cjs. No browser or network required.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const page = fs.readFileSync(path.join(__dirname, "../app/templates/index.html"), "utf8");
const script = page.slice(page.indexOf("const templateSelect ="), page.indexOf("const timeCheck ="));
const elements = {};
const requests = [];
const document = {
  getElementById(id) {
    return elements[id] ??= {
      value: "", selectedOptions: [],
      addEventListener(event, handler) { this[event] = handler; },
      set textContent(text) { this.innerHTML = text; },
    };
  },
  querySelectorAll(selector) { return selector === ".draft-prep-checkbox" ? [prep] : []; },
  querySelector(selector) { return selector === ".draft-prep-checkbox:checked" && prep.checked ? prep : null; },
};
const prep = document.getElementById("prep");
prep.value = "10";
const fetch = url => new Promise((resolve, reject) => requests.push({ url, resolve, reject }));
const window = { addEventListener(event, handler) { this[event] = handler; } };
let observe;
class IntersectionObserver {
  constructor(callback) { observe = callback; }
  observe() {}
}
vm.runInNewContext(script, { document, window, fetch, URLSearchParams, IntersectionObserver });

const field = name => elements["signature-preview-" + name];
function choose(name, value) {
  field(name).value = value;
  return field(name).change();
}
function preview(value) {
  return { enabled: true, html: value, country: value,
    context: { sender_email: value, region: value, phone: value } };
}
function checkPreview(value) {
  for (const name of ["body", "country", "email", "region", "phone"]) {
    assert.equal(field(name).innerHTML, value, name);
  }
}

async function verify() {
  const first = choose("contact", "1");
  const second = choose("contact", "2");
  requests[1].resolve({ ok: true, json: async () => preview("second") });
  await second;
  requests[0].resolve({ ok: true, json: async () => preview("first") });
  await first;
  checkPreview("second");

  const oldSender = choose("sender", "3");
  assert.equal(field("email").innerHTML, "-");
  const newSender = choose("sender", "4");
  assert.match(requests[3].url, /contact_id=2&sender_id=4/);
  requests[3].resolve({ ok: true, json: async () => preview("latest") });
  await newSender;
  requests[2].reject(new Error("late failure"));
  await oldSender;
  checkPreview("latest");

  const pending = choose("contact", "5");
  let finishParsing;
  requests[4].resolve({ ok: true, json: () => new Promise(resolve => { finishParsing = resolve; }) });
  await new Promise(resolve => setImmediate(resolve));
  await choose("contact", "");
  finishParsing(preview("cleared"));
  await pending;
  assert.match(field("body").innerHTML, /请选择/);
  assert.equal(field("email").innerHTML, "-");

  // Back/forward navigation can restore select values after the script runs, without change events.
  const old = choose("contact", "6");
  const template = elements["template-select"];
  template.value = "9";

  field("contact").value = "7";
  field("sender").value = "8";
  window.pageshow();

  assert.match(requests[6].url, /contact_id=7&sender_id=8/);
  window.pageshow();
  assert.equal(requests.length, 7);
  requests[6].resolve({ ok: true, json: async () => preview("restored") });
  await new Promise(resolve => setImmediate(resolve));
  requests[5].resolve({ ok: true, json: async () => preview("old") });
  await old;
  checkPreview("restored");

  // Changing the draft roster alone leaves the currently previewed contact intact.
  prep.checked = true;
  prep.change();
  prep.checked = false;
  prep.change();
  assert.equal(requests.length, 7);
  checkPreview("restored");

  await choose("contact", "");
  prep.checked = true;
  prep.change();
  assert.equal(field("contact").value, prep.value);
  assert.match(requests[7].url, /contact_id=10&sender_id=8/);
  field("from-checked").click();
  assert.equal(requests.length, 9);
  assert.equal(requests[8].url, requests[7].url);

  // The restored template must not fetch a body until the compose panel is visible.
  observe([{ isIntersecting: true }]);
  assert.equal(requests[9].url, "/templates/9/preview");
  template.value = "10";
  const latest = template.change();
  requests[10].resolve({ok: true, json: async () => ({subject:"Latest", body:"New body"})});
  await latest;
  requests[9].resolve({ok: true, json: async () => ({subject:"Earlier", body:"Old body"})});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(elements["template-preview-subject"].innerHTML, "Latest");
  assert.match(elements["template-preview-body"].srcdoc, /New body$/);
}

verify().catch(error => { console.error(error); process.exitCode = 1; });

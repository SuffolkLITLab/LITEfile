// Run with NODE_PATH pointing to an existing node_modules containing jsdom.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { JSDOM } = require("jsdom");

const html = readFileSync(join(__dirname, "progressive-disclosure.html"), "utf8");

function setup(t, mode) {
  // Exercise DOM behavior only. jsdom 20 cannot parse the CSS container query.
  // Its default resource loader is disabled. Only run the inline finder.
  const dom = new JSDOM(html.replace(/<style>[\s\S]*?<\/style>/, ""), { runScripts: "outside-only" });
  t.after(() => dom.window.close());
  const { window } = dom;
  const { document } = window;
  window.ResizeObserver = class { observe() {} };
  window.HTMLElement.prototype.scrollIntoView = () => {};
  window.eval(document.querySelector("script:not([type])").textContent);

  const el = id => document.getElementById(id);
  function change(id, value, event) {
    el(id).focus();
    el(id).value = value;
    el(id).dispatchEvent(new window.Event(event, { bubbles: true }));
  }
  function pickCase(name) {
    el("settings").open = true;
    const option = [...el("fixture").options].find(o => o.text.startsWith(name + " ·"));
    change("fixture", option.value, "change");
    assert.equal(document.activeElement, el("fixture"));
  }
  function navigate(action) {
    return new Promise(resolve => {
      window.addEventListener("popstate", resolve, { once: true });
      action();
    });
  }
  change("mode", mode, "change");
  return { el, document, history: window.history, pickCase, navigate,
    search: value => change("query", value, "input") };
}

for (const mode of ["open", "compact"]) {
  test(mode + " · equal result counts in different courts", async t => {
    const { el, search, pickCase, navigate, document, history } = setup(t, mode);
    const status = el("message");
    assert.equal(status.getAttribute("role"), "status");
    assert.equal(status.getAttribute("aria-live"), "polite");
    assert.equal(status.getAttribute("aria-atomic"), "true");
    search("Agreement");
    assert.equal(status.textContent, "1 filing type matching your search.");
    assert.equal(el("rows").children.length, 1);
    el("code-7002").click();
    assert.equal(document.activeElement, el("reviewHeading"));
    await navigate(() => el("back").click());
    assert.equal(document.activeElement, el("code-7002"));
    pickCase("Willow");
    assert.equal(el("query").value, "Agreement");
    assert.equal(el("rows").children.length, 1);
    assert.equal(el("code-7002"), null);
    assert.ok(el("code-8002"));
    assert.equal(el("message"), status);
    assert.match(status.textContent, /Silver Willow Demo Court/i);
    assert.match(status.textContent, /subsequent filing/i);
    assert.match(status.textContent, /1 filing type matching your search/);
    await navigate(() => history.forward());
    assert.ok(el("review").hidden);
    el("code-8002").click();
    assert.equal(el("pickedCode").textContent, "8002");
    await navigate(() => history.back());
    assert.equal(document.activeElement, el("code-8002"));
    assert.equal(el("query").value, "Agreement");
  });

  test(mode + " · same court, same zero count, different stage", t => {
    const { el, search, pickCase, document } = setup(t, mode);
    search("meteor");
    pickCase("Birch");
    assert.match(el("message").textContent, /Paper Birch Demo Court/i);
    assert.match(el("message").textContent, /initial filing/i);
    assert.match(el("message").textContent, /No filing types match/);
    assert.match(el("message").textContent, /clear your search/i);
    pickCase("Cedar");
    assert.match(el("message").textContent, /subsequent filing/i);
    assert.equal(el("rows").children.length, 0);
    el("clear").click();
    assert.equal(document.activeElement, el("query"));
  });

  test(mode + " · switch with empty search", t => {
    const { el, pickCase } = setup(t, mode);
    pickCase("Maple");
    assert.match(el("message").textContent, /Silver Willow Demo Court/i);
    assert.match(el("message").textContent, /initial filing/i);
    if (mode === "compact") {
      assert.equal(el("samples").hidden, false);
      assert.ok(el("matches").hidden);
    } else {
      assert.match(el("message").textContent, /33 filing types/);
    }
  });
}

test("compact · return to sample and exact family row", async t => {
  const { el, navigate, document, history } = setup(t, "compact");
  el("sample-Answer").click();
  await navigate(() => el("back").click());
  assert.equal(document.activeElement, el("sample-Answer"));
  el("sample-Appearance").click();
  el("code-7005").click();
  assert.equal(document.activeElement, el("reviewHeading"));
  await navigate(() => history.back());
  assert.equal(el("rows").children.length, 5);
  assert.equal(document.activeElement, el("code-7005"));
});

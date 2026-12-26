import assert from "node:assert/strict";
import { test } from "node:test";

import { run } from "../../src/linkcast/ui/frontend/static/customize.js";
import { Element } from "./fakes.mjs";

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

function open({ customized = false, answers = [] } = {}) {
  const parts = {
    state: new Element("state", { text: customized ? "Customized" : "Default" }),
    box: new Element("textarea"),
    restore: new Element("restore", { hidden: !customized }),
    save: new Element("save"),
    keep: new Element("keep"),
    danger: new Element("danger"),
    result: new Element("result", { hidden: true }),
  };
  parts.box.value = parts.box.defaultValue = "old text";
  parts.confirm = new Element("confirm", { hidden: true, children: [parts.keep, parts.danger] });
  const part = new Element(customized ? "part customized" : "part", {
    data: { name: "approach" },
    children: [parts.state, parts.box, parts.restore, parts.save, parts.confirm, parts.result],
  });
  const main = new Element("customize", {
    data: {
      default: "Default", customized: "Customized", saved: "saved", restored: "restored",
      empty: "empty", tooLong: "too long", failed: "not saved", failedRestore: "not restored",
    },
    children: [part],
  });
  const document = {
    querySelector: () => main,
    querySelectorAll: (selector) => main.querySelectorAll(selector),
  };
  const requests = [];
  const fetch = async (url, options) => {
    requests.push([options.method, url, options.body]);
    const answer = answers.shift() ?? [503, { error: "failed" }];
    if (typeof answer === "function") return answer();
    const [status, body] = answer;
    return { ok: status < 300, json: async () => body };
  };
  run({ document, fetch });
  const type = (text) => {
    parts.box.value = text;
    parts.box.listeners.input();
  };
  return { ...parts, part, requests, type };
}

test("Save is off until the text changes, and sends nothing before", async () => {
  const page = open();
  assert.equal(page.save.disabled, true);
  page.save.click();
  await settle();
  assert.deepEqual(page.requests, []);
  page.type("new text");
  assert.equal(page.save.disabled, false);
  page.type("old text");
  assert.equal(page.save.disabled, true);
});

test("a save sends the text and marks the part as customized", async () => {
  const page = open({ answers: [[200, { text: "new text", customized: true }]] });
  page.type("new text");
  page.save.click();
  await settle();
  assert.deepEqual(page.requests, [["POST", "/customize/approach", JSON.stringify({ text: "new text" })]]);
  assert.equal(page.state.textContent, "Customized");
  assert.ok(page.part.classes.includes("customized"));
  assert.equal(page.restore.hidden, false);
  assert.equal(page.result.textContent, "saved");
  assert.equal(page.save.disabled, true);
});

for (const [answer, message] of [
  [[400, { error: "empty" }], "empty"],
  [[400, { error: "too_long" }], "too long"],
  [[503, { error: "failed" }], "not saved"],
  [() => Promise.reject(new Error("offline")), "not saved"],
  [() => ({ ok: false, json: () => Promise.reject(new Error("html")) }), "not saved"],
]) {
  test(`a refused or failed save keeps the text typed: ${message}`, async () => {
    const page = open({ answers: [answer] });
    page.type("new text");
    page.save.click();
    await settle();
    assert.equal(page.box.value, "new text");
    assert.equal(page.result.textContent, message);
    assert.ok(page.result.classes.includes("failure"));
    assert.equal(page.state.textContent, "Default");
    assert.equal(page.save.disabled, false);
  });
}

test("Restore default asks first, Keep sends nothing", async () => {
  const page = open({ customized: true });
  page.restore.click();
  assert.equal(page.confirm.hidden, false);
  page.keep.click();
  assert.equal(page.confirm.hidden, true);
  assert.deepEqual(page.requests, []);
});

test("one confirmation restores once and writes the default in the box", async () => {
  const page = open({ customized: true, answers: [[200, { text: "default text", customized: false }]] });
  page.restore.click();
  page.danger.click();
  page.danger.click();
  await settle();
  assert.deepEqual(page.requests, [["POST", "/customize/approach/restore", undefined]]);
  assert.equal(page.box.value, "default text");
  assert.equal(page.state.textContent, "Default");
  assert.equal(page.restore.hidden, true);
  assert.equal(page.confirm.hidden, true);
  assert.equal(page.result.textContent, "restored");
  assert.equal(page.save.disabled, true);
});

test("a failed restore keeps the text", async () => {
  const page = open({ customized: true, answers: [[503, { error: "failed" }]] });
  page.restore.click();
  page.danger.click();
  await settle();
  assert.equal(page.box.value, "old text");
  assert.equal(page.result.textContent, "not restored");
  assert.equal(page.state.textContent, "Customized");
});

import assert from "node:assert/strict";
import { test } from "node:test";

import { run } from "../../src/linkcast/ui/frontend/static/connections.js";
import { fakePage } from "./fakes.mjs";

const TOKENS = [201, { feed: "https://feed.example.test/feed/new/feed.xml", sending: "new-sending" }];
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

async function open(options) {
  const page = fakePage(options);
  run(page);
  await settle();
  return page;
}

test("a later visit sends nothing and stays masked", async () => {
  const page = await open();
  assert.deepEqual(page.requests, []);
  assert.equal(page.sending.shown.textContent, "******");
});

test("the first sign-in sends one POST at once and writes the two values as text", async () => {
  const page = await open({ start: true, answers: [TOKENS] });
  assert.deepEqual(page.requests, [["POST", "/connections/start"]]);
  assert.equal(page.feed.shown.textContent, TOKENS[1].feed);
  assert.equal(page.sending.shown.textContent, "new-sending");
  for (const parts of [page.feed, page.sending]) {
    assert.equal(parts.copy.hidden, false);
    assert.equal(parts.regenerate.hidden, true);
    assert.equal(parts.fresh.hidden, false);
    assert.equal(parts.note.hidden, true);
  }
});

test("a prerendered page sends nothing before it is shown", async () => {
  const page = await open({ start: true, prerendering: true, answers: [TOKENS] });
  assert.deepEqual(page.requests, []);
  page.document.prerendering = false;
  page.fire("prerenderingchange");
  await settle();
  assert.deepEqual(page.requests, [["POST", "/connections/start"]]);
  assert.equal(page.sending.shown.textContent, "new-sending");
});

test("a user created by another page stays masked, with Regenerate and no error", async () => {
  const page = await open({ start: true, answers: [[409, { error: "exists" }]] });
  assert.equal(page.sending.shown.textContent, "******");
  assert.equal(page.sending.regenerate.hidden, false);
  assert.equal(page.sending.error.hidden, true);
});

for (const answer of [[503, { error: "unavailable" }], () => Promise.reject(new Error("offline")), () => ({ status: 200, ok: true, json: () => Promise.reject(new Error("html")) })]) {
  test("a first sign-in that fails says to reload and shows no value", async () => {
    const page = await open({ start: true, answers: [answer] });
    assert.equal(page.feed.error.textContent, "start failed");
    assert.equal(page.feed.error.hidden, false);
    assert.match(page.feed.shown.textContent, /\*{6}/);
    assert.equal(page.feed.copy.hidden, true);
  });
}

test("one confirmation sends one POST, whatever the clicks", async () => {
  const page = await open({ answers: ["hang"] });
  page.sending.regenerate.click();
  assert.equal(page.sending.confirm.hidden, false);
  assert.deepEqual(page.requests, []);
  page.sending.danger.click();
  page.sending.danger.click();
  await settle();
  assert.deepEqual(page.requests, [["POST", "/connections/sending"]]);
  assert.equal(page.sending.danger.disabled, true);
});

test("Keep closes the confirmation and sends nothing", async () => {
  const page = await open();
  page.feed.regenerate.click();
  page.feed.keep.click();
  assert.equal(page.feed.confirm.hidden, true);
  assert.deepEqual(page.requests, []);
});

test("a regeneration writes the new value of that section only", async () => {
  const page = await open({ answers: [[200, { value: "regenerated" }]] });
  page.sending.regenerate.click();
  await page.sending.danger.click();
  assert.equal(page.sending.shown.textContent, "regenerated");
  assert.equal(page.sending.confirm.hidden, true);
  assert.equal(page.sending.copy.hidden, false);
  assert.match(page.feed.shown.textContent, /\*{6}/);
});

for (const [status, message] of [[409, "changed"], [503, "failed"]]) {
  test(`a regeneration answered ${status} says so and can be tried again`, async () => {
    const page = await open({ answers: [[status, {}], [200, { value: "second" }]] });
    page.feed.regenerate.click();
    await page.feed.danger.click();
    assert.equal(page.feed.error.textContent, message);
    assert.match(page.feed.shown.textContent, /\*{6}/);
    page.feed.regenerate.click();
    await page.feed.danger.click();
    assert.equal(page.feed.shown.textContent, "second");
    assert.equal(page.feed.error.hidden, true);
  });
}

test("Copy copies the value shown", async () => {
  const page = await open({ answers: [[200, { value: "regenerated" }]] });
  page.address.copy.click();
  page.sending.regenerate.click();
  await page.sending.danger.click();
  page.sending.copy.click();
  assert.deepEqual(page.copied, ["https://entry.example.test", "regenerated"]);
});

test("leaving the page puts the asterisks back", async () => {
  const page = await open({ start: true, answers: [TOKENS] });
  page.fire("pagehide");
  for (const parts of [page.feed, page.sending]) {
    assert.equal(parts.shown.textContent, parts.shown.dataset.masked);
    assert.equal(parts.copy.hidden, true);
    assert.equal(parts.regenerate.hidden, false);
    assert.equal(parts.fresh.hidden, true);
    assert.equal(parts.note.hidden, false);
  }
  assert.equal(page.address.shown.textContent, "https://entry.example.test");
  assert.deepEqual(page.requests, [["POST", "/connections/start"]]);
});

test("an answer that arrives after the page was left is not written", async () => {
  let answer;
  const late = () => new Promise((resolve) => (answer = resolve));
  const page = await open({ answers: [late] });
  page.sending.regenerate.click();
  const sent = page.sending.danger.click();
  await settle();
  page.fire("pagehide");
  answer({ status: 200, ok: true, json: async () => ({ value: "late" }) });
  await sent;
  assert.equal(page.sending.shown.textContent, "******");
});

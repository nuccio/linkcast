import assert from "node:assert/strict";
import { test } from "node:test";

import { createSender, originPattern, parseEntryUrl } from "../../chrome-extension/send.js";
import { ENTRY, PAGE, TOKEN, captureConsole, fakeChrome, fakeFetch } from "./fakes.mjs";

function setup({ status = 202, ...options } = {}) {
  const chrome = fakeChrome(options);
  const fetch = fakeFetch(status);
  return { chrome, fetch, sender: createSender({ chrome, fetch }) };
}

test("sends the request of send-link.sh with no brief", async () => {
  const { fetch, sender } = setup();
  await sender.send(PAGE);
  const [{ url, options }] = fetch.calls;
  assert.equal(url, `${ENTRY}/links`);
  assert.equal(options.method, "POST");
  assert.deepEqual(options.headers, {
    "Content-Type": "application/json",
    Authorization: `Bearer ${TOKEN}`,
  });
  assert.deepEqual(JSON.parse(options.body), { url: PAGE, brief: "" });
  assert.equal(options.redirect, "error");
  assert.equal(options.credentials, "omit");
});

const UNKNOWN = "No valid answer from LinkCast; the link may have been received";
const ANSWERS = [
  [202, "sent", "Sent to LinkCast"],
  [400, "rejected", "This address was not accepted"],
  [401, "unauthorized", "The sending token was not accepted: check the settings"],
  [429, "limit", "Daily limit reached, the link was not sent"],
  [503, "unavailable", "LinkCast could not start the episode, try again"],
  [200, "unknown", UNKNOWN],
  [500, "unknown", UNKNOWN],
  [new TypeError("Failed to fetch"), "unknown", UNKNOWN],
];

for (const [status, kind, text] of ANSWERS) {
  test(`answer ${status.message ?? status} is shown as ${kind}, with one request`, async () => {
    const { fetch, sender } = setup({ status });
    assert.deepEqual(await sender.send(PAGE), { kind, text });
    assert.equal(fetch.calls.length, 1);
  });
}

test("no answer within the timeout is unknown", async () => {
  const fetch = (url, { signal }) =>
    new Promise((resolve, reject) => signal.addEventListener("abort", () => reject(new Error("aborted"))));
  const sender = createSender({ chrome: fakeChrome(), fetch, timeoutMs: 10 });
  assert.deepEqual(await sender.send(PAGE), { kind: "unknown", text: UNKNOWN });
});

for (const [name, options] of [
  ["no address", { local: { token: TOKEN } }],
  ["no token", { local: { entryUrl: ENTRY } }],
  ["an address that is not https", { local: { entryUrl: "http://entry.example.test", token: TOKEN } }],
  ["no access to the host", { granted: false }],
]) {
  test(`with ${name} nothing is sent and the settings are asked`, async () => {
    const { fetch, sender } = setup(options);
    assert.equal((await sender.send(PAGE)).kind, "settings");
    assert.equal(fetch.calls.length, 0);
  });
}

for (const url of ["chrome://extensions/", "file:///tmp/page.html", "about:blank", undefined]) {
  test(`a tab at ${url} is refused and nothing is sent`, async () => {
    const { fetch, sender } = setup();
    assert.deepEqual(await sender.send(url), {
      kind: "unsupported",
      text: "Only http and https pages can be sent",
    });
    assert.equal(fetch.calls.length, 0);
  });
}

test("an accepted address is not sent again unless asked", async () => {
  const { fetch, sender } = setup();
  await sender.send(PAGE);
  assert.deepEqual(await sender.send(PAGE), { kind: "already", text: "Already sent since Chrome started" });
  assert.equal(fetch.calls.length, 1);
  assert.equal((await sender.send(PAGE, { again: true })).kind, "sent");
  assert.equal(fetch.calls.length, 2);
});

test("accepted addresses live in the session storage, not in the local one", async () => {
  const { chrome, fetch } = setup();
  await createSender({ chrome, fetch }).send(PAGE);
  assert.deepEqual(chrome.storage.local.data, { entryUrl: ENTRY, token: TOKEN });
  // A new service worker still knows it.
  assert.equal((await createSender({ chrome, fetch }).send(PAGE)).kind, "already");
});

test("a refused address is not remembered", async () => {
  const { fetch, sender } = setup({ status: 503 });
  await sender.send(PAGE);
  assert.equal((await sender.send(PAGE)).kind, "unavailable");
  assert.equal(fetch.calls.length, 2);
});

test("a second send while the first is pending joins it", async () => {
  const { fetch, sender } = setup();
  const [first, second] = await Promise.all([sender.send(PAGE), sender.send(PAGE)]);
  assert.deepEqual(first, second);
  assert.equal(fetch.calls.length, 1);
});

test("an unexpected failure of the browser is reported, not thrown", async () => {
  const { chrome, sender } = setup();
  chrome.storage.local.get = async () => {
    throw new Error("broken");
  };
  assert.equal((await sender.send(PAGE)).kind, "unknown");
});

test("the token and the addresses are never written to the console", async () => {
  const written = await captureConsole(async () => {
    for (const status of [202, 401, new Error(`${ENTRY} ${TOKEN}`)]) {
      await setup({ status }).sender.send(PAGE);
    }
  });
  assert.deepEqual(written, []);
});

test("the entry address must be a bare https address", () => {
  assert.equal(parseEntryUrl(` ${ENTRY}/ `), ENTRY);
  assert.equal(parseEntryUrl("https://entry.example.test:8443"), "https://entry.example.test:8443");
  for (const text of [
    "http://entry.example.test",
    `${ENTRY}/links`,
    `${ENTRY}?a=1`,
    `${ENTRY}#a`,
    "https://user:password@entry.example.test",
    "entry.example.test",
    "",
  ]) {
    assert.equal(parseEntryUrl(text), null, text);
  }
});

test("the host permission has no port", () => {
  assert.equal(originPattern("https://entry.example.test:8443"), "https://entry.example.test/*");
});

test("the service worker sends on a message and keeps the storage from content scripts", async () => {
  const chrome = fakeChrome();
  const fetch = fakeFetch(202);
  globalThis.chrome = chrome;
  globalThis.fetch = fetch;
  await import("../../chrome-extension/background.js");

  assert.equal(chrome.storage.local.access, "TRUSTED_CONTEXTS");
  const [listener] = chrome.listeners;
  const answer = (message) =>
    new Promise((resolve) => assert.equal(listener(message, {}, resolve), true));

  assert.equal((await answer({ type: "send", url: PAGE })).kind, "sent");
  assert.equal((await answer({ type: "send", url: PAGE })).kind, "already");
  assert.equal((await answer({ type: "send", url: PAGE, again: true })).kind, "sent");
  assert.equal(fetch.calls.length, 2);
  assert.equal(listener({ type: "other" }, {}, () => {}), false);
});

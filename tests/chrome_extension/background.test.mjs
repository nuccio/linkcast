import assert from "node:assert/strict";
import { test } from "node:test";

import { PAGE, fakeChrome, fakeFetch } from "./fakes.mjs";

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

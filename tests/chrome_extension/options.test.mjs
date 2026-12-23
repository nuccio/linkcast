import assert from "node:assert/strict";
import { test } from "node:test";

import { run } from "../../chrome-extension/options.js";
import { ENTRY, TOKEN, captureConsole, fakeChrome, fakeDocument } from "./fakes.mjs";

async function open(options) {
  const chrome = fakeChrome(options);
  const document = fakeDocument(["settings", "entry-url", "token", "remove", "status"]);
  await run({ chrome, document });
  const { elements } = document;
  const save = async (address, token) => {
    elements["entry-url"].value = address;
    elements.token.value = token;
    await elements.settings.listeners.submit({ preventDefault() {} });
  };
  return { chrome, elements, save, saved: chrome.storage.local.data };
}

const permissions = (chrome) => chrome.log.filter(([name]) => name !== "contains");

test("Save asks for the saved address only, first thing, and stores both values", async () => {
  const { chrome, elements, save, saved } = await open({ local: {} });
  const asked = save(`${ENTRY}/`, ` ${TOKEN}\n`);
  // The permission is asked during the click, before anything is awaited.
  assert.deepEqual(permissions(chrome), [["request", ["https://entry.example.test/*"]]]);
  await asked;
  assert.deepEqual(saved, { entryUrl: ENTRY, token: TOKEN });
  assert.equal(elements.token.value, "");
  assert.equal(elements.status.textContent, "Saved");
});

test("nothing is stored when the access is refused", async () => {
  const { elements, save, saved } = await open({ local: {}, granted: false });
  await save(ENTRY, TOKEN);
  assert.deepEqual(saved, {});
  assert.equal(elements.status.textContent, "Access to the address was not granted: nothing was saved");
});

test("an address that is not a bare https address is refused", async () => {
  const { chrome, elements, save, saved } = await open({ local: {} });
  for (const address of ["http://entry.example.test", `${ENTRY}/links`]) {
    await save(address, TOKEN);
    assert.equal(elements.status.textContent, "Enter the address for the extension, as \"Connections\" shows it");
  }
  assert.deepEqual(saved, {});
  assert.deepEqual(permissions(chrome), []);
});

test("a saved token is never put back in the field, and an empty field keeps it", async () => {
  const { elements, save, saved } = await open();
  assert.equal(elements["entry-url"].value, ENTRY);
  assert.equal(elements.token.value, "");
  assert.equal(elements.token.placeholder, "A token is saved");
  await save(ENTRY, "");
  assert.equal(saved.token, TOKEN);
  await save(ENTRY, "another-token");
  assert.equal(saved.token, "another-token");
});

test("a new address needs its token typed again, and the old access is removed", async () => {
  const { chrome, elements, save, saved } = await open();
  await save("https://other.example.test", "");
  assert.equal(elements.status.textContent, "Type the sending token of this address");
  assert.equal(saved.entryUrl, ENTRY);
  await save("https://other.example.test", "other-token");
  assert.deepEqual(saved, { entryUrl: "https://other.example.test", token: "other-token" });
  assert.deepEqual(permissions(chrome), [
    ["request", ["https://other.example.test/*"]],
    ["remove", ["https://entry.example.test/*"]],
  ]);
});

test("Remove token deletes it", async () => {
  const { elements, saved } = await open();
  await elements.remove.listeners.click();
  assert.deepEqual(saved, { entryUrl: ENTRY });
  assert.equal(elements.token.placeholder, "");
  assert.equal(elements.status.textContent, "Token removed");
});

test("the settings are never written to the console", async () => {
  const written = await captureConsole(async () => {
    const { save } = await open();
    await save(ENTRY, TOKEN);
    await save("not an address", TOKEN);
  });
  assert.deepEqual(written, []);
});

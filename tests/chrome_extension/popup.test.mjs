import assert from "node:assert/strict";
import { test } from "node:test";

import { run } from "../../chrome-extension/popup.js";
import { PAGE, fakeChrome, fakeDocument } from "./fakes.mjs";

async function open(...answers) {
  const chrome = fakeChrome();
  const document = fakeDocument(["status", "again"]);
  const { status, again } = document.elements;
  again.hidden = true;
  const sent = [];
  chrome.runtime.sendMessage = async (message) => {
    sent.push({ ...message, shown: status.textContent });
    const answer = answers.shift();
    if (answer instanceof Error) throw answer;
    return answer;
  };
  await run({ chrome, document });
  return { chrome, status, again, sent };
}

test("opening the panel sends the tab and shows Sending, then the result", async () => {
  const { status, again, sent } = await open({ kind: "sent", text: "Sent to LinkCast" });
  assert.deepEqual(sent, [{ type: "send", url: PAGE, again: false, shown: "Sending" }]);
  assert.equal(status.textContent, "Sent to LinkCast");
  assert.equal(again.hidden, true);
});

test("a missing setting opens the options page", async () => {
  const { chrome } = await open({ kind: "settings", text: "Set the address and the sending token in the settings" });
  assert.equal(chrome.opened, 1);
});

test("an address already sent offers Send again, which sends", async () => {
  const { status, again, sent } = await open(
    { kind: "already", text: "Already sent since Chrome started" },
    { kind: "sent", text: "Sent to LinkCast" },
  );
  assert.equal(again.hidden, false);
  assert.equal(sent.length, 1);
  await again.listeners.click();
  assert.deepEqual(sent[1], { type: "send", url: PAGE, again: true, shown: "Sending" });
  assert.equal(status.textContent, "Sent to LinkCast");
  assert.equal(again.hidden, true);
});

for (const [name, answer] of [
  ["stops", new Error("The message port closed")],
  ["gives no answer", undefined],
]) {
  test(`a service worker that ${name} is shown as no valid answer`, async () => {
    const { status, again, sent } = await open(answer);
    assert.equal(status.textContent, "No valid answer from LinkCast; the link may have been received");
    assert.equal(again.hidden, true);
    assert.equal(sent.length, 1);
  });
}

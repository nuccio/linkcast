// The service worker sends, so that closing the panel does not stop the sending.
import { createSender } from "./send.js";

const sender = createSender({ chrome, fetch: (...args) => fetch(...args) });

// The settings hold the token: no content script may read them.
chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });

chrome.runtime.onMessage.addListener((message, from, respond) => {
  if (message?.type !== "send") return false;
  sender.send(message.url, { again: message.again === true }).then(respond);
  return true; // the answer comes later
});

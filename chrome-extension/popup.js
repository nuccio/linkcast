// The panel of the toolbar icon: it asks the service worker to send and shows the answer.
import { NO_ANSWER } from "./send.js";

export async function run({ chrome, document }) {
  const status = document.getElementById("status");
  const again = document.getElementById("again");
  // activeTab gives the address of the tab the icon was clicked on; the page is not read.
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });

  async function send(repeat) {
    again.hidden = true;
    status.textContent = "Sending";
    let answer;
    try {
      answer = await chrome.runtime.sendMessage({ type: "send", url: tab?.url, again: repeat });
    } catch {
      // the service worker stopped: the link may have left
    }
    answer ??= NO_ANSWER;
    status.textContent = answer.text;
    again.hidden = answer.kind !== "already";
    if (answer.kind === "settings") chrome.runtime.openOptionsPage();
  }

  again.addEventListener("click", () => send(true));
  await send(false);
}

if (globalThis.document) run({ chrome: globalThis.chrome, document: globalThis.document });

// The settings: the address for the extension and the sending token, in the local storage only.
import { originPattern, parseEntryUrl } from "./send.js";

export async function run({ chrome, document }) {
  const [form, address, token, remove, status] = ["settings", "entry-url", "token", "remove", "status"].map((id) =>
    document.getElementById(id),
  );
  // Read before any click: the permission must be asked while the click lasts.
  const saved = await chrome.storage.local.get(["entryUrl", "token"]);

  function showSaved() {
    token.value = "";
    token.placeholder = saved.token ? "A token is saved" : "";
  }
  address.value = saved.entryUrl ?? "";
  showSaved();

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const entryUrl = parseEntryUrl(address.value);
    if (!entryUrl) {
      status.textContent = "Enter the address for the extension, as \"Connections\" shows it";
      return;
    }
    // A token is never carried over to another address.
    const kept = entryUrl === saved.entryUrl ? saved.token : undefined;
    const value = token.value.trim() || kept;
    if (!value) {
      status.textContent = "Type the sending token of this address";
      return;
    }
    const origins = [originPattern(entryUrl)];
    if (!(await chrome.permissions.request({ origins }))) {
      status.textContent = "Access to the address was not granted: nothing was saved";
      return;
    }
    const old = saved.entryUrl && originPattern(saved.entryUrl);
    await chrome.storage.local.set({ entryUrl, token: value });
    if (old && old !== origins[0]) await chrome.permissions.remove({ origins: [old] });
    Object.assign(saved, { entryUrl, token: value });
    address.value = entryUrl;
    showSaved();
    status.textContent = "Saved";
  });

  remove.addEventListener("click", async () => {
    await chrome.storage.local.remove("token");
    delete saved.token;
    showSaved();
    status.textContent = "Token removed";
  });
}

if (globalThis.document) run({ chrome: globalThis.chrome, document: globalThis.document });

// Sends the address of a tab to POST /links of the entry, as scripts/send-link.sh
// does with no brief. Nothing is retried and nothing is logged.

const ANSWERS = {
  202: { kind: "sent", text: "Sent to LinkCast" },
  400: { kind: "rejected", text: "This address was not accepted" },
  401: { kind: "unauthorized", text: "The sending token was not accepted: check the settings" },
  429: { kind: "limit", text: "Daily limit reached, the link was not sent" },
  503: { kind: "unavailable", text: "LinkCast could not start the episode, try again" },
};

export const NO_ANSWER = {
  kind: "unknown",
  text: "No valid answer from LinkCast; the link may have been received",
};
const UNSUPPORTED = { kind: "unsupported", text: "Only http and https pages can be sent" };
const SETTINGS = { kind: "settings", text: "Set the address and the sending token in the settings" };
const ALREADY = { kind: "already", text: "Already sent since Chrome started" };

// The check of the entry on the url.
const PAGE_URL = /^https?:\/\/[^\s/]+\S*$/;

/** The entry address without a trailing slash, or null when it is not a bare https address. */
export function parseEntryUrl(text) {
  let url;
  try {
    url = new URL(text.trim());
  } catch {
    return null;
  }
  const bare = url.pathname === "/" && !url.search && !url.hash && !url.username && !url.password;
  return url.protocol === "https:" && bare ? url.origin : null;
}

/** The host permission of an entry address; a match pattern takes no port. */
export function originPattern(entry) {
  return `https://${new URL(entry).hostname}/*`;
}

export function createSender({ chrome, fetch, timeoutMs = 30000 }) {
  // One send per address at a time: a second click joins the first.
  const pending = new Map();

  async function settings() {
    const { entryUrl, token } = await chrome.storage.local.get(["entryUrl", "token"]);
    const entry = entryUrl ? parseEntryUrl(entryUrl) : null;
    if (!entry || !token) return null;
    const granted = await chrome.permissions.contains({ origins: [originPattern(entry)] });
    return granted ? { entry, token } : null;
  }

  async function post({ entry, token }, url) {
    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), timeoutMs);
    try {
      const response = await fetch(`${entry}/links`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ url, brief: "" }),
        redirect: "error",
        credentials: "omit",
        signal: abort.signal,
      });
      return ANSWERS[response.status] ?? NO_ANSWER;
    } finally {
      clearTimeout(timer);
    }
  }

  async function run(url, again) {
    if (typeof url !== "string" || !PAGE_URL.test(url)) return UNSUPPORTED;
    const configured = await settings();
    if (!configured) return SETTINGS;
    // The session storage is emptied when Chrome closes.
    const key = `accepted:${url}`;
    if (!again && (await chrome.storage.session.get(key))[key]) return ALREADY;
    const answer = await post(configured, url);
    if (answer.kind === "sent") await chrome.storage.session.set({ [key]: true });
    return answer;
  }

  return {
    send(url, { again = false } = {}) {
      if (!pending.has(url)) {
        const result = run(url, again)
          .catch(() => NO_ANSWER)
          .finally(() => pending.delete(url));
        pending.set(url, result);
      }
      return pending.get(url);
    },
  };
}

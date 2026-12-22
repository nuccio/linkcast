// Fakes of the chrome APIs, fetch and the DOM used by the extension tests.

export const ENTRY = "https://entry.example.test";
export const TOKEN = "test-token-value";
export const PAGE = "https://news.example.test/article?id=1#part";

function area(initial = {}) {
  const data = { ...initial };
  return {
    data,
    access: null,
    async get(keys) {
      return Object.fromEntries([keys].flat().filter((k) => k in data).map((k) => [k, data[k]]));
    },
    async set(values) {
      Object.assign(data, values);
    },
    async remove(keys) {
      for (const key of [keys].flat()) delete data[key];
    },
    async setAccessLevel({ accessLevel }) {
      this.access = accessLevel;
    },
  };
}

export function fakeChrome({ local = { entryUrl: ENTRY, token: TOKEN }, granted = true, tabUrl = PAGE } = {}) {
  const log = [];
  const chrome = {
    log,
    listeners: [],
    grant: granted,
    opened: 0,
    storage: { local: area(local), session: area() },
    permissions: {
      async contains(query) {
        log.push(["contains", query.origins]);
        return chrome.grant;
      },
      async request(query) {
        log.push(["request", query.origins]);
        return chrome.grant;
      },
      async remove(query) {
        log.push(["remove", query.origins]);
        return true;
      },
    },
    tabs: {
      async query() {
        return [{ url: tabUrl }];
      },
    },
    runtime: {
      onMessage: { addListener: (listener) => chrome.listeners.push(listener) },
      async sendMessage() {},
      openOptionsPage() {
        chrome.opened += 1;
      },
    },
  };
  return chrome;
}

/** A fetch that answers with `status`, or throws when `status` is an Error. */
export function fakeFetch(status = 202) {
  const calls = [];
  const fetch = async (url, options) => {
    calls.push({ url, options });
    if (status instanceof Error) throw status;
    return { status };
  };
  fetch.calls = calls;
  return fetch;
}

export function fakeDocument(ids) {
  const elements = Object.fromEntries(
    ids.map((id) => [
      id,
      {
        value: "",
        textContent: "",
        placeholder: "",
        hidden: false,
        listeners: {},
        addEventListener(name, listener) {
          this.listeners[name] = listener;
        },
      },
    ]),
  );
  return { elements, getElementById: (id) => elements[id] };
}

/** Records everything written to the console while `action` runs. */
export async function captureConsole(action) {
  const written = [];
  const names = ["log", "info", "warn", "error", "debug", "trace"];
  const originals = names.map((name) => console[name]);
  names.forEach((name) => (console[name] = (...args) => written.push(args.join(" "))));
  try {
    await action();
  } finally {
    names.forEach((name, i) => (console[name] = originals[i]));
  }
  return written;
}

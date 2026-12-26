// A small DOM, window and fetch for the script of "Connections".

export class Element {
  constructor(classes = "", { hidden = false, text = "", data = {}, children = [] } = {}) {
    this.classes = classes.split(" ").filter(Boolean);
    this.classList = {
      toggle: (name, on) => {
        this.classes = this.classes.filter((c) => c !== name);
        if (on) this.classes.push(name);
      },
    };
    this.hidden = hidden;
    this.disabled = false;
    this.textContent = text;
    this.dataset = data;
    this.children = children;
    this.listeners = {};
    this.attributes = {};
  }
  addEventListener(type, listener) {
    this.listeners[type] = listener;
  }
  setAttribute(name, value) {
    this.attributes[name] = value;
  }
  all() {
    return this.children.flatMap((child) => [child, ...child.all()]);
  }
  querySelectorAll(selector) {
    // One class (a textarea has the class of its tag), or several classes of one element.
    const wanted = selector.split(".").filter(Boolean);
    return this.all().filter((e) => wanted.every((c) => e.classes.includes(c)));
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] ?? null;
  }
  click() {
    return this.listeners.click?.();
  }
}

function value(kind, masked) {
  const parts = {
    shown: new Element("shown", { text: masked, data: { masked } }),
    copy: new Element("copy", { hidden: true }),
    regenerate: new Element("regenerate"),
    note: new Element("note masked"),
    fresh: new Element("note fresh", { hidden: true }),
    keep: new Element("keep"),
    danger: new Element("danger"),
    error: new Element("error", { hidden: true }),
  };
  parts.confirm = new Element("confirm", { hidden: true, children: [parts.keep, parts.danger] });
  const section = new Element("value", {
    data: { kind },
    children: [
      new Element("field", { children: [parts.shown, parts.copy, parts.regenerate] }),
      parts.note, parts.fresh, parts.confirm, parts.error,
    ],
  });
  return { section, parts };
}

export function fakePage({ start = false, prerendering = false, answers = [] } = {}) {
  const feed = value("feed", "https://feed.example.test/feed/******/feed.xml");
  const sending = value("sending", "******");
  const address = {
    shown: new Element("shown", { text: "https://entry.example.test", data: {} }),
    copy: new Element("copy"),
  };
  const plain = new Element("field", { children: [address.shown, address.copy] });
  const main = new Element("connections", {
    data: {
      ...(start ? { start: "/connections/start" } : {}),
      failedStart: "start failed",
      failed: "failed",
      changed: "changed",
    },
    children: [feed.section, sending.section, plain],
  });
  const documentListeners = {};
  const document = {
    prerendering,
    querySelector: (selector) => (selector === "main.connections" ? main : main.querySelector(selector)),
    querySelectorAll: (selector) => main.querySelectorAll(selector),
    addEventListener: (type, listener) => (documentListeners[type] = listener),
  };
  const windowListeners = {};
  const window = { addEventListener: (type, listener) => (windowListeners[type] = listener) };
  const requests = [];
  const copied = [];
  const fetch = async (url, options) => {
    requests.push([options.method, url]);
    const answer = answers.shift() ?? [503, {}];
    if (answer === "hang") return new Promise(() => {});
    if (typeof answer === "function") return answer();
    const [status, body] = answer;
    return { status, ok: status < 300, json: async () => body };
  };
  const navigator = { clipboard: { writeText: async (text) => copied.push(text) } };
  return {
    document, window, fetch, navigator, requests, copied, main,
    feed: feed.parts, sending: sending.parts, address,
    fire: (type) => (type === "prerenderingchange" ? documentListeners[type]?.() : windowListeners[type]?.()),
  };
}

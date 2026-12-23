// "Connections": the first sign-in, the regenerations and "Copy". A new value is
// written as text, shown once, and masked again when the page is left.
export function run({ document, window, fetch, navigator }) {
  const main = document.querySelector("main.connections");
  const sections = new Map();
  // Grows when the page is left: an answer of before is not written.
  let left = 0;

  function error(section, text) {
    const line = section.querySelector(".error");
    line.textContent = text;
    line.hidden = !text;
  }

  // Shows the value in clear, or the asterisks when there is none.
  function show(section, value) {
    const shown = section.querySelector(".shown");
    shown.textContent = value ?? shown.dataset.masked;
    section.querySelector(".copy").hidden = !value;
    section.querySelector(".regenerate").hidden = !!value;
    section.querySelector(".note.masked").hidden = !!value;
    section.querySelector(".note.fresh").hidden = !value;
  }

  async function post(url) {
    const response = await fetch(url, { method: "POST" });
    return { status: response.status, body: response.ok ? await response.json() : null };
  }

  for (const section of document.querySelectorAll(".value")) {
    sections.set(section.dataset.kind, section);
    const confirm = section.querySelector(".confirm");
    const danger = section.querySelector(".danger");
    section.querySelector(".regenerate").addEventListener("click", () => {
      error(section, "");
      confirm.hidden = !confirm.hidden;
    });
    section.querySelector(".keep").addEventListener("click", () => (confirm.hidden = true));
    danger.addEventListener("click", async () => {
      // One confirmation, one regeneration.
      if (danger.disabled) return;
      danger.disabled = true;
      const visit = left;
      let answer;
      try {
        answer = await post(`/connections/${section.dataset.kind}`);
      } catch {
        answer = { status: 0, body: null };
      }
      danger.disabled = false;
      if (visit !== left) return;
      confirm.hidden = true;
      if (answer.body) show(section, answer.body.value);
      else error(section, answer.status === 409 ? main.dataset.changed : main.dataset.failed);
    });
  }

  for (const field of document.querySelectorAll(".field")) {
    const copy = field.querySelector(".copy");
    copy.addEventListener("click", () => navigator.clipboard.writeText(field.querySelector(".shown").textContent));
  }

  async function start() {
    const visit = left;
    let answer;
    try {
      answer = await post(main.dataset.start);
    } catch {
      answer = { status: 0, body: null };
    }
    if (visit !== left) return;
    for (const [kind, section] of sections) {
      if (answer.body) show(section, answer.body[kind]);
      else {
        section.querySelector(".regenerate").hidden = false;
        // 409: the user exists already, made by another page.
        if (answer.status !== 409) error(section, main.dataset.failedStart);
      }
    }
  }

  window.addEventListener("pagehide", () => {
    left += 1;
    for (const section of sections.values()) {
      show(section, null);
      section.querySelector(".confirm").hidden = true;
      error(section, "");
    }
  });

  // A page that Chrome prepares in advance sends nothing until it is shown.
  if (main.dataset.start) {
    if (document.prerendering) document.addEventListener("prerenderingchange", start, { once: true });
    else start();
  }
}

if (globalThis.document) {
  run({ document: globalThis.document, window: globalThis.window, fetch: globalThis.fetch.bind(globalThis), navigator: globalThis.navigator });
}

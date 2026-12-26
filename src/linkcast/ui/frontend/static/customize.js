// "Customize": each part is saved or restored on its own. A refused or failed save
// leaves the text typed in its box.
export function run({ document, fetch }) {
  const main = document.querySelector("main.customize");
  const texts = main.dataset;

  for (const part of document.querySelectorAll(".part")) {
    const box = part.querySelector("textarea");
    const save = part.querySelector(".save");
    const restore = part.querySelector(".restore");
    const confirm = part.querySelector(".confirm");
    const danger = part.querySelector(".danger");
    const result = part.querySelector(".result");
    const url = `/customize/${part.dataset.name}`;
    // The text the page came with, not what the browser may have put back in the box.
    let saved = box.defaultValue;
    let busy = false;

    function say(text, failed = false) {
      result.textContent = text;
      result.hidden = !text;
      result.classList.toggle("failure", failed);
    }

    function update() {
      save.disabled = busy || box.value === saved;
      danger.disabled = busy;
    }

    function mark(customized) {
      part.classList.toggle("customized", customized);
      part.querySelector(".state").textContent = customized ? texts.customized : texts.default;
      restore.hidden = !customized;
    }

    // The answer of the POST: its status and body, null when there is none.
    async function post(address, body) {
      busy = true;
      update();
      say("");
      try {
        const response = await fetch(address, {
          method: "POST",
          ...(body && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
        });
        return { ok: response.ok, body: await response.json() };
      } catch {
        return { ok: false, body: null };
      } finally {
        busy = false;
      }
    }

    box.addEventListener("input", () => {
      say("");
      update();
    });
    save.addEventListener("click", async () => {
      if (save.disabled) return;
      confirm.hidden = true;
      const answer = await post(url, { text: box.value });
      if (answer.ok) {
        saved = answer.body.text;
        mark(true);
        say(texts.saved);
      } else {
        const reasons = { empty: texts.empty, too_long: texts.tooLong };
        say(reasons[answer.body?.error] ?? texts.failed, true);
      }
      update();
    });
    restore.addEventListener("click", () => {
      say("");
      confirm.hidden = !confirm.hidden;
    });
    part.querySelector(".keep").addEventListener("click", () => (confirm.hidden = true));
    danger.addEventListener("click", async () => {
      // One confirmation, one restore.
      if (danger.disabled) return;
      const answer = await post(`${url}/restore`);
      confirm.hidden = true;
      if (answer.ok) {
        saved = box.value = answer.body.text;
        mark(false);
        say(texts.restored);
      } else {
        say(texts.failedRestore, true);
      }
      update();
    });
    update();
  }
}

if (globalThis.document) {
  run({ document: globalThis.document, fetch: globalThis.fetch.bind(globalThis) });
}

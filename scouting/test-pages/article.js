// Builds an article page from data/NN.json with JavaScript, so that the downloaded HTML
// holds no article text. Text is inserted with textContent only, never as HTML.
"use strict";

const LinkCastTestPage = (() => {
  const base = new URL(".", document.currentScript.src);

  const validId = (id) => /^\d{2}$/.test(id || "");

  async function load(id) {
    if (!validId(id)) throw new Error("the id must be two digits, such as 01");
    const response = await fetch(new URL(`data/${id}.json`, base));
    if (!response.ok) throw new Error(`data/${id}.json: HTTP ${response.status}`);
    return response.json();
  }

  function element(tag, text) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    return node;
  }

  function fail(container, error) {
    container.replaceChildren(element("p", `Test page error: ${error.message}`));
  }

  // The whole article, inserted after delayMs milliseconds.
  async function render(id, delayMs) {
    const container = document.getElementById("article");
    try {
      const article = await load(id);
      await new Promise((resolve) => setTimeout(resolve, delayMs));
      document.title = article.title || "Article";
      const byline = [article.author, article.date].filter(Boolean).join(" · ");
      const nodes = [element("h1", article.title)];
      if (byline) nodes.push(element("p", byline));
      for (const paragraph of article.paragraphs) nodes.push(element("p", paragraph));
      container.replaceChildren(...nodes);
    } catch (error) {
      fail(container, error);
    }
  }

  // The paragraphs after the ones already in the HTML of a preview page.
  async function appendRest(id) {
    const container = document.getElementById("article");
    try {
      const article = await load(id);
      const shown = Number(container.dataset.shown || 0);
      for (const paragraph of article.paragraphs.slice(shown)) {
        container.append(element("p", paragraph));
      }
    } catch (error) {
      fail(container, error);
    }
  }

  // The list of articles on index.html.
  async function list() {
    const container = document.getElementById("list");
    try {
      const response = await fetch(new URL("data/index.json", base));
      if (!response.ok) throw new Error(`data/index.json: HTTP ${response.status}`);
      for (const item of await response.json()) {
        const id = String(item.number).padStart(2, "0");
        const row = element("li", `${id} ${item.title} (${item.words} words): `);
        for (const [label, href] of [
          ["JavaScript", `article.html?id=${id}`],
          ["delayed 5 s", `article.html?id=${id}&delay=5000`],
          ["static preview", `data/preview-${id}.html`],
        ]) {
          const link = element("a", label);
          link.href = href;
          row.append(link, " ");
        }
        container.append(row);
      }
    } catch (error) {
      fail(container, error);
    }
  }

  return { render, appendRest, list };
})();

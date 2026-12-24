// The tuner, the list and the player of linkcast.it (#291).

const all = (selector, root = document) => [...root.querySelectorAll(selector)];

// The tuner: one podcast at a time.
const stations = all("[data-station]");
for (const station of stations) {
  station.addEventListener("click", () => {
    const { station: chosen } = station.dataset;
    for (const other of stations) other.setAttribute("aria-pressed", String(other === station));
    for (const panel of all("[data-panel]")) panel.classList.toggle("is-on", panel.dataset.panel === chosen);
    document.querySelector(".needle").style.setProperty("--station", chosen);
  });
}

// The list: a second click on a choice takes it back.
const tally = document.querySelector(".tally");
for (const row of all(".row")) {
  const choices = all("[data-choice]", row);
  for (const choice of choices) {
    choice.addEventListener("click", () => {
      const taken = choice.getAttribute("aria-pressed") !== "true";
      for (const other of choices) {
        const on = other === choice && taken;
        other.setAttribute("aria-pressed", String(on));
        row.classList.toggle(`is-${other.dataset.choice}`, on);
      }
      const kept = all(".row.is-keep").length;
      tally.textContent = kept ? tally.dataset.some.replace("{count}", kept) : tally.dataset.none;
    });
  }
}

// The player: it opens at the first play, and the file loads only then.
const player = document.querySelector("[data-player]");
const audio = player.querySelector("audio");
for (const button of all("[data-play]")) {
  button.addEventListener("click", () => {
    player.classList.add("is-open");
    if (audio.paused) audio.play().catch(() => {}); // The controls show the error.
    else audio.pause();
  });
}
for (const event of ["play", "pause", "ended"]) {
  audio.addEventListener(event, () => document.body.classList.toggle("is-playing", !audio.paused));
}

// The delete confirmation and the player of each row. One episode plays at a time.
"use strict";

function clock(seconds) {
  const whole = Math.floor(seconds);
  return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
}

for (const row of document.querySelectorAll("li")) {
  const trash = row.querySelector(".trash");
  const confirm = row.querySelector(".confirm");
  if (trash) {
    const show = (open) => {
      confirm.hidden = !open;
      trash.setAttribute("aria-expanded", String(open));
    };
    trash.addEventListener("click", () => show(confirm.hidden));
    row.querySelector(".keep").addEventListener("click", () => show(false));
  }

  const play = row.querySelector(".play");
  if (!play) continue;
  const player = row.querySelector(".player");
  const audio = row.querySelector("audio");
  const bar = player.querySelector("input");
  const position = player.querySelector(".position");

  play.addEventListener("click", () => {
    player.hidden = false;
    row.classList.add("open");
    play.setAttribute("aria-expanded", "true");
    if (audio.paused) audio.play(); else audio.pause();
  });
  audio.addEventListener("play", () => {
    for (const other of document.querySelectorAll("audio")) {
      if (other !== audio) other.pause();
    }
    row.classList.add("playing");
  });
  audio.addEventListener("pause", () => row.classList.remove("playing"));
  audio.addEventListener("loadedmetadata", () => {
    if (Number.isFinite(audio.duration)) {
      bar.max = Math.floor(audio.duration);
      player.querySelector(".total").textContent = clock(audio.duration);
    }
  });
  audio.addEventListener("timeupdate", () => {
    bar.value = Math.floor(audio.currentTime);
    position.textContent = clock(audio.currentTime);
  });
  bar.addEventListener("input", () => {
    audio.currentTime = Number(bar.value);
    position.textContent = clock(bar.value);
  });
}

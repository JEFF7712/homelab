// One 3D room shared by both modes. Live and rehearsal take turns feeding it
// frames; whichever mode is active calls draw().
import { createRoom } from "/room.js";

const veil = document.querySelector("#veil");
const step = veil?.querySelector("span");
export const room = createRoom({
  progress: (text) => step && (step.textContent = text),
});
room.then(
  () => document.body.classList.add("ready"),
  (error) => {
    if (step) step.textContent = "3D unavailable · " + error.message;
    veil?.classList.add("failed");
  },
);
export const mode = () => document.body.dataset.mode;

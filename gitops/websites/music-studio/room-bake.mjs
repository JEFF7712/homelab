// Bakes one effect-language show for the room player on a worker thread,
// writing frames into a shared buffer and reporting progress so playback can
// start long before the bake finishes.
import { parentPort, workerData } from "node:worker_threads";
import { createShow } from "./fx-show.js";

const { program, timeline, bars, fps, shared } = workerData;
try {
  const show = createShow(program, timeline, {
    bars,
    fps,
    frames: new Uint8Array(shared),
    progress: (done) => parentPort.postMessage({ done }),
  });
  const { frames, frame, ...meta } = show;
  parentPort.postMessage({ done: meta.stats.frames, meta });
} catch (error) {
  parentPort.postMessage({ error: error.message });
}

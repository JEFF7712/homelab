// Bakes effect-language shows off the page's main thread. The server gives
// this script its own policy allowing the compiler's generated module; the
// page itself keeps a policy without eval.
import { createShow } from "./fx-show.js";

onmessage = ({ data: { id, program, timeline, bars } }) => {
  try {
    const show = createShow(program, timeline, { bars });
    const { frames, frame, ...meta } = show;
    postMessage({ id, meta, frames }, [frames.buffer]);
  } catch (error) {
    postMessage({ id, error: error.message });
  }
};

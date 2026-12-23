// Footprints of the bare shell. The furnishings bring theirs in the room pack.
export function obstacles(scan) {
  const blocks = [];
  for (const [name, [vertices]] of Object.entries(scan)) {
    if (!/^(Wall|Door|Window)/.test(name)) continue;
    const range = (k, pick) => pick(...vertices.map((p) => p[k]));
    const at = (pick) => ({
      x: range(0, pick),
      y: range(1, pick),
      z: range(2, pick),
    });
    blocks.push({ min: at(Math.min), max: at(Math.max), radius: 0 });
  }
  return blocks;
}

export function move(pos, blocks, dx, dz) {
  // Sweep in short steps and slide along the free axis at walls.
  const steps = Math.ceil(Math.hypot(dx, dz) / 0.05);
  function clear(x, z) {
    return !blocks.some(({ min, max, radius }) => {
      const sx = radius
        ? x - (min.x + max.x) / 2
        : Math.max(min.x - x, 0, x - max.x);
      const sz = radius
        ? z - (min.z + max.z) / 2
        : Math.max(min.z - z, 0, z - max.z);
      return sx * sx + sz * sz < (0.19 + radius) ** 2;
    });
  }
  for (let i = 0; i < steps; i++) {
    if (clear(pos.x + dx / steps, pos.z)) pos.x += dx / steps;
    if (clear(pos.x, pos.z + dz / steps)) pos.z += dz / steps;
  }
}

export function installWalk(blocks, camera, orbit, ceiling, canvas) {
  const button = document.querySelector("#walk"),
    stick = document.querySelector("#stick"),
    hint = document.querySelector("footer"),
    defaultHint = hint.textContent;
  const keys = new Set();
  const saved = camera.position.clone();
  let previous,
    yaw,
    pitch,
    side = 0,
    forward = 0;
  function reset() {
    keys.clear();
    side = forward = 0;
    stick.firstElementChild.style.transform = "";
  }
  function leave() {
    if (!previous) return;
    reset();
    if (document.pointerLockElement === canvas) document.exitPointerLock();
    button.classList.remove("active");
    button.setAttribute("aria-pressed", "false");
    stick.hidden = true;
    hint.textContent = defaultHint;
    hint.classList.remove("walking");
    orbit.enabled = true;
    camera.position.copy(saved);
    orbit.update();
    ceiling.visible = camera.position.y < 2.51;
    previous.classList.add("active");
    previous = null;
  }
  function orient() {
    camera.rotation.set(pitch, yaw, 0, "YXZ");
  }
  button.onclick = () => {
    if (previous) return leave();
    previous = document.querySelector("nav .active");
    previous.classList.remove("active");
    saved.copy(camera.position);
    orbit.enabled = false;
    ceiling.visible = true;
    camera.position.set(-0.55, 1.64, 0.41);
    yaw = 1.55;
    pitch = 0;
    orient();
    button.classList.add("active");
    button.setAttribute("aria-pressed", "true");
    hint.classList.add("walking");
    // Space belongs to the player now, not to this button.
    button.blur();
    stick.hidden = !touch.matches;
    describe();
    look();
  };
  // With the pointer locked, moving the mouse looks around. Where locking is
  // missing or refused, dragging still works.
  const touch = matchMedia("(pointer: coarse)");
  const looking = () => document.pointerLockElement === canvas;
  function describe() {
    hint.textContent = touch.matches
      ? "Stick to move · Drag to look"
      : looking()
        ? "WASD to move · Mouse to look · F for full screen · Esc to free the mouse"
        : "Click the room to look around · WASD to move · Esc to exit";
    canvas.parentElement.classList.toggle("looking", looking());
  }
  async function look() {
    if (touch.matches || looking()) return;
    try {
      await canvas.requestPointerLock?.();
    } catch {
      // Browsers refuse for a moment after Esc. The next click asks again.
    }
  }
  function turn(dx, dy, sensitivity) {
    yaw -= dx * sensitivity;
    pitch = Math.max(-1.53, Math.min(1.53, pitch - dy * sensitivity));
    orient();
  }
  document.addEventListener("pointerlockchange", () => {
    if (!previous) return canvas.parentElement.classList.remove("looking");
    if (!looking()) reset();
    describe();
  });
  document.addEventListener("mousemove", (e) => {
    if (!previous || !looking()) return;
    // Some browsers report one huge jump as the lock takes hold.
    if (Math.abs(e.movementX) > 400 || Math.abs(e.movementY) > 400) return;
    turn(e.movementX, e.movementY, 0.0021);
  });
  canvas.addEventListener("click", (e) => {
    if (previous && e.pointerType !== "touch") look();
  });
  window.addEventListener("keydown", (e) => {
    if (!previous) return;
    if (e.key === "Escape") return leave();
    if (
      e.ctrlKey ||
      e.altKey ||
      e.metaKey ||
      e.target.closest("input,select,textarea,[contenteditable]")
    )
      return;
    const key = e.key.toLowerCase();
    if (
      ![
        "w",
        "a",
        "s",
        "d",
        "arrowup",
        "arrowleft",
        "arrowdown",
        "arrowright",
      ].includes(key)
    )
      return;
    e.preventDefault();
    keys.add(key);
  });
  window.addEventListener("keyup", (e) => keys.delete(e.key.toLowerCase()));
  window.addEventListener("blur", reset);
  document.addEventListener("visibilitychange", reset);

  // Separate captures let one thumb steer while the other pans.
  function drag(element, update, end) {
    let id = null,
      x,
      y;
    element.addEventListener("pointerdown", (e) => {
      if (!previous || id !== null || e.button !== 0) return;
      if (document.pointerLockElement) return;
      element.setPointerCapture(e.pointerId);
      id = e.pointerId;
      x = e.clientX;
      y = e.clientY;
      update(e, 0, 0);
    });
    element.addEventListener("pointermove", (e) => {
      if (!previous || e.pointerId !== id) return;
      update(e, e.clientX - x, e.clientY - y);
      x = e.clientX;
      y = e.clientY;
    });
    element.addEventListener("lostpointercapture", (e) => {
      if (e.pointerId !== id) return;
      id = null;
      end?.();
    });
  }
  drag(canvas, (_, dx, dy) => {
    turn(dx, dy, (camera.fov * Math.PI) / 180 / canvas.clientHeight);
  });
  drag(
    stick,
    (e) => {
      const r = stick.getBoundingClientRect();
      const x = e.clientX - r.left - r.width / 2,
        y = e.clientY - r.top - r.height / 2;
      const limit = Math.max(30, Math.hypot(x, y));
      side = x / limit;
      forward = -y / limit;
      stick.firstElementChild.style.transform = `translate(${side * 30}px,${-forward * 30}px)`;
    },
    () => {
      side = forward = 0;
      stick.firstElementChild.style.transform = "";
    },
  );
  const down = (a, b) => Number(keys.has(a) || keys.has(b));
  function tick(seconds) {
    if (!previous) return;
    const x = side + down("d", "arrowright") - down("a", "arrowleft"),
      f = forward + down("w", "arrowup") - down("s", "arrowdown");
    if (!x && !f) return;
    const stride =
      (1.45 * Math.min(0.1, seconds)) / Math.max(1, Math.hypot(x, f));
    const sin = Math.sin(yaw),
      cos = Math.cos(yaw);
    move(
      camera.position,
      blocks,
      (x * cos - f * sin) * stride,
      (-x * sin - f * cos) * stride,
    );
  }
  return { leave, tick };
}

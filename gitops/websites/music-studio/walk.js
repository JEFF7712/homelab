// Freeze the room footprint before adding LED sprites and other light effects.
export function obstacles(scene) {
  scene.updateMatrixWorld(true);
  const blocks = [];
  for (const mesh of scene.children) {
    if (!mesh.isMesh) continue;
    const g = mesh.geometry;
    if (!g.boundingBox) g.computeBoundingBox();
    const { min, max } = g.boundingBox.clone().applyMatrix4(mesh.matrixWorld);
    if (max.y < 0.08 || min.y > 1.8) continue;
    const radius = g.type === "CylinderGeometry" ? g.parameters.radiusTop : 0;
    blocks.push({ min, max, radius });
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

export function installWalk(scene, camera, orbit, ceiling, canvas) {
  const blocks = obstacles(scene);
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
    hint.textContent = matchMedia("(pointer: coarse)").matches
      ? "Stick to move · Drag to look"
      : "WASD / arrows to move · Drag to look · Esc to exit";
    stick.hidden = false;
  };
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
    const sensitivity = (camera.fov * Math.PI) / 180 / canvas.clientHeight;
    yaw -= dx * sensitivity;
    pitch = Math.max(-1.53, Math.min(1.53, pitch - dy * sensitivity));
    orient();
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

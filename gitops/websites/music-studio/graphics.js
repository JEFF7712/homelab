// Shared by Live and Rehearse. Only the selector controls rendering quality.
export function graphics(select, browser = window) {
  const key = "music-studio.graphics";
  select.value = "high";
  try {
    if (browser.localStorage.getItem(key) === "low") select.value = "low";
  } catch {
    // Storage can be unavailable in private browsing.
  }
  select.addEventListener("change", () => {
    try {
      browser.localStorage.setItem(key, select.value);
    } catch {
      // The selection still applies to this page.
    }
  });
  return {
    get high() {
      return select.value === "high";
    },
    pixelRatio(width, height, nativeRatio) {
      const pixels = this.high ? 2300000 : 960000;
      return Math.min(nativeRatio, Math.sqrt(pixels / (width * height)));
    },
  };
}

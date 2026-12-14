// The room's light fixtures, in score order. This is the one description of
// the installation: Studio's 3D room, the effect language, the room player
// and the agent tools all read it. Positions are metres in the Studio scan
// frame (+x lounge to kitchen, +y up, +z windows and dining toward the couch
// bars and counter); each path runs in pixel order. Couch pitch and mounting
// height are estimates.
//
// Bars stand in eight slots, numbered right to left as seen from the room.
// A layout with fewer bars uses the middle slots; the room player renders the
// bars wired in room-layout.json, Studio always shows all eight.
export const INSTALLATION = {
  fixtures: [
    {
      id: "left",
      name: "Window L",
      group: "windows",
      pixels: 51,
      path: [
        [-4.55, 2.23, -2.164],
        [-3.71, 2.23, -2.164],
      ],
    },
    {
      id: "right",
      name: "Window R",
      group: "windows",
      pixels: 52,
      path: [
        [-2.87, 2.23, -2.164],
        [-1.99, 2.23, -2.164],
      ],
    },
    ...[-2.78, -3.04, -3.3, -3.56, -3.82, -4.08, -4.34, -4.6].map((x, slot) => ({
      id: "bar" + slot,
      group: "bars",
      slot,
      pixels: 60,
      path: [
        [x, 1.2383, 1.63],
        [x, 2.2217, 1.63],
      ],
    })),
    {
      id: "dining",
      name: "Dining",
      group: "dining",
      pixels: 119,
      path: [
        [-1.2458, 2.2862, -2.164],
        [0.7964, 2.2862, -2.164],
      ],
    },
    {
      id: "counter",
      name: "Counter",
      group: "counter",
      pixels: 179,
      path: [
        [1.46, 1.091, 1.106],
        [-0.49, 1.091, 1.106],
        [-0.55, 1.091, 1.17],
        [-0.55, 1.091, 2.07],
      ],
    },
  ],
};

export const BAR_SLOTS = INSTALLATION.fixtures.filter((f) => f.group === "bars").length;

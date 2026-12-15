# Party, dance, EDM and club pop

For records built to dance to: house, EDM, electropop, club pop, disco.
Example: `shows/we-found-love.fx`.

- **The whole room dances.** The kick moves everything in the drops: a
  whole-room punch on every beat, alternating colours by bar. Four-on-the-
  floor kicks follow the beat grid (`ph * seconds per beat`) or
  `kick_groove`; raw `kick` misses the first kicks after a drop and picks up
  synth stabs.
- **Drops are the show,** placed on the arrival (the bass or kick coming
  in), not the section start. Every drop gets the same set-up so the room learns
  it: drain the room toward black over the build (multiply the build's layers
  by `1 - 0.8 * cp`), `buildup` on the beat or clap, light climbing the bars
  faster and faster, then half a beat of black (`BLACK`, `blend: "replace"`).
  The drop opens with white flashes on every kick for one or two bars
  (`exp(-9 * seconds since the beat)`, gated by `step(cb, beats)`), a burst
  from the bars and a `pass` sweep, then settles into the pump. Drops are the
  brightest sections after the last chorus.
- **Motion:** blocks and whole fixtures, not fine lines. `scatter`, `chase`,
  `cascade` across the bars, short decays (6 to 14). Strobe speed follows the
  song: slow and partial in builds, every kick at drops.
- **Claps and snares** on every beat or on 2 and 4 strobe a fixture group in
  blocks; use `snare_groove`, or the grid when the clap never moves.
- **Breaks:** `drum_break` and the bars before a drop are where darkness goes;
  `fill` is a cue for a quick run across the bars.
- **Breakdowns** drop to the voice and one dim colour, so the next build has
  somewhere to climb from.

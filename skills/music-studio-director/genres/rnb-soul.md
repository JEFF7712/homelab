# R&B, soul, funk and ballads

For R&B, neo soul, alternative R&B, funk and slow songs. Examples:
`shows/nights.fx`, `shows/redbone.fx`.

- **The voice leads.** `contour` with the singer's full range in the section,
  brighter than any drum gesture; melismas should read as shapes travelling
  across the bars.
- **Smooth motion, soft hits.** Decays of 2 to 4, fades between sections
  (`fade` on clips), trails on melodic parts (`trail(..., 0, 0.85)`). Kicks are
  a low glow on the floor fixtures, not punches; snares a soft swell on one
  group.
- **Instruments as lines.** Guitar, keys and bass drawn at their pitch along
  the rails with trails, so riffs and walking bass are visible as melodies.
  The groove's pocket (`kick_groove`, `snare_groove`) is gentle pulse, not
  strobe.
- **Strobes and whole-room flashes are wrong here,** except for one marked
  moment (a beat switch, a final chorus).
- **Space.** Sparse sections stay sparse and dim; let a single fixture group
  carry a verse. `drum_break` is a breath: drop to the voice alone.
- **Texture changes by section** (a slow sweep, ripples, a turning beam,
  stars) carry variety instead of faster motion.

# Hip hop, trap and rap

For hip hop, trap, pop rap, drill and boom bap. Examples:
`shows/flashing-lights.fx`, `shows/stargazing.fx`.

- **Drums hit hard, bass has weight.** Kicks punch the floor fixtures
  (counter, dining) with fast decays; the snare or clap is the loudest single
  gesture, a flash with a white core. Drive it from `snare_groove`, which
  keeps only backbeat hits that fit the section's pattern (2 and 4, or 3 and 7
  where the tracker counts half-time bars as eight beats). Raw `snare` fires
  on hats and vocal consonants.
- **The 808 is a sustained glow,** not a hit: swelling with `env("bass")`,
  sitting at its pitch (`bass.pitch`, its own range from the Instrumentation
  line) along a long fixture.
- **Hats are small.** Sparkles on one group, never the whole room; trap rolls
  show as `hat_groove` density.
- **Rap stays in a narrow range.** Pass `contour` a tight lo and hi (often
  five to eight semitones) or the line is flat; sung hooks get the wider range.
- **Lyrics carry moments.** A title line or a repeated phrase can fire its own
  gesture (`lyric` events, `count("lyric")` for which line).
- **Beat switches** are the big moment, on the arrival of the new beat (the
  drums coming in), not where the old part stops: a full black beat, then a new palette,
  a new rig and a sweep through the room. Never ease into them.
- **Breaks:** `kick_missing` and `snare_missing` before a section change are
  tension; cut a fixture group to black there. `fill` can run a cascade
  across the bars.

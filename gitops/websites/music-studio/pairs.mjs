// Offline only. Write to a temporary file before replacing shows.json.
import shows from "./shows.json" with { type: "json" };
import stateside from "./stateside.json" with { type: "json" };
import { prepare, generate, review } from "./director.mjs";

shows.pairs = {};
for (const [id, data] of Object.entries({
  stateside,
  reminder: shows.reminder.timeline,
})) {
  const title = shows.layered[id].title;
  const input = prepare(data, title);
  const { default: doc } = await import("./" + id + ".ir.json", {
    with: { type: "json" },
  });
  const enriched = prepare(data, title, doc);
  const seed = 7712;
  const pair = { seed };
  for (const [variant, candidate] of Object.entries({
    grid: input,
    context: enriched,
  })) {
    const result = await generate(candidate, "", fetch, seed);
    const issues = review(result);
    if (issues.length) throw Error(issues.join(" "));
    console.error(id, variant, result.score.concept);
    pair[variant] = result.score;
  }
  shows.pairs[id] = pair;
}
console.log(JSON.stringify(shows, null, 2));

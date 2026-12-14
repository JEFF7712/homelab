import assert from "node:assert/strict";
import { test } from "node:test";
import {
  candidates,
  nearest,
  timelineDigest,
  emptyReview,
  validReview,
  exportReview,
} from "./moments.js";
import timeline from "./stateside.json" with { type: "json" };

test("every drop and section change of Stateside is a candidate, in time order", () => {
  const list = candidates(timeline);
  for (let i = 1; i < list.length; i++)
    assert.ok(list[i].time > list[i - 1].time);
  for (const d of timeline.drops)
    assert.ok(
      list.some(
        (c) => Math.abs(c.time - d.time) < 0.61 && c.sources.includes("drop"),
      ),
    );
  assert.ok(list.some((c) => c.sources.includes("stem")));
});

test("a review only restores onto the timeline it was made for", async () => {
  const digest = await timelineDigest(timeline);
  const review = emptyReview("Stateside", digest, timeline);
  assert.ok(validReview(review, digest));
  assert.ok(!validReview(review, "0".repeat(64)));
  const list = candidates(timeline);
  review.verdicts[list[0].id] = "accept";
  const saved = exportReview(review, list);
  assert.equal(saved.candidates[0].verdict, "accept");
  assert.equal(saved.candidates[1].verdict, null);
});

test("a key press picks the candidate just passed, else the next within a second", () => {
  const list = [{ time: 10 }, { time: 20 }];
  assert.equal(nearest(list, 12).time, 10);
  assert.equal(nearest(list, 19.5).time, 20);
  assert.equal(nearest(list, 16), null);
});

import { createHash } from "node:crypto";

// Binds an annotation to this analysis fixture, independently of its file path.
// This is not an audio fingerprint.
export function timelineId(timeline) {
  return createHash("sha256").update(JSON.stringify(timeline)).digest("hex");
}

export function interpretation(doc, timeline, title) {
  if (
    doc?.version !== 1 ||
    doc.scope !== "track" ||
    !doc.method?.trim() ||
    !/^\d{4}-\d{2}-\d{2}$/.test(doc.reviewed) ||
    doc.title !== title ||
    doc.timelineSha256 !== timelineId(timeline)
  )
    throw Error("MusicIR version, title or timeline mismatch");
  if (!Array.isArray(doc.claims) || !doc.claims.length || doc.claims.length > 8)
    throw Error("Expected 1–8 interpretation claims");
  return doc.claims.map(({ kind, reading, source, author }) => {
    if (
      !["narrative", "expressed", "listener", "atmosphere", "tension"].includes(
        kind,
      ) ||
      typeof reading !== "string" ||
      !reading.trim() ||
      reading.length > 240 ||
      typeof author !== "string" ||
      !author.trim() ||
      author.length > 80 ||
      typeof source !== "string" ||
      new URL(source).protocol !== "https:"
    )
      throw Error("Invalid interpretation claim");
    return { kind, reading, author };
  });
}

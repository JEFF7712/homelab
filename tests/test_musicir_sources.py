"""Offline checks for scripts.musicir.sources: parsing public metadata and
refusing candidates that are not the analysed recording."""

import json
import unittest
from pathlib import Path

from scripts.musicir import sources

SONG = {
    "artist": "Kanye West, Dwele",
    "title": "Flashing Lights",
    "album": "Graduation",
    "duration": 238,
}


class TestMatching(unittest.TestCase):
    def test_normalize_drops_features_punctuation_and_accents(self) -> None:
        self.assertEqual(
            sources.normalize("Flashing Lights (feat. Dwele)"), "flashing lights"
        )
        self.assertEqual(sources.normalize("Beyoncé – Déjà Vu!"), "beyonce deja vu")

    def test_lrclib_needs_synced_lyrics_title_artist_and_duration(self) -> None:
        good = {
            "id": 1,
            "trackName": "Flashing Lights",
            "artistName": "Kanye West",
            "duration": 237.0,
            "syncedLyrics": "[00:22.36] Flashing lights",
        }
        other_edit = {**good, "id": 2, "duration": 213.0}
        unsynced = {**good, "id": 3, "syncedLyrics": None}
        cover = {**good, "id": 4, "artistName": "Lorde"}
        self.assertEqual(
            sources.pick_lrclib([other_edit, unsynced, cover, good], SONG)["id"], 1
        )
        self.assertIsNone(sources.pick_lrclib([other_edit, unsynced, cover], SONG))

    def test_recording_must_be_within_three_seconds(self) -> None:
        live = {"id": "live", "length": 184000}
        album = {"id": "album", "length": 238000}
        self.assertEqual(sources.pick_recording([live, album], SONG)["id"], "album")
        self.assertIsNone(sources.pick_recording([live], SONG))

    def test_genius_hit_needs_title_and_a_credited_artist(self) -> None:
        cover = {
            "result": {
                "title": "Flashing Lights",
                "primary_artist": {"name": "BADBADNOTGOOD"},
                "artist_names": "BADBADNOTGOOD",
            }
        }
        real = {
            "result": {
                "id": 9,
                "title": "Flashing Lights",
                "primary_artist": {"name": "Kanye West"},
                "artist_names": "Kanye West (Ft. Dwele)",
            }
        }
        self.assertEqual(sources.pick_genius([cover, real], SONG)["id"], 9)

    def test_wikipedia_takes_the_song_article_not_the_album(self) -> None:
        results = [{"title": "Graduation (album)"}, {"title": "Flashing Lights"}]
        self.assertEqual(sources.pick_wikipedia(results, SONG), "Flashing Lights")
        disambiguated = [{"title": "Nights (Frank Ocean song)"}]
        self.assertEqual(
            sources.pick_wikipedia(
                disambiguated, {"artist": "Frank Ocean", "title": "Nights"}
            ),
            "Nights (Frank Ocean song)",
        )


class TestParsing(unittest.TestCase):
    def test_lrc_lines_in_time_order(self) -> None:
        text = "[00:42.38] She don't believe in shooting stars\n[00:22.36] Flashing lights\n[01:02.00]\nnoise"
        self.assertEqual(
            sources.parse_lrc(text),
            [
                {"t": 22.36, "line": "Flashing lights"},
                {"t": 42.38, "line": "She don't believe in shooting stars"},
                {"t": 62.0, "line": ""},
            ],
        )

    def test_musicbrainz_keeps_what_this_recording_samples(self) -> None:
        recording = {
            "id": "rec",
            "relations": [
                {
                    "type": "instrument",
                    "artist": {"name": "Gloria Justen"},
                    "attributes": ["violin"],
                },
                {
                    "type": "samples material",
                    "direction": "forward",
                    "recording": {
                        "title": "Someday",
                        "artist-credit": [{"name": "Shirley Ann Lee"}],
                    },
                },
                {
                    "type": "samples material",
                    "direction": "backward",
                    "recording": {"title": "Later Song", "artist-credit": []},
                },
                {
                    "type": "performance",
                    "work": {
                        "relations": [{"type": "composer", "artist": {"name": "Ye"}}]
                    },
                },
            ],
            "genres": [{"name": "hip hop"}],
        }
        facts = sources.mb_facts(recording)
        self.assertEqual(
            facts["credits"],
            [{"role": "instrument", "name": "Gloria Justen", "attributes": ["violin"]}],
        )
        self.assertEqual([s["title"] for s in facts["samples"]], ["Someday"])
        self.assertEqual(facts["writers"], ["Ye"])

    def test_genius_keeps_borrowings_and_endorsed_annotations(self) -> None:
        song = {
            "id": 1,
            "description": {"plain": "About the song."},
            "song_relationships": [
                {
                    "relationship_type": "samples",
                    "songs": [{"full_title": "Someday by Shirley Ann Lee"}],
                },
                {
                    "relationship_type": "sampled_in",
                    "songs": [{"full_title": "Later by Someone"}],
                },
            ],
        }
        referents = [
            {
                "fragment": "Flashing lights",
                "annotations": [{"verified": True, "body": {"plain": "Fame."}}],
            },
            {
                "fragment": "Unvetted",
                "annotations": [{"votes_total": 0, "body": {"plain": "Guess."}}],
            },
        ]
        facts = sources.genius_facts(song, referents)
        self.assertEqual([r["type"] for r in facts["relationships"]], ["samples"])
        self.assertEqual(
            facts["annotations"], [{"fragment": "Flashing lights", "note": "Fame."}]
        )

    def test_discogs_release_credits_apply_by_track_scope(self) -> None:
        self.assertEqual(sources.track_numbers("1 to 3, 9"), {"1", "2", "3", "9"})
        release = {
            "id": 7,
            "tracklist": [
                {
                    "position": "9",
                    "title": "Flashing Lights",
                    "extraartists": [{"role": "Featuring", "name": "Dwele"}],
                }
            ],
            "extraartists": [
                {"role": "Strings", "name": "Larry Gold (2)", "tracks": "5 to 9"},
                {"role": "Scratches", "name": "A-Trak", "tracks": "2"},
            ],
            "styles": ["Pop Rap"],
        }
        facts = sources.discogs_facts(release, SONG)
        self.assertEqual(
            facts["credits"],
            [
                {"role": "Featuring", "name": "Dwele"},
                {"role": "Strings", "name": "Larry Gold"},
            ],
        )

    def test_wikipedia_sections_keep_lead_and_music_sections(self) -> None:
        extract = "Lead text.\n\n== Background ==\nWhy.\n\n== Track listing ==\n1. A\n\n== Composition and lyrics ==\nStrings."
        self.assertEqual(
            sources.wiki_sections(extract),
            {
                "summary": "Lead text.",
                "Background": "Why.",
                "Composition and lyrics": "Strings.",
            },
        )


class TestCorpus(unittest.TestCase):
    def test_corpus_entries_are_complete(self) -> None:
        corpus = json.loads(
            (Path(sources.__file__).with_name("corpus.json")).read_text()
        )
        self.assertEqual(len(corpus), 13)
        # Data files are named by title slug; two recordings sharing one
        # would overwrite each other.
        slugs = ["-".join(sources.normalize(song["title"]).split()) for song in corpus]
        self.assertEqual(len(set(slugs)), len(slugs))
        for song in corpus:
            for field in ("artist", "title", "album", "duration", "path"):
                self.assertTrue(song[field], (song["title"], field))


if __name__ == "__main__":
    unittest.main()

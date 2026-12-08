import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from caption_core import defaults, group_words, validate_project, render_overlay, layout_schedule, srt, upgrade_style, LEGACY_DEFAULT_STYLES


def fixture():
    words = [{"id": f"w{i}", "text": text, "start": start, "end": end, "probability": .9}
             for i, (text, start, end) in enumerate([
                 ("Привет,", .1, .6), ("это", .7, .9), ("проверка.", 1., 1.5),
                 ("После", 2.4, 2.8), ("паузы.", 2.9, 3.5)])]
    project = {"version": 1, "media": {"width": 360, "height": 640, "duration": 4, "fps": 30},
               "source_words": words, **defaults()}
    project["phrases"] = group_words(words, project["media"], project["style"], project["rules"])
    return project


class CaptionCoreTests(unittest.TestCase):
    def test_grouping_preserves_exact_asr_times_and_source(self):
        p = fixture()
        before = copy.deepcopy(p["source_words"])
        p["phrases"] = group_words(p["source_words"], p["media"])
        self.assertEqual(before, p["source_words"])
        flattened = [w for phrase in p["phrases"] for w in phrase["words"]]
        self.assertEqual([(w["start"], w["end"]) for w in before],
                         [(w["start"], w["end"]) for w in flattened])
        validate_project(p)

    def test_pause_and_end_are_transparent(self):
        p = fixture()
        self.assertIsNone(render_overlay(p, 1.9).getbbox())
        self.assertIsNone(render_overlay(p, 4).getbbox())
        self.assertIsNotNone(render_overlay(p, .2).getbbox())

    def test_highlight_changes_with_absolute_word_time(self):
        p = fixture()
        a, b = render_overlay(p, .2), render_overlay(p, .8)
        self.assertNotEqual(a.tobytes(), b.tobytes())
        schedule = layout_schedule(p)
        self.assertTrue(any(s["start"] == .7 and s["word_index"] == 1 for s in schedule))

    def test_long_edited_word_never_clips(self):
        p = fixture()
        p["phrases"][0]["words"][0]["text"] = "сверхдлинноесложносоставноесловодляпроверкикириллицы"
        p["style"]["y"] = 1
        bounds = render_overlay(p, .2).getbbox()
        self.assertGreater(bounds[0], 0)
        self.assertLess(bounds[2], p["media"]["width"])
        self.assertLessEqual(bounds[3], p["media"]["height"])

    def test_invalid_times_rejected_without_mutation(self):
        p = fixture()
        p["phrases"][0]["start"] = .5
        with self.assertRaisesRegex(ValueError, "границы"):
            validate_project(p)
        p = fixture()
        p["phrases"][0]["words"][0]["start"] = float("nan")
        with self.assertRaises(ValueError):
            validate_project(p)

    def test_overlapping_words_rejected(self):
        p = fixture()
        p["phrases"][0]["words"][1]["start"] = .5
        with self.assertRaisesRegex(ValueError, "пересекаются"):
            validate_project(p)

    def test_merged_phrase_still_hides_long_pause(self):
        p = fixture()
        all_words = [w for phrase in p["phrases"] for w in phrase["words"]]
        p["phrases"] = [{"id": "merged", "start": .1, "end": 3.5, "words": all_words}]
        self.assertIsNone(render_overlay(p, 2.).getbbox())
        self.assertEqual(srt(p).count("-->"), 2)

    def test_silent_video(self):
        p = fixture()
        p["source_words"] = []
        p["phrases"] = []
        self.assertEqual(layout_schedule(p), [])
        self.assertEqual(srt(p), "")
        self.assertIsNone(render_overlay(p, 1).getbbox())

    def test_srt_cyrillic_and_timestamps(self):
        text = srt(fixture())
        self.assertIn("00:00:00,100 --> 00:00:01,500", text)
        self.assertIn("Привет, это проверка.", text)


class VeedStyleTests(unittest.TestCase):
    def blue_pixels(self, image):
        px = image.load()
        return [(x, y) for y in range(image.height) for x in range(image.width)
                if px[x, y][3] == 255 and px[x, y][:3] == (0, 0x88, 0xff)]

    def test_defaults_match_veed_reference(self):
        style = defaults()["style"]
        self.assertEqual((style["font"], style["size"], style["color"], style["highlight"], style["animation"]),
                         ("Rubik Black", 67, "#ffffff", "#0088ff", "box"))

    def test_box_spans_font_line_box_and_moves_with_word(self):
        p = fixture()
        first, second = self.blue_pixels(render_overlay(p, .2)), self.blue_pixels(render_overlay(p, .8))
        self.assertTrue(first and second)
        self.assertLess(max(x for x, _ in first), min(x for x, _ in second) + 30)
        height = max(y for _, y in first) - min(y for _, y in first) + 1
        size = 67 * 360 / 1080  # Rubik: ascender .935 em + descender .25 em
        self.assertAlmostEqual(height, size * 1.185, delta=3)

    def test_color_and_none_animation(self):
        p = fixture()
        p["style"]["animation"] = "none"
        self.assertEqual(self.blue_pixels(render_overlay(p, .2)), [])
        self.assertIsNotNone(render_overlay(p, .2).getbbox())
        p["style"]["animation"] = "color"
        self.assertTrue(self.blue_pixels(render_overlay(p, .2)))
        p["style"]["animation"] = "blink"
        with self.assertRaisesRegex(ValueError, "animation"):
            validate_project(p)

    def test_uppercase_changes_render_not_text(self):
        p = fixture()
        lower = render_overlay(p, .2).getbbox()
        p["style"]["case"] = "upper"
        self.assertNotEqual(lower, render_overlay(p, .2).getbbox())
        self.assertIn("Привет,", srt(p))

    def test_untouched_legacy_style_is_upgraded_custom_kept(self):
        p = fixture()
        p["style"] = dict(LEGACY_DEFAULT_STYLES[0])
        self.assertEqual(upgrade_style(p)["style"], defaults()["style"])
        custom = dict(LEGACY_DEFAULT_STYLES[0], size=80)
        p["style"] = dict(custom)
        self.assertEqual(upgrade_style(p)["style"], custom)
        validate_project(p)


if __name__ == "__main__":
    unittest.main()

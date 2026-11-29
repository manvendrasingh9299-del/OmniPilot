import unittest

from perception.ocr_engine import (
    TextLine, TextWord, split_line_into_words, vision_box_to_pixel_rect,
)
from perception.text_matcher import find_phrase, token_score, tokenize


def line(*words, y=100, x=10, h=20):
    out, cursor = [], x
    for w in words:
        out.append(TextWord(w, (cursor, y, len(w) * 10, h), 95.0))
        cursor += len(w) * 10 + 10
    return TextLine(tuple(out))


class TokenTests(unittest.TestCase):
    def test_normalisation(self):
        self.assertEqual(tokenize("  Sign-in,  Now! "), ["signin", "now"])
        self.assertEqual(tokenize("CAFÉ"), ["café"])
        self.assertEqual(tokenize("+"), ["+"])             # symbol-only labels survive
        self.assertEqual(tokenize("   "), [])

    def test_short_words_never_match_fuzzily(self):
        self.assertEqual(token_score("save", "saved"), 0.0)     # "Save" must not hit "Saved"
        self.assertEqual(token_score("ok", "oh"), 0.0)
        self.assertEqual(token_score("save", "save"), 1.0)

    def test_long_words_tolerate_ocr_errors(self):
        self.assertGreater(token_score("username", "usernme"), 0.8)
        self.assertEqual(token_score("username", "usernme", exact=True), 0.0)
        self.assertEqual(token_score("delete", "remove"), 0.0)

    def test_threshold(self):
        self.assertEqual(token_score("continue", "contain", threshold=0.95), 0.0)


class PhraseTests(unittest.TestCase):
    def test_bbox_covers_only_matched_words(self):
        ln = line("Please", "Sign", "in", "here")
        (m,) = find_phrase([ln], "sign in")
        sign, in_ = ln.words[1], ln.words[2]
        self.assertEqual(m.bbox[0], sign.bbox[0])
        self.assertEqual(m.bbox[0] + m.bbox[2], in_.bbox[0] + in_.bbox[2])
        self.assertEqual(m.text, "Sign in")

    def test_punctuation_and_case_ignored(self):
        self.assertEqual(len(find_phrase([line("Sign", "in...")], "SIGN IN")), 1)

    def test_no_cross_line_matching_and_no_partial(self):
        self.assertEqual(find_phrase([line("Sign"), line("in", y=140)], "sign in"), [])
        self.assertEqual(find_phrase([line("Sign")], "sign in"), [])

    def test_empty_query(self):
        self.assertEqual(find_phrase([line("a")], "   "), [])

    def test_exact_mode(self):
        self.assertEqual(len(find_phrase([line("Username")], "usernme")), 1)
        self.assertEqual(find_phrase([line("Username")], "usernme", exact=True), [])

    def test_ordering_best_score_then_reading_order(self):
        lines = [line("Usernme", y=300), line("Username", y=200), line("Username", y=100)]
        ms = find_phrase(lines, "Username")
        self.assertEqual([m.bbox[1] for m in ms], [100, 200, 300])   # exact first (top-down), fuzzy last
        self.assertEqual(ms[0].score, 1.0)
        self.assertLess(ms[-1].score, 1.0)

    def test_repeated_phrase_in_one_line(self):
        self.assertEqual(len(find_phrase([line("Next", "Next")], "next")), 2)


class VisionHelpersTests(unittest.TestCase):
    def test_vision_box_flips_y_axis(self):
        # Vision origin is bottom-left: a box at the very bottom has y=0
        self.assertEqual(vision_box_to_pixel_rect((0.0, 0.0, 0.5, 0.1), 1000, 500), (0, 450, 500, 50))
        self.assertEqual(vision_box_to_pixel_rect((0.1, 0.9, 0.2, 0.1), 1000, 500), (100, 0, 200, 50))

    def test_split_line_into_words_is_proportional(self):
        words = split_line_into_words("ab cdef", (100, 10, 70, 20), 90.0)
        self.assertEqual([w.text for w in words], ["ab", "cdef"])
        self.assertEqual(words[0].bbox[0], 100)
        self.assertLess(words[0].bbox[2], words[1].bbox[2])
        self.assertEqual(words[0].bbox[3], 20)
        self.assertEqual(split_line_into_words("   ", (0, 0, 1, 1), 1.0), ())


if __name__ == "__main__":
    unittest.main()

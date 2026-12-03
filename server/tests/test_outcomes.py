"""What a judge may send back, and what it means.

Two separate concerns, both pure:

* the contract (L38): an object with a `result` field, five legal values
* the meaning: does this game count, and who (if anyone) does it blame

The size limit (S51) is checked here because this is where the payload is
already in memory; doing it later would mean passing a possibly-huge object
through more code.
"""

import json
import unittest

from heurena_server.versus.rules.outcomes import (
    MAX_BYTES,
    OutcomeError,
    counts_toward_match,
    is_violation,
    parse_outcome,
    violator_of,
)


class TestParsing(unittest.TestCase):
    def test_five_legal_results(self):
        for value in (
            "a_win",
            "b_win",
            "draw",
            "a_violation",
            "b_violation",
        ):
            with self.subTest(value=value):
                outcome, verdict = parse_outcome(
                    {"result": value, "reason": "test",
                     "aTags": [], "bTags": []})
                self.assertEqual(verdict, value)

    def test_extra_fields_are_stored_untouched(self):
        payload = {"result": "a_win", "reason": "five_in_a_row",
                   "aTags": ["black", "win"], "bTags": ["white", "lose"],
                   "moves": [1, 2, 3]}
        outcome, _ = parse_outcome(payload)
        self.assertEqual(outcome, payload)


class TestReasonIsRequired(unittest.TestCase):
    """L60: the platform counts `reason`, so a judge must supply one.

    Optional would mean the histogram is silently incomplete for whichever
    pack forgot it -- an organiser reading "five_in_a_row: 1781" would have
    no way to tell that 600 games went uncounted.
    """

    def test_a_missing_reason_is_rejected(self):
        with self.assertRaises(OutcomeError):
            parse_outcome({"result": "a_win", "aTags": [], "bTags": []})

    def test_a_non_string_reason_is_rejected(self):
        for bad in (None, 1, ["x"], {"r": "x"}):
            with self.subTest(bad=bad):
                with self.assertRaises(OutcomeError):
                    parse_outcome({"result": "a_win", "reason": bad,
                           "aTags": [], "bTags": []})

    def test_an_empty_reason_is_allowed(self):
        """Empty is a value a pack can choose; the platform does not judge it."""
        outcome, _ = parse_outcome(
            {"result": "a_win", "reason": "", "aTags": [], "bTags": []})
        self.assertEqual(outcome["reason"], "")


class TestRejections(unittest.TestCase):
    def test_not_an_object(self):
        for bad in ([1, 2], "a_win", 42, None, True):
            with self.subTest(bad=bad):
                with self.assertRaises(OutcomeError):
                    parse_outcome(bad)

    def test_missing_result(self):
        with self.assertRaises(OutcomeError):
            parse_outcome({"moves": 23})

    def test_result_must_be_a_string(self):
        for bad in (1, None, ["a_win"], {"v": "a_win"}):
            with self.subTest(bad=bad):
                with self.assertRaises(OutcomeError):
                    parse_outcome({"result": bad})

    def test_result_must_be_exact(self):
        # A judge returning "black_win" or "A_WIN" is a bug, not a synonym.
        for bad in ("black_win", "A_WIN", "a_win ", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(OutcomeError):
                    parse_outcome({"result": bad})


class TestSize(unittest.TestCase):
    def test_over_the_limit_is_rejected(self):
        with self.assertRaises(OutcomeError):
            parse_outcome({"result": "draw", "reason": "test",
                           "aTags": [], "bTags": [],
                           "blob": "x" * MAX_BYTES})

    def test_just_under_the_limit_is_accepted(self):
        # The check is on the serialised size, not a guess about it.
        payload = {"result": "draw", "reason": "test",
                   "aTags": [], "bTags": [], "blob": ""}
        overhead = len(json.dumps(payload).encode("utf-8"))
        payload["blob"] = "x" * (MAX_BYTES - overhead - 1)
        outcome, _ = parse_outcome(payload)
        self.assertLessEqual(len(json.dumps(outcome).encode("utf-8")), MAX_BYTES)


class TestMeaning(unittest.TestCase):
    A, B = 7, 9

    def test_violation_blames_the_right_side(self):
        self.assertEqual(violator_of("a_violation", self.A, self.B), self.A)
        self.assertEqual(violator_of("b_violation", self.A, self.B), self.B)

    def test_normal_results_blame_nobody(self):
        for verdict in ("a_win", "b_win", "draw"):
            with self.subTest(verdict=verdict):
                self.assertIsNone(violator_of(verdict, self.A, self.B))

    def test_is_violation(self):
        self.assertTrue(is_violation("a_violation"))
        self.assertTrue(is_violation("b_violation"))
        for verdict in ("a_win", "b_win", "draw"):
            self.assertFalse(is_violation(verdict))

    def test_voided_games_do_not_count(self):
        # L26: the opponent keeps drawing until ten *effective* games.
        self.assertFalse(counts_toward_match("a_violation"))
        self.assertFalse(counts_toward_match("b_violation"))
        for verdict in ("a_win", "b_win", "draw"):
            self.assertTrue(counts_toward_match(verdict))


if __name__ == "__main__":
    unittest.main()
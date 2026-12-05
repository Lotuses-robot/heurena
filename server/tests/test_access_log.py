"""The access log keeps every line except the one that says "no work".

Why this is a test: the sandbox long-polls every 30 seconds and the empty
answer measured 46% of the access log. The filter that drops it is four
conditions wide, and widening any of them silently hides real traffic -- a
dispatched 200, a rejected 403, or every other endpoint. Each assertion below
is one of those ways to get it wrong.

The record shape is uvicorn's, not invented here: h11_impl and httptools_impl
both call `access_logger.info('%s - "%s %s HTTP/%s" %d', client, method,
path_with_query, version, status)`. The test builds that same five-argument
call so a change in uvicorn's signature fails here rather than turning the
filter into a no-op in production.
"""

import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from heurena_server.__main__ import _IdlePollFilter  # noqa: E402

ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'


def access_record(method, target, status):
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, ACCESS_FORMAT,
        ("127.0.0.1:5000", method, target, "1.1", status), None)


class TestTheIdlePollIsDropped(unittest.TestCase):
    def setUp(self):
        self.filter = _IdlePollFilter()

    def test_the_empty_answer_is_dropped(self):
        self.assertFalse(
            self.filter.filter(access_record("GET", "/api/sandbox/work", 204)))

    def test_a_query_string_does_not_save_it(self):
        self.assertFalse(self.filter.filter(
            access_record("GET", "/api/sandbox/work?token=x", 204)))


class TestEverythingElseSurvives(unittest.TestCase):
    def setUp(self):
        self.filter = _IdlePollFilter()

    def test_a_dispatch_on_the_same_path_is_kept(self):
        self.assertTrue(
            self.filter.filter(access_record("GET", "/api/sandbox/work", 200)))

    def test_a_refusal_on_the_same_path_is_kept(self):
        self.assertTrue(
            self.filter.filter(access_record("GET", "/api/sandbox/work", 403)))

    def test_a_204_elsewhere_is_kept(self):
        self.assertTrue(
            self.filter.filter(access_record("GET", "/api/problem", 204)))

    def test_a_path_that_merely_starts_the_same_is_kept(self):
        self.assertTrue(self.filter.filter(
            access_record("GET", "/api/sandbox/work/extra", 204)))

    def test_another_method_on_the_same_path_is_kept(self):
        self.assertTrue(
            self.filter.filter(access_record("POST", "/api/sandbox/work", 204)))


class TestAnUnexpectedRecordIsNeverHidden(unittest.TestCase):
    """A filter that cannot read a record must keep it.

    Returning False on an unrecognised shape would make a uvicorn upgrade
    silence the whole access log -- the opposite of what this filter is for.
    """

    def test_a_record_without_args_is_kept(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                                   "plain message", None, None)
        self.assertTrue(_IdlePollFilter().filter(record))

    def test_a_record_with_a_different_arity_is_kept(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                                   "%s %s", ("a", "b"), None)
        self.assertTrue(_IdlePollFilter().filter(record))


class TestUvicornKeepsTheFilterAcrossItsOwnConfig(unittest.TestCase):
    def test_dictconfig_replaces_handlers_but_not_filters(self):
        """The filter is attached before `uvicorn.run`, which calls dictConfig.

        If dictConfig cleared filters, the production code would look correct
        and do nothing. This pins the standard-library behaviour it relies on.
        """
        import logging.config

        logger = logging.getLogger("heurena.test.access.dictconfig")
        logger.addFilter(_IdlePollFilter())
        logging.config.dictConfig({
            "version": 1,
            "disable_existing_loggers": False,
            "handlers": {"h": {"class": "logging.NullHandler"}},
            "loggers": {logger.name: {"handlers": ["h"], "level": "INFO",
                                      "propagate": False}},
        })
        self.assertTrue(any(isinstance(f, _IdlePollFilter) for f in logger.filters))


if __name__ == "__main__":
    unittest.main()
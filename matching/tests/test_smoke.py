"""Phase 0 smoke tests for the pure-Python matching package."""

import sys

import matching


def test_matching_package_imports_without_django():
    assert matching.__doc__ is not None
    assert "django" not in sys.modules

#! python3  # noqa: E265

"""Plugin utilities.

Deliberately empty: importing a submodule must not pull in QGIS. That keeps
the pure ones (rest, payload) importable, and unit-testable, on a plain
Python, which the CI unit job is.
"""

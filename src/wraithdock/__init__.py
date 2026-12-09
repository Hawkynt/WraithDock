"""WraithDock: portable, encrypted Linux development nodes on USB sticks."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("wraithdock")
except PackageNotFoundError:  # running from a source tree that was never installed
    __version__ = "0.0.0"

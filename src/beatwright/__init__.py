"""Python authoring and delivery for music-synchronized visuals."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("beatwright")
except PackageNotFoundError:
    __version__ = "0+unknown"

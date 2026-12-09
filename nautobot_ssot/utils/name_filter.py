"""Include and exclude objects by name with regular expressions."""

import re
from typing import Optional


class NameFilter:
    """Decide whether an object should be synced based on its name.

    A name is kept when it matches the include pattern (or there is none) and does not match the exclude pattern.
    Patterns are Python regular expressions and are matched with `re.search`, so they can match anywhere in the name.
    Use `^` and `$` to match the whole name.

    The same filter has to be applied when loading both the remote system and Nautobot. Otherwise objects that are
    filtered out on one side only look like they need to be created or deleted.
    """

    def __init__(self, include: Optional[str] = None, exclude: Optional[str] = None):
        """Compile the patterns.

        Args:
            include (str): Only keep names that match this pattern. Blank or None keeps every name.
            exclude (str): Drop names that match this pattern. Blank or None drops nothing.

        Raises:
            ValueError: If either pattern is not a valid regular expression.
        """
        self.include = self._compile(include, "include")
        self.exclude = self._compile(exclude, "exclude")

    @staticmethod
    def _compile(pattern, label):
        if not pattern:
            return None
        try:
            return re.compile(pattern)
        except re.error as err:
            raise ValueError(f"Invalid {label} pattern {pattern!r}: {err}") from err

    def __bool__(self):
        """Return True if the filter has at least one pattern."""
        return bool(self.include or self.exclude)

    def __str__(self):
        """Describe the patterns for log messages."""
        parts = []
        if self.include:
            parts.append(f"include {self.include.pattern!r}")
        if self.exclude:
            parts.append(f"exclude {self.exclude.pattern!r}")
        return ", ".join(parts) or "none"

    def matches(self, name: str) -> bool:
        """Return True if an object with this name should be synced.

        Args:
            name (str): The object's name.

        Returns:
            bool: True if the name passes both patterns.
        """
        if self.include and not self.include.search(name):
            return False
        if self.exclude and self.exclude.search(name):
            return False
        return True

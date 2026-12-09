"""Color tokens for the review interface."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ThemeTokens:
    background: str
    foreground: str
    focus: str
    accent: str

    @classmethod
    def high_contrast(cls):
        return cls("#000000", "#FFFFFF", "#FFD740", "#00E5FF")

    @classmethod
    def dark(cls):
        return cls("#0A0B0F", "#E6E8EC", "#55C5FF", "#D4B26A")

    @classmethod
    def light(cls):
        return cls("#FFFFFF", "#17191E", "#005AA8", "#715216")

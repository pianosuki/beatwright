"""Bound diagnostic display while keeping exact values on the structured records."""

from fractions import Fraction


def integer_text(value: int) -> str:
    """Show short integers exactly and report the bit length of larger ones."""
    bits = value.bit_length()
    if bits <= 256:
        return str(value)
    sign = "negative " if value < 0 else ""
    return f"<{sign}integer {bits} bits>"


def rational_text(value: Fraction) -> str:
    """Bound diagnostic output using the numerator and denominator bit lengths."""
    numerator_bits = value.numerator.bit_length()
    denominator_bits = value.denominator.bit_length()
    if numerator_bits <= 256 and denominator_bits <= 256:
        return str(value)
    sign = "negative " if value < 0 else ""
    return f"<{sign}rational numerator {numerator_bits} bits, denominator {denominator_bits} bits>"


def path_text(value: str) -> str:
    """Keep the beginning and filename of an unusually long diagnostic path."""
    return value if len(value) <= 256 else value[:128] + "..." + value[-80:]

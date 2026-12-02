"""Exercise 1: Parse mixed Indonesian thousands + decimal suffix amounts (no solution included)."""


def parse_mixed_idr_amount(raw: str) -> int:
    """Parse Indonesian Rupiah receipt strings into exact integer whole Rupiah.

    Real cases from the CORD v2 test split that broke naive regex stripping:
    - "45,500" -> 45500
    - "23.000" -> 23000
    - "Rp 63,000.00" -> 63000 (not 6300000!)
    - "9.500,00" -> 9500 (not 950000!)

    Hints:
    1. Strip currency prefixes ("Rp", "IDR"), whitespace, and surrounding parentheses.
    2. Distinguish a 2-digit fractional cent suffix (",00" or ".00") following grouped
       3-digit thousands from a 3-digit thousands group (".000" or ",000").
    3. Reject empty/percent/malformed strings with ValueError.
    """
    raise NotImplementedError("Implement parse_mixed_idr_amount for Exercise 1")

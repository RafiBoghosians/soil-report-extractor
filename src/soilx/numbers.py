"""Parse printed numbers and units the way soil labs print them."""
from __future__ import annotations

import re

_OPS = {"<": "<", ">": ">", "≤": "<", "≥": ">"}


def parse_number(text: str, decimal: str = ".") -> tuple[str | None, float | None]:
    """Return (operator, value) for a printed number such as `8,24`, `< 140` or `1.234,5`.

    `decimal` is the document's decimal separator, detected once per report, so
    `1,033` reads as 1.033 in a European report and 1033 in a US one.
    """
    t = text.strip().replace(" ", "").replace(" ", "")
    op = None
    if t and t[0] in _OPS:
        op, t = _OPS[t[0]], t[1:]
    t = t.rstrip(")").rstrip("*")
    if not re.fullmatch(r"[-+]?\d[\d.,]*", t):
        return op, None
    if "," in t and "." in t:
        dec = "," if t.rfind(",") > t.rfind(".") else "."
    elif "," in t:
        # one comma followed by exactly three digits is a thousands separator in a dot-decimal report
        dec = "," if decimal == "," or not re.fullmatch(r"\d{1,3}(,\d{3})+", t) else "."
    else:
        dec = "."
    thousands = "." if dec == "," else ","
    t = t.replace(thousands, "").replace(dec, ".")
    try:
        return op, float(t)
    except ValueError:
        return op, None


# ---- units -------------------------------------------------------------------

# canonical unit per dimension, and factors to reach it
_DIMENSIONS: dict[str, tuple[str, dict[str, float]]] = {
    "mass_fraction": ("mg/kg", {
        "mg/kg": 1, "ppm": 1, "µg/kg": 1e-3, "ug/kg": 1e-3, "μg/kg": 1e-3, "g/kg": 1e3,
        "‰": 1e3, "%": 1e4, "mg/100g": 10, "mg/100 g": 10, "g/100g": 1e4,
    }),
    "per_area": ("kg/ha", {"kg/ha": 1, "g/ha": 1e-3, "t/ha": 1e3, "lb/a": 1.12085, "lb/acre": 1.12085, "lbs/a": 1.12085,
                         "lb/ac": 1.12085, "lbs/acre": 1.12085, "pounds/acre": 1.12085, "pound/acre": 1.12085,
                         "tons/acre": 2241.70, "ton/acre": 2241.70, "tons/ac": 2241.70}),
    "charge": ("cmol+/kg", {
        "cmol+/kg": 1, "cmol/kg": 1, "cmolc/kg": 1, "meq/100g": 1, "meq/100 g": 1, "mmol+/kg": 0.1,
        "mmolc/kg": 0.1, "mmol/kg": 0.1, "mval/100g": 1,
    }),
    "conductivity": ("dS/m", {"ds/m": 1, "ms/cm": 1, "mmhos/cm": 1, "mmho/cm": 1, "µs/cm": 1e-3, "us/cm": 1e-3, "μs/cm": 1e-3}),
    "percent": ("%", {"%": 1}),
    "depth": ("mm", {"mm": 1, "cm": 10}),
    "density": ("kg/m3", {"kg/m3": 1, "kg/m³": 1, "g/cm3": 1e3, "g/cm³": 1e3}),
    "concentration_l": ("mmol/l", {"mmol/l": 1}),
    "none": ("", {"": 1, "score": 1, "meq/meq": 1, "ratio": 1}),
}

# element / oxide / carbon tags that labs write inside the unit ("kg K/ha", "mg C/kg", "mg P2O5/100 g")
_FORM_RE = re.compile(r"\b(P2O5|K2O|MgO|CaO|Na2O|SO3|[A-Z][a-z]?)\b")


def normalise_unit(unit: str | None) -> tuple[str, str | None]:
    """Return (clean_unit, form) where form is an element or oxide named inside the unit."""
    if not unit or unit.strip().lower() in ("ph", "-", "—", "n/a", "na", "none", "null", "unitless", "ratio"):
        return "", None
    u = unit.strip().replace("₂", "2").replace("₅", "5").replace("³", "3").replace("μ", "µ")
    u = re.sub(r"^(?:Ib|1b|lb)s?\b", "lb", u)  # OCR reads "lb" as "Ib" or "1b"
    form = None
    m = re.match(r"^\s*(mg|µg|ug|g|kg|lb|mmol\+?|cmol\+?)\s+([A-Z][A-Za-z0-9]*)\s*/\s*(.+)$", u)
    if m:
        form = m.group(2)
        u = f"{m.group(1)}/{m.group(3)}"
    u = re.sub(r"\s+", "", u)
    return u, form


def dimension_of(unit: str) -> str | None:
    key = unit.lower()
    for dim, (_, table) in _DIMENSIONS.items():
        if key in {k.lower().replace(" ", "") for k in table}:
            return dim
    return None


def to_canonical(value: float, unit: str) -> tuple[float, str] | None:
    key = unit.lower().replace(" ", "")
    for dim, (canon, table) in _DIMENSIONS.items():
        for k, f in table.items():
            if k.lower().replace(" ", "") == key:
                return round(value * f, 6), canon
    return None

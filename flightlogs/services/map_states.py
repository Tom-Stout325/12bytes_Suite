"""US state coverage for the internal and embedded flight maps."""
import re

_STATES = """
AL Alabama
AK Alaska
AZ Arizona
AR Arkansas
CA California
CO Colorado
CT Connecticut
DE Delaware
FL Florida
GA Georgia
HI Hawaii
ID Idaho
IL Illinois
IN Indiana
IA Iowa
KS Kansas
KY Kentucky
LA Louisiana
ME Maine
MD Maryland
MA Massachusetts
MI Michigan
MN Minnesota
MS Mississippi
MO Missouri
MT Montana
NE Nebraska
NV Nevada
NH New Hampshire
NJ New Jersey
NM New Mexico
NY New York
NC North Carolina
ND North Dakota
OH Ohio
OK Oklahoma
OR Oregon
PA Pennsylvania
RI Rhode Island
SC South Carolina
SD South Dakota
TN Tennessee
TX Texas
UT Utah
VT Vermont
VA Virginia
WA Washington
WV West Virginia
WI Wisconsin
WY Wyoming
"""
_CODES = {}
for _line in _STATES.strip().splitlines():
    _code, _name = _line.split(" ", 1)
    _CODES[_name.upper()] = _CODES[_code] = _code

_US = {"US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA"}
_ZIP = re.compile(r"\b\d{5}(?:-\d{4})?$")


def map_state(state, address, country=""):
    if country and country.strip().upper() not in _US:
        return None
    code = _CODES.get((state or "").strip().upper())
    if code:
        return code

    # Read only the state position to avoid counting cities such as Washington.
    parts = [part.strip().upper() for part in (address or "").split(",") if part.strip()]
    if parts and parts[-1] in _US:
        parts.pop()
    if parts and _ZIP.fullmatch(parts[-1]):
        parts.pop()
    if parts:
        return _CODES.get(_ZIP.sub("", parts[-1]).strip())
    return None


def map_states(logs):
    # Keep the marker query grouped by coordinates and address, even when
    # older records at the same location lack structured state data.
    rows = (
        logs.exclude(takeoff_latlong__exact="")
        .order_by()
        .values_list("takeoff_state", "takeoff_address", "takeoff_country")
        .distinct()
    )
    return {code for row in rows if (code := map_state(*row))}

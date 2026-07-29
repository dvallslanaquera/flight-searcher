"""Airline reference data: names, nationality groups, reliability tiers.

`RELIABILITY_TIER` is a 1-5 heuristic (1 = best) combining safety record, fleet
modernity and on-time reputation. It is a judgement call, not a measurement --
it is here so you can argue with it and edit it, which is the point.
"""

from __future__ import annotations

import re

# --- Nationality / policy groups -------------------------------------------
# Used by config.yaml -> airlines.exclude_groups

MAINLAND_CHINA = {
    "CA": "Air China",
    "MU": "China Eastern Airlines",
    "FM": "Shanghai Airlines",
    "CZ": "China Southern Airlines",
    "HU": "Hainan Airlines",
    "MF": "Xiamen Airlines",
    "3U": "Sichuan Airlines",
    "ZH": "Shenzhen Airlines",
    "HO": "Juneyao Air",
    "9C": "Spring Airlines",
    "GS": "Tianjin Airlines",
    "JD": "Beijing Capital Airlines",
    "KN": "China United Airlines",
    "GJ": "Loong Air",
    "Y8": "Suparna Airlines",
    "DZ": "Donghai Airlines",
    "KY": "Kunming Airlines",
    "EU": "Chengdu Airlines",
    "UQ": "Urumqi Air",
    "AQ": "9 Air",
    "8L": "Lucky Air",
    "PN": "West Air",
    "GY": "Colorful Guizhou Airlines",
    "QW": "Qingdao Airlines",
    "G5": "China Express Airlines",
    "NS": "Hebei Airlines",
    "FU": "Fuzhou Airlines",
    "GX": "Beibu Gulf Airlines",
    "RY": "Jiangxi Air",
    "DR": "Ruili Airlines",
    "GT": "Air Guilin",
    "BK": "Okay Airways",
    "TV": "Tibet Airlines",
    "CN": "Grand China Air",
}

# Separate group. Hong Kong and Macau carriers are legally and operationally
# distinct from mainland ones; excluded only if you explicitly ask.
HONG_KONG_MACAU = {
    "CX": "Cathay Pacific",
    "UO": "HK Express",
    "HX": "Hong Kong Airlines",
    "HB": "Greater Bay Airlines",
    "NX": "Air Macau",
}

# Listed purely so nobody excludes these by mistake. China Airlines is the
# flag carrier of TAIWAN despite its name.
TAIWAN = {
    "CI": "China Airlines (Taiwan)",
    "BR": "EVA Air (Taiwan)",
    "IT": "Tigerair Taiwan",
    "AE": "Mandarin Airlines (Taiwan)",
}

RUSSIA = {
    "SU": "Aeroflot",
    "S7": "S7 Airlines",
    "U6": "Ural Airlines",
    "N4": "Nordwind Airlines",
}

GROUPS: dict[str, dict[str, str]] = {
    "mainland_china": MAINLAND_CHINA,
    "hong_kong_macau": HONG_KONG_MACAU,
    "taiwan": TAIWAN,
    "russia": RUSSIA,
}


# --- Airline names ----------------------------------------------------------
# Carriers plausibly appearing on a Tokyo <-> Spain itinerary.

AIRLINE_NAMES: dict[str, str] = {
    # Japan
    "JL": "Japan Airlines",
    "NH": "All Nippon Airways",
    "ZG": "ZIPAIR Tokyo",
    "MM": "Peach Aviation",
    # Europe - full service
    "IB": "Iberia",
    "UX": "Air Europa",
    "LH": "Lufthansa",
    "LX": "Swiss International Air Lines",
    "OS": "Austrian Airlines",
    "SN": "Brussels Airlines",
    "AF": "Air France",
    "KL": "KLM Royal Dutch Airlines",
    "BA": "British Airways",
    "AY": "Finnair",
    "AZ": "ITA Airways",
    "LO": "LOT Polish Airlines",
    "TP": "TAP Air Portugal",
    "SK": "SAS",
    "A3": "Aegean Airlines",
    "TK": "Turkish Airlines",
    # Europe - regional subsidiaries that operate mainline codeshares. They
    # show up as the *operating* carrier on connecting sectors.
    "WA": "KLM Cityhopper",
    "A5": "HOP!",
    "2L": "Helvetic Airways",
    "VL": "Lufthansa City Airlines",
    "EN": "Air Dolomiti",
    # Europe - short haul / low cost (Spain connectors)
    "VY": "Vueling",
    "I2": "Iberia Express",
    "FR": "Ryanair",
    "YW": "Air Nostrum",
    "U2": "easyJet",
    "W6": "Wizz Air",
    "W9": "Wizz Air UK",
    "W4": "LEVEL",
    "D8": "Norwegian Air Sweden",
    # Middle East
    "QR": "Qatar Airways",
    "EK": "Emirates",
    "EY": "Etihad Airways",
    "GF": "Gulf Air",
    "SV": "Saudia",
    "WY": "Oman Air",
    # Asia
    "SQ": "Singapore Airlines",
    "TG": "Thai Airways International",
    "MH": "Malaysia Airlines",
    "VN": "Vietnam Airlines",
    "KE": "Korean Air",
    "OZ": "Asiana Airlines",
    "TW": "T'way Air",
    "LJ": "Jin Air",
    "RS": "Air Seoul",
    "PR": "Philippine Airlines",
    "AI": "Air India",
    "TR": "Scoot",
    "D7": "AirAsia X",
    # Other
    "AC": "Air Canada",
    "UA": "United Airlines",
    "AA": "American Airlines",
    "DL": "Delta Air Lines",
    "QF": "Qantas",
    "NZ": "Air New Zealand",
    "ET": "Ethiopian Airlines",
    "MS": "EgyptAir",
    "KQ": "Kenya Airways",
    "UL": "SriLankan Airlines",
    "BI": "Royal Brunei Airlines",
    "OM": "MIAT Mongolian Airlines",
    "KC": "Air Astana",
    "HY": "Uzbekistan Airways",
    "AZQ": "Silk Way",
}
AIRLINE_NAMES.update(MAINLAND_CHINA)
AIRLINE_NAMES.update(HONG_KONG_MACAU)
AIRLINE_NAMES.update(TAIWAN)
AIRLINE_NAMES.update(RUSSIA)


# --- Reliability tiers ------------------------------------------------------
# 1 = excellent, 5 = poor. Default for anything unlisted is 3.

RELIABILITY_TIER: dict[str, int] = {
    # Tier 1 -- exceptional safety record, modern fleet, strong operations
    "JL": 1, "NH": 1, "SQ": 1, "QR": 1, "EK": 1, "EY": 1,
    "LX": 1, "KL": 1, "AY": 1, "BR": 1, "CX": 1, "QF": 1, "NZ": 1,
    # Tier 2 -- very good, occasional operational friction
    "LH": 2, "AF": 2, "BA": 2, "IB": 2, "OS": 2, "SN": 2, "AZ": 2,
    "TK": 2, "KE": 2, "OZ": 2, "TG": 2, "SK": 2, "LO": 2, "TP": 2,
    "AC": 2, "ET": 2, "WY": 2, "GF": 2, "CI": 2, "KC": 2,
    "WA": 2, "A5": 2, "2L": 2, "VL": 2, "EN": 2,
    # Tier 3 -- solid but more variable
    "UX": 3, "A3": 3, "VN": 3, "MH": 3, "PR": 3, "SV": 3, "AI": 3,
    "UA": 3, "AA": 3, "DL": 3, "MS": 3, "UL": 3, "BI": 3, "I2": 3,
    "ZG": 3, "OM": 3, "KQ": 3, "HY": 3,
    # Tier 4 -- low-cost / higher disruption risk on long itineraries
    "VY": 4, "FR": 4, "U2": 4, "W6": 4, "TR": 4, "D7": 4, "MM": 4,
    "YW": 4, "UO": 4, "HX": 4, "HB": 4, "W9": 4, "W4": 4, "D8": 4,
    "TW": 4, "LJ": 4, "RS": 4,
    # Tier 5
    "NX": 5,
}

DEFAULT_TIER = 3


# --- Name -> code resolution -------------------------------------------------
# Sources print marketing names, and rarely the same name this file uses:
# "KLM" not "KLM Royal Dutch Airlines", "ANA" not "All Nippon Airways",
# "SWISS", "China Eastern". Matching by substring in both directions is the
# obvious approach and a trap -- "ANA" is a substring of "Air CANAda", and
# whichever entry the dict happens to reach first wins. Everything below
# matches on whole words only, longest name first.

_PARENTHETICAL = re.compile(r"\s*\([^)]*\)")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _normalise(text: str) -> str:
    """Lowercase, drop parentheticals and punctuation, collapse whitespace."""
    stripped = _PARENTHETICAL.sub(" ", str(text).lower())
    return " ".join(_NON_ALNUM.sub(" ", stripped).split())


# Short forms and operating-carrier names that no amount of string matching
# would get right. Keys are already normalised.
NAME_ALIASES: dict[str, str] = {
    "ana": "NH",
    "all nippon": "NH",
    "jal": "JL",
    "klm": "KL",
    "klm royal dutch": "KL",
    "swiss": "LX",
    "swiss international": "LX",
    "swiss intl air lines": "LX",
    "china eastern": "MU",
    "china southern": "CZ",
    "air china limited": "CA",
    "cathay": "CX",
    "cathay pacific airways": "CX",
    "eva": "BR",
    "eva airways": "BR",
    "china airlines": "CI",
    "asiana": "OZ",
    "tway": "TW",
    "tway airlines": "TW",
    "lot": "LO",
    "lot polish": "LO",
    "tap": "TP",
    "tap portugal": "TP",
    "ita": "AZ",
    "sas": "SK",
    "scandinavian airlines": "SK",
    "turkish": "TK",
    "qatar": "QR",
    "etihad": "EY",
    "singapore": "SQ",
    "thai": "TG",
    "vietnam": "VN",
    "philippine": "PR",
    "korean": "KE",
    "korean air lines": "KE",
    "united": "UA",
    "american": "AA",
    "delta": "DL",
    "air nostrum for iberia": "YW",
    "iberia regional": "YW",
    "iberia regional air nostrum": "YW",
    "vueling airlines": "VY",
    "peach": "MM",
    "zipair": "ZG",
    "aeroflot russian airlines": "SU",
    "hong kong express": "UO",
    "level": "W4",
    "norwegian": "D8",
    "norwegian air": "D8",
}

# Labels a site prints where an airline name would go, that are not airlines.
NOT_AN_AIRLINE = {
    "multiple airlines",
    "multiple carriers",
    "various airlines",
    "several airlines",
    "mixed airlines",
}

_NAME_INDEX: dict[str, str] = {}
for _code, _name in AIRLINE_NAMES.items():
    _NAME_INDEX.setdefault(_normalise(_name), _code)
_NAME_INDEX.update(NAME_ALIASES)

# Longest first, so "air china" is tried before "air china"-containing text
# resolves to something shorter. Two- and three-letter entries are exact-match
# only -- as whole-word probes they are far too eager.
_SEARCHABLE_NAMES = sorted(
    (n for n in _NAME_INDEX if len(n) >= 5), key=len, reverse=True
)


def code_for_name(text: str | None) -> str | None:
    """Best-effort IATA code for a displayed airline name.

    Returns None rather than a guess when nothing matches, so callers can tell
    "no airline here" (an aggregator label, a blank cell) apart from a real
    carrier and avoid inventing one.
    """
    if not text:
        return None
    norm = _normalise(text)
    if not norm or norm in NOT_AN_AIRLINE:
        return None

    # Already a code?
    if len(norm) == 2 and norm.upper() in AIRLINE_NAMES:
        return norm.upper()

    exact = _NAME_INDEX.get(norm)
    if exact:
        return exact

    for name in _SEARCHABLE_NAMES:
        if re.search(rf"\b{re.escape(name)}\b", norm):
            return _NAME_INDEX[name]
    return None


def airline_name(code: str) -> str:
    """Human-readable name for an IATA airline code."""
    return AIRLINE_NAMES.get(code.upper(), code.upper())


def reliability_tier(code: str) -> int:
    """1 (best) to 5 (worst). Unknown carriers default to 3."""
    return RELIABILITY_TIER.get(code.upper(), DEFAULT_TIER)


def reliability_score(code: str) -> float:
    """Tier mapped onto 0..1 where 1 is best."""
    return (5 - reliability_tier(code)) / 4.0


def build_excluded_set(
    exclude_groups: list[str],
    exclude_codes: list[str] | None = None,
    allow_codes: list[str] | None = None,
) -> set[str]:
    """Resolve config into a concrete set of blocked IATA codes.

    `allow_codes` wins over everything, so you can exclude a whole group and
    then carve one carrier back out.
    """
    excluded: set[str] = set()
    for group in exclude_groups or []:
        key = group.strip().lower()
        if key not in GROUPS:
            raise ValueError(
                f"Unknown airline group {group!r}. "
                f"Known groups: {', '.join(sorted(GROUPS))}"
            )
        excluded |= set(GROUPS[key])
    excluded |= {c.upper() for c in (exclude_codes or [])}
    excluded -= {c.upper() for c in (allow_codes or [])}
    return excluded


def describe_exclusions(excluded: set[str]) -> str:
    """One-line summary for the run header."""
    if not excluded:
        return "none"
    shown = sorted(excluded)
    head = ", ".join(f"{c} ({airline_name(c)})" for c in shown[:4])
    if len(shown) > 4:
        head += f", +{len(shown) - 4} more"
    return head

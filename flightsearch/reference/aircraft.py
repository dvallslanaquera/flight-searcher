"""Aircraft reference data, keyed by IATA equipment code.

Providers (Amadeus especially) return terse equipment codes like "789" or
"35K". This turns them into something a human can rank: model name, when the
type entered service, whether it is a widebody, and a plain-language note.

`intro_year` is the year the TYPE entered commercial service -- not the age of
the specific airframe you will be sitting in, which no public search API
exposes. It is a proxy for cabin generation and systems modernity, and it is
the best available signal short of tail-number tracking.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Aircraft:
    code: str
    model: str
    manufacturer: str
    intro_year: int
    widebody: bool
    note: str = ""


_A = Aircraft

AIRCRAFT: dict[str, Aircraft] = {
    # --- Current-generation widebodies (the ones you want on a 12h+ leg) ---
    "781": _A("781", "Boeing 787-10 Dreamliner", "Boeing", 2018, True,
              "Newest 787 variant. Composite fuselage, higher cabin humidity and lower cabin altitude than metal aircraft."),
    "789": _A("789", "Boeing 787-9 Dreamliner", "Boeing", 2014, True,
              "The workhorse long-haul Dreamliner. Quiet, low cabin altitude, large dimmable windows."),
    "788": _A("788", "Boeing 787-8 Dreamliner", "Boeing", 2011, True,
              "Original Dreamliner. Same cabin benefits, oldest airframes now well into their second decade."),
    "35K": _A("35K", "Airbus A350-1000", "Airbus", 2018, True,
              "Largest A350. Widely regarded as the most comfortable current long-haul type."),
    "351": _A("351", "Airbus A350-1000", "Airbus", 2018, True,
              "Largest A350. Widely regarded as the most comfortable current long-haul type."),
    "359": _A("359", "Airbus A350-900", "Airbus", 2015, True,
              "Modern composite widebody. Quiet cabin, excellent safety record."),
    "339": _A("339", "Airbus A330-900neo", "Airbus", 2018, True,
              "Re-engined A330 with A350-derived cabin. Modern and efficient."),
    "338": _A("338", "Airbus A330-800neo", "Airbus", 2020, True,
              "Rare shorter A330neo. Modern cabin, very few in service."),
    "77W": _A("77W", "Boeing 777-300ER", "Boeing", 2004, True,
              "Long-haul mainstay. Reliable and proven, but a pre-Dreamliner cabin -- drier air, higher cabin altitude."),
    "77L": _A("77L", "Boeing 777-200LR", "Boeing", 2006, True,
              "Ultra-long-range 777. Same generation as the 777-300ER."),
    "779": _A("779", "Boeing 777-9", "Boeing", 2025, True,
              "Newest Boeing widebody. Folding wingtips, very large cabin."),
    "388": _A("388", "Airbus A380-800", "Airbus", 2007, True,
              "Double-deck superjumbo. Exceptionally quiet and smooth; ageing airframes and slow boarding."),
    # --- Previous-generation widebodies ---
    "333": _A("333", "Airbus A330-300", "Airbus", 1994, True,
              "Previous-generation widebody. Solid safety record, dated cabin systems."),
    "332": _A("332", "Airbus A330-200", "Airbus", 1998, True,
              "Previous-generation widebody. Common on medium-long routes."),
    "773": _A("773", "Boeing 777-300", "Boeing", 1998, True,
              "Non-ER 777. Older airframes, shorter range."),
    "772": _A("772", "Boeing 777-200", "Boeing", 1995, True,
              "Early 777. Ageing, though the type's safety record is strong."),
    "744": _A("744", "Boeing 747-400", "Boeing", 1989, True,
              "Classic jumbo. Almost entirely retired from passenger service."),
    "748": _A("748", "Boeing 747-8i", "Boeing", 2012, True,
              "Final passenger 747. Quiet, but a shrinking and ageing fleet."),
    "346": _A("346", "Airbus A340-600", "Airbus", 2002, True,
              "Four-engine, fuel-hungry, largely retired. Long taxi and climb."),
    "343": _A("343", "Airbus A340-300", "Airbus", 1993, True,
              "Four-engine legacy widebody. Mostly retired."),
    "764": _A("764", "Boeing 767-400ER", "Boeing", 2000, True,
              "Uncommon stretched 767."),
    "763": _A("763", "Boeing 767-300ER", "Boeing", 1988, True,
              "Long-serving widebody. Airframes are old; narrow 2-3-2 cabin."),
    # --- Narrowbodies (feeder and intra-Europe legs) ---
    "32Q": _A("32Q", "Airbus A321neo", "Airbus", 2017, False,
              "Current-generation narrowbody. Quiet and efficient."),
    "32N": _A("32N", "Airbus A320neo", "Airbus", 2016, False,
              "Current-generation narrowbody."),
    "32A": _A("32A", "Airbus A320 (sharklets)", "Airbus", 2012, False,
              "Late-build A320ceo."),
    "321": _A("321", "Airbus A321", "Airbus", 1994, False,
              "Previous-generation narrowbody. Ubiquitous and dependable."),
    "320": _A("320", "Airbus A320", "Airbus", 1988, False,
              "Previous-generation narrowbody. Ubiquitous and dependable."),
    "319": _A("319", "Airbus A319", "Airbus", 1996, False,
              "Shorter A320 family member."),
    "7M8": _A("7M8", "Boeing 737 MAX 8", "Boeing", 2017, False,
              "Current-generation 737. Grounded worldwide 2019-2020 after two fatal crashes; returned to service following MCAS redesign and regulatory review."),
    "7M9": _A("7M9", "Boeing 737 MAX 9", "Boeing", 2018, False,
              "Stretched MAX. A door-plug separation on a MAX 9 in January 2024 led to a temporary grounding and inspection programme."),
    "7M0": _A("7M0", "Boeing 737 MAX 10", "Boeing", 2025, False,
              "Longest MAX variant."),
    "738": _A("738", "Boeing 737-800", "Boeing", 1998, False,
              "Previous-generation 737. Enormous fleet, very well understood."),
    "739": _A("739", "Boeing 737-900", "Boeing", 2001, False,
              "Stretched 737NG."),
    "73H": _A("73H", "Boeing 737-800 (winglets)", "Boeing", 1998, False,
              "Previous-generation 737 with blended winglets."),
    "223": _A("223", "Airbus A220-300", "Airbus", 2016, False,
              "Modern small narrowbody. Wide seats, large windows, very quiet."),
    "221": _A("221", "Airbus A220-100", "Airbus", 2016, False,
              "Shorter A220. Modern cabin."),
    "318": _A("318", "Airbus A318", "Airbus", 2003, False,
              "Shortest A320-family member. Rare."),
    "73G": _A("73G", "Boeing 737-700", "Boeing", 1998, False,
              "Shorter 737NG. Ageing but well understood."),
    "E70": _A("E70", "Embraer E170", "Embraer", 2004, False,
              "Small regional jet. 2-2 seating, no middle seat."),
    "E90": _A("E90", "Embraer E190", "Embraer", 2005, False,
              "Regional jet. 2-2 seating, no middle seat."),
    "E95": _A("E95", "Embraer E195", "Embraer", 2006, False,
              "Stretched E-Jet. 2-2 seating."),
    "295": _A("295", "Embraer E195-E2", "Embraer", 2019, False,
              "Current-generation E-Jet. Quiet and modern."),
    "290": _A("290", "Embraer E190-E2", "Embraer", 2018, False,
              "Current-generation E-Jet."),
    "AT7": _A("AT7", "ATR 72", "ATR", 1989, False,
              "Turboprop. Short regional hops only; noisier and slower."),
    "DH4": _A("DH4", "De Havilland Dash 8-400", "De Havilland", 2000, False,
              "Turboprop. Short regional hops only."),
    "CR9": _A("CR9", "Bombardier CRJ-900", "Bombardier", 2003, False,
              "Regional jet. Cramped cabin, small overhead bins."),
    "CRK": _A("CRK", "Bombardier CRJ-1000", "Bombardier", 2010, False,
              "Stretched CRJ. Still a narrow single-aisle regional cabin."),
}

# Codes that are aliases for an entry above.
ALIASES = {
    "78X": "781", "35X": "35K", "77X": "779",
    "73J": "739", "73W": "738", "319": "319",
    "M8": "7M8", "M9": "7M9",
}

UNKNOWN = Aircraft(
    code="?", model="Unknown", manufacturer="", intro_year=2005,
    widebody=False, note="Aircraft type not reported by the source.",
)

# Reference year for age scoring. Bumped, not computed from today's date, so
# scores stay reproducible across runs.
REFERENCE_YEAR = 2026

# A type older than this scores 0 on modernity; newer than NEW_YEAR scores 1.
OLD_YEAR = 1990
NEW_YEAR = 2018


# --- Type name -> code -------------------------------------------------------
# Momondo's search payload names the type in prose ("Airbus A350-900") rather
# than as an IATA code, so this is the bridge into the table above. Keys are
# normalised: lowercase, punctuation collapsed to single spaces.

EQUIPMENT_NAMES: dict[str, str] = {
    # Airbus widebodies
    "airbus a350 900": "359",
    "airbus a350 1000": "351",
    "airbus a350": "359",
    "airbus a380 800": "388",
    "airbus a380": "388",
    "airbus a330 300": "333",
    "airbus a330 200": "332",
    "airbus a330 900neo": "339",
    "airbus a330 800neo": "338",
    "airbus a330neo": "339",
    "airbus a330": "333",
    "airbus a340 600": "346",
    "airbus a340 300": "343",
    # Airbus narrowbodies
    "airbus a321neo": "32Q",
    "airbus a321 100 200": "321",
    "airbus a321 sharklets": "321",
    "airbus a321": "321",
    "airbus a320neo": "32N",
    "airbus a320 sharklets": "32A",
    "airbus a320 100 200": "320",
    "airbus a320": "320",
    "airbus a319": "319",
    "airbus a318": "318",
    "airbus a318 a319 a320 a321": "320",
    "airbus a220 300": "223",
    "airbus a220 100": "221",
    # Boeing widebodies
    "boeing 787 10 dreamliner": "781",
    "boeing 787 9 dreamliner": "789",
    "boeing 787 8 dreamliner": "788",
    "boeing 787 dreamliner": "788",
    "boeing 777 300er": "77W",
    "boeing 777 300": "773",
    "boeing 777 200lr": "77L",
    "boeing 777 200 200er": "772",
    "boeing 777 200er": "772",
    "boeing 777 200": "772",
    "boeing 777 9": "779",
    "boeing 747 8": "748",
    "boeing 747 400": "744",
    "boeing 767 400er": "764",
    "boeing 767 300er": "763",
    # Boeing narrowbodies
    "boeing 737 max 8": "7M8",
    "boeing 737 max 9": "7M9",
    "boeing 737 max 10": "7M0",
    "boeing 737 900 winglets": "739",
    "boeing 737 900": "739",
    "boeing 737 800 winglets": "73H",
    "boeing 737 800": "738",
    "boeing 737 700 winglets": "73G",
    "boeing 737 700": "73G",
    # Regional
    "embraer 195 e2": "295",
    "embraer 190 e2": "290",
    "embraer 195": "E95",
    "embraer 190": "E90",
    "embraer 170": "E70",
    "canadair bombardier regional jet 1000": "CRK",
    "canadair bombardier regional jet 900": "CR9",
    "atr 72": "AT7",
    "de havilland dash 8 400": "DH4",
}

# Last resort for a name the table has never seen: pull the model number out
# and rebuild the code. Catches new variants without a code change.
_MODEL_PATTERNS: list[tuple[str, str]] = [
    (r"\ba(3[0-9]{2})\b", "airbus"),
    (r"\b(7[0-9]{2})\b", "boeing"),
]


def code_for_type_name(name: str | None) -> str | None:
    """IATA equipment code for a prose aircraft name, or None if unrecognised.

    None means "the source did not tell us a type we understand", which the
    scorer treats as neutral -- better than pinning it to the wrong airframe.
    """
    if not name:
        return None
    norm = " ".join(re.sub(r"[^a-z0-9]+", " ", str(name).lower()).split())
    if not norm:
        return None
    if norm in EQUIPMENT_NAMES:
        return EQUIPMENT_NAMES[norm]

    # Longest known name that appears in full, e.g. "Airbus A350-900 (Wide-body)".
    for known in sorted(EQUIPMENT_NAMES, key=len, reverse=True):
        if known in norm:
            return EQUIPMENT_NAMES[known]

    for pattern, maker in _MODEL_PATTERNS:
        match = re.search(pattern, norm)
        if not match:
            continue
        digits = match.group(1)
        for code in (digits, f"{digits[0]}{digits[2]}"):
            if code.upper() in AIRCRAFT or code.upper() in ALIASES:
                log.debug("Resolved unknown type %r via %s pattern", name, maker)
                return code.upper()
    return None


def lookup(code: str | None) -> Aircraft:
    """Resolve an IATA equipment code to an Aircraft, tolerating aliases."""
    if not code:
        return UNKNOWN
    key = str(code).strip().upper()
    key = ALIASES.get(key, key)
    return AIRCRAFT.get(key, UNKNOWN)


def modernity_score(code: str | None) -> float:
    """0..1 on type age alone. Unknown types score a neutral 0.5."""
    ac = lookup(code)
    if ac is UNKNOWN:
        return 0.5
    span = NEW_YEAR - OLD_YEAR
    return max(0.0, min(1.0, (ac.intro_year - OLD_YEAR) / span))


def comfort_bonus(code: str | None, leg_hours: float) -> float:
    """Extra credit for a widebody on a long leg, in 0..0.15.

    A 787 on a 90-minute hop is irrelevant; on a 13-hour sector it is the
    single biggest comfort variable after seat class.
    """
    ac = lookup(code)
    if ac is UNKNOWN or not ac.widebody:
        return 0.0
    if leg_hours < 4:
        return 0.0
    return min(0.15, 0.02 * (leg_hours - 3))


def aircraft_score(code: str | None, leg_hours: float = 0.0) -> float:
    """Combined 0..1 score for one aircraft on one leg."""
    return min(1.0, modernity_score(code) + comfort_bonus(code, leg_hours))


def describe(code: str | None) -> str:
    """Short label for the report's aircraft column."""
    ac = lookup(code)
    if ac is UNKNOWN:
        return "Unknown"
    return f"{ac.model} ({ac.intro_year}+)"

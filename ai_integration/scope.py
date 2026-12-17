"""
Scope gate for the SamarthX assistant.

The assistant only answers questions about SamarthX school and employee data.
Anything else ("who is the PM of Goa", "tell me a joke") used to fall through to
n8n + the local LLM, which took minutes and usually ended with "no records found".
``check_scope`` answers those immediately with a polite refusal instead.

``check_region`` refuses questions about places outside Goa ("employees in Pune",
"schools in Maharashtra"). All SamarthX data here is Goa-only, so without this check
the agents would answer such questions with the Goa total, which is wrong.

Used by ``websocket_server.py`` (live chat) and the ``/api/ai-chat`` HTTP fallback
in ``superset_config.py``.
"""

import re
from typing import Optional

# Words that show the question is about data we hold. Mirrors the agents'
# _STAFF_SIGNAL / _SCHOOL_SIGNAL vocabulary plus common dashboard terms.
_DOMAIN_SIGNAL = re.compile(
    r"\b("
    # schools & institutions
    r"schools?|institutions?|colleges?|onboard\w*|udise|"
    r"management|managed|aided|unaided|government|govt|private|"
    r"pre[\s-]?primary|primary|upper\s+primary|secondary|higher\s+secondary|hss|"
    r"icse|cbse|ssc|boards?|levels?|infrastructure|classrooms?|"
    r"districts?|talukas?|clusters?|blocks?|"
    # staff & employees
    r"teachers?|teaching|non[\s-]?teaching|faculty|academic|staff|employees?|workforce|"
    r"clerks?|administrative|principals?|headmasters?|head\s+masters?|hoi|lecturers?|vocational|"
    r"designations?|departments?|joined|joining|retire\w*|"
    r"female|women|woman|male|men|transgender|gender|"
    r"sc|st|obc|caste|social\s+category|general\s+category|"
    r"regular|permanent|confirmed|contract(?:ual)?|temporary|adhoc|guest|experience|"
    # the product itself
    r"samarthx|dashboards?|charts?|kpis?|records?"
    r")\b",
    re.IGNORECASE,
)

_GREETING = re.compile(
    r"^\s*(hi+|hello+|hey+|namaste|good\s+(morning|afternoon|evening)|thanks?|thank\s+you|ok(ay)?)\b[\s!.?]*$",
    re.IGNORECASE,
)

GREETING_MESSAGE = (
    "Hello! I can answer questions about SamarthX school and employee data. "
    "For example: \"How many teachers are in Goa?\" or \"How many government-aided schools are there?\""
)

OUT_OF_SCOPE_MESSAGE = (
    "Sorry, I can't answer that question. I can only help with SamarthX school and employee data. "
    "Try asking something like \"How many teachers are in Goa?\" or \"How many schools are onboarded?\""
)


def check_scope(question: str) -> Optional[str]:
    """Return a ready reply if the question is out of scope, or None if it should be answered."""
    text = (question or "").strip()
    if not text:
        return None
    if _GREETING.match(text):
        return GREETING_MESSAGE
    if _DOMAIN_SIGNAL.search(text):
        return None
    return OUT_OF_SCOPE_MESSAGE


# ── Region gate: the data covers Goa only ────────────────────────────────────

# Indian states and union territories other than Goa, major Indian cities (including
# those near the Goa border), and other countries. Matched as whole words, so language
# words such as "Punjabi" or "Tamil medium" are not caught.
_OUTSIDE_GOA_PLACES = (
    # states and union territories
    "andhra pradesh", "arunachal pradesh", "assam", "bihar", "chhattisgarh", "gujarat", "haryana",
    "himachal pradesh", "jharkhand", "karnataka", "kerala", "madhya pradesh", "maharashtra", "manipur",
    "meghalaya", "mizoram", "nagaland", "odisha", "orissa", "punjab", "rajasthan", "sikkim", "tamil nadu",
    "telangana", "tripura", "uttar pradesh", "uttarakhand", "uttaranchal", "west bengal",
    "andaman", "nicobar", "chandigarh", "dadra", "nagar haveli", "daman", "diu", "delhi", "new delhi",
    "jammu", "kashmir", "ladakh", "lakshadweep", "puducherry", "pondicherry",
    # cities, starting with those near Goa
    "pune", "poona", "mumbai", "bombay", "navi mumbai", "thane", "nagpur", "nashik", "aurangabad",
    "kolhapur", "solapur", "sangli", "satara", "ratnagiri", "sindhudurg", "sawantwadi", "belgaum",
    "belagavi", "karwar", "hubli", "dharwad", "bangalore", "bengaluru", "mysore", "mysuru", "mangalore",
    "mangaluru", "hyderabad", "chennai", "madras", "kolkata", "calcutta", "noida", "gurgaon", "gurugram",
    "ahmedabad", "surat", "vadodara", "baroda", "jaipur", "lucknow", "kanpur", "varanasi", "patna",
    "bhopal", "indore", "raipur", "ranchi", "bhubaneswar", "guwahati", "kochi", "cochin",
    "thiruvananthapuram", "trivandrum", "coimbatore", "madurai", "visakhapatnam", "vijayawada",
    "dehradun", "shimla", "srinagar", "amritsar", "ludhiana", "agra", "prayagraj", "allahabad",
    # other countries
    "pakistan", "china", "nepal", "bangladesh", "sri lanka", "united states", "america", "england",
    "united kingdom", "canada", "australia", "dubai",
)
_OUTSIDE_GOA = re.compile(
    r"\b(" + "|".join(p.replace(" ", r"[\s-]+") for p in sorted(_OUTSIDE_GOA_PLACES, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)

# Questions about many states or the whole country.
_MULTI_REGION = re.compile(
    r"\b(other|all|each|every|different|neighbou?ring)\s+states\b|\b(each|every)\s+state\b|"
    r"\b(all|across|pan|whole|entire)[\s-]+india\b|\ball\s+over\s+india\b|\bnation[\s-]?wide\b|"
    r"\bacross\s+the\s+country\b",
    re.IGNORECASE,
)

# "India" on its own is outside the data, but "Goa, India" is fine.
_INDIA = re.compile(r"\bindia\b", re.IGNORECASE)
_GOA = re.compile(r"\bgoa\b", re.IGNORECASE)

# Places inside Goa: its two districts, 12 talukas and main towns. Used to catch
# "in <place> district/city/taluka/state" for places missing from the list above.
_GOA_PLACES = {
    "goa", "north", "south", "tiswadi", "tiswaddi", "ilhas", "bardez", "pernem", "bicholim", "sattari",
    "satari", "ponda", "mormugao", "marmagao", "murmugao", "salcete", "salcette", "quepem", "sanguem",
    "canacona", "dharbandora", "panaji", "panjim", "margao", "madgaon", "vasco", "mapusa", "curchorem",
    "cuncolim", "valpoi", "sanquelim", "porvorim",
}
_NOT_A_PLACE = {"which", "what", "each", "every", "the", "this", "that", "our", "my", "your", "any", "a", "one", "same", "home", "whole", "entire"}
_NAMED_AREA = re.compile(r"\b(?:in|from)\s+([a-z]+)\s+(?:district|city|taluka|tehsil|state)\b", re.IGNORECASE)


def _region_message(place: str) -> str:
    return (
        f"Sorry, I can't answer that. SamarthX data here covers Goa only, so there are no figures for {place}. "
        "Try asking about Goa, for example \"How many employees are there in Goa?\""
    )


def check_region(question: str) -> Optional[str]:
    """Return a refusal if the question asks about a place outside Goa, or None if it is fine."""
    text = (question or "").strip()
    if not text:
        return None

    m = _OUTSIDE_GOA.search(text)
    if m:
        return _region_message(" ".join(m.group(1).split()).title())

    m = _MULTI_REGION.search(text)
    if m:
        return _region_message("other states or the whole of India")

    if _INDIA.search(text) and not _GOA.search(text):
        return _region_message("India as a whole")

    for m in _NAMED_AREA.finditer(text):
        word = m.group(1).lower()
        if word not in _GOA_PLACES and word not in _NOT_A_PLACE:
            return _region_message(m.group(1).title())

    return None


__all__ = ["check_scope", "check_region", "OUT_OF_SCOPE_MESSAGE", "GREETING_MESSAGE"]

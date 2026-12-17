"""
Scope gate for the SamarthX assistant.

The assistant only answers questions about SamarthX school and employee data.
Anything else ("who is the PM of Goa", "tell me a joke") used to fall through to
n8n + the local LLM, which took minutes and usually ended with "no records found".
``check_scope`` answers those immediately with a polite refusal instead.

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


__all__ = ["check_scope", "OUT_OF_SCOPE_MESSAGE", "GREETING_MESSAGE"]

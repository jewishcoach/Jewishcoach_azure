"""
The client's name and gender for personal address (Dec 2026: the user asked that onboarding take the name and
gender first, and that the coach address the client personally — the volunteer test had gender null for 35 of 37
users, so women were addressed in the masculine, and the coach never used a name).

The name is free text from the profile: it is cleaned before it goes into a prompt.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

NAME_MAX = 30
_BAD = re.compile(r"[^A-Za-z\u00C0-\u024F\u0590-\u05FF '\-]+")  # letters (Latin, Hebrew), space, ' and - only


def clean_name(raw: Optional[str]) -> Optional[str]:
    """A short first name safe to put in a prompt; None when there is nothing usable (empty, an email, a URL)."""
    if not raw or not isinstance(raw, str):
        return None
    if "@" in raw or "http" in raw.lower() or "www." in raw.lower():
        return None  # an email or a link is not a name
    t = _BAD.sub(" ", raw)
    t = re.sub(r"\s+", " ", t).strip(" .,:;'-")
    if not t or not re.search(r"[A-Za-z\u00C0-\u024F\u0590-\u05FF]", t):
        return None
    words = t.split(" ")[:2]  # "רונית כהן" → "רונית כהן"; longer strings are not a name
    t = " ".join(words)[:NAME_MAX].strip()
    return t or None


def stamp(state: Dict[str, Any], gender: Optional[str], name: Optional[str]) -> None:
    """Keep the current gender and name on the state, for the coach and the stage-intro/summary generators."""
    if gender in ("male", "female"):
        state["_user_gender"] = gender
    cleaned = clean_name(name)
    if cleaned:
        state["_user_name"] = cleaned
    else:
        state.pop("_user_name", None)


def name_instruction(name: Optional[str], language: str) -> str:
    """The coach prompt's line about the name: use it at warm moments, not in every message."""
    n = clean_name(name)
    if not n:
        return ""
    if (language or "he").startswith("he"):
        return (f"\n\n**שם:** קוראים למתאמן/ת **{n}**. פנה בשם **לפעמים**, בטבעיות: בהודעה הראשונה, כשמשהו קשה או "
                "חשוב נאמר, במעבר לשלב חדש ובסיום. **לא בכל הודעה** — לכל היותר פעם בכמה הודעות. "
                "השתמש בשם בדיוק כפי שנכתב, בלי כינויי חיבה.")
    return (f"\n\n**Name:** the client's name is **{n}**. Use it **sometimes**, naturally: in the first message, when "
            "something hard or important is said, at a stage transition and at the end. **Not in every message.** "
            "Use the name exactly as written, no nicknames.")


def address_line(state: Dict[str, Any], language: str) -> str:
    """For the stage-intro and insight-card generators: gender of address and the name."""
    he = (language or "he").startswith("he")
    gender = state.get("_user_gender")
    name = clean_name(state.get("_user_name"))
    parts = []
    if gender == "female":
        parts.append("פנה אליה בלשון נקבה (את, תרצי, בחרת)" if he else "The client is a woman.")
    elif gender == "male":
        parts.append("פנה אליו בלשון זכר (אתה, תרצה, בחרת)" if he else "The client is a man.")
    if name:
        own = "שמה" if gender == "female" else "שמו" if gender == "male" else "השם"
        parts.append(f"{own} {name} — אפשר לפנות בשם פעם אחת, לא יותר" if he else f"The client's name is {name} — you may use it once.")
    return ("\n\n" + ("פנייה: " if he else "Address: ") + "; ".join(parts) + ".") if parts else ""

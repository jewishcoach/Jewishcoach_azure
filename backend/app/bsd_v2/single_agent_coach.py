"""
BSD V2 - Single-Agent Conversational Coach

Based on Beni Gal's methodology with emphasis on Shehiya (staying power)
and Clean Language principles.

Unlike V1's multi-layer architecture (router → reasoner → coach → talker),
V2 uses a single LLM call with rich context and clear guidance.
"""

import json
import logging
import asyncio
import time
import os
import re
from typing import Dict, Any, Tuple, Optional, List
from langchain_core.messages import SystemMessage, HumanMessage

from ..bsd.llm import get_azure_chat_llm, get_azure_chat_llm_4o_mini
from .state_schema_v2 import add_message, get_conversation_history
from .prompt_compact import SYSTEM_PROMPT_COMPACT_HE, SYSTEM_PROMPT_COMPACT_EN
from .prompts.prompt_manager import assemble_system_prompt
from .addressee import name_instruction, stamp as stamp_addressee
from .response_schema import CoachResponseSchema
from .station_checkpoint import (
    build_session_flow_prompt_addon,
    consume_session_flow_flags,
    maybe_commit_station_checkpoint,
)

logger = logging.getLogger(__name__)

# Debug logging: BSD_DEBUG=1 enables extra verbose logs (full messages)
BSD_DEBUG = os.getenv("BSD_DEBUG", "0").strip() in ("1", "true", "yes")
# Temporary: set BSD_V2_SAFETY_NET_DISABLED=1 to bypass all Safety Net logic
SAFETY_NET_DISABLED = os.getenv("BSD_V2_SAFETY_NET_DISABLED", "0").strip() in ("1", "true", "yes")

from ..azure_openai_content_filter import (
    ContentFilterBlockedError,
    content_filter_user_message,
    invoke_structured_coach_llm,
    is_content_filter_error,
)
def _bsd_log(tag: str, **kwargs: Any) -> None:
    """Structured log for debugging repetition and stage transitions. Always on."""
    parts = [f"[BSD] {tag}"]
    for k, v in kwargs.items():
        if isinstance(v, str) and len(v) > 120 and not BSD_DEBUG:
            v = v[:117] + "..."
        parts.append(f"{k}={v}")
    logger.info(" | ".join(str(p) for p in parts))


STAGE_EXAMPLES_HE = {
    "S1": [
        {"tags": ["זוגיות", "חיבור"], "text": "משתמש: על הזוגיות שלי | מאמן: מה בזוגיות מעסיק אותך במיוחד?"},
        {"tags": ["מנהיגות", "עבודה"], "text": "משתמש: להיות מנהיג | מאמן: למה אתה מתכוון כשאתה אומר 'להיות מנהיג'?"},
        {"tags": ["לחץ", "שקט"], "text": "משתמש: על השקט הנפשי | מאמן: ספר לי יותר - איפה זה פוגש אותך?"}
    ],
    "S2": [
        {"tags": ["אירוע", "משפחה"], "text": "מאמן: ספר על אירוע אחד ספציפי לאחרונה עם אנשים אחרים שבו הייתה סערה רגשית."},
        {"tags": ["עבודה", "פגישה"], "text": "מאמן: עם מי זה היה, מתי זה קרה, ומה בדיוק קרה שם?"},
        {"tags": ["פנימי", "מחשבה"], "text": "מאמן: אני שומע מחשבה פנימית. בוא ניקח רגע חיצוני של שיחה/אינטראקציה עם מישהו."},
        {"tags": ["מעבר", "דפוס", "התמודדות", "אותנטי"], "text": "מאמן: לאחר שהגדרת על מה תרצה להתאמן, אנחנו עוברים לשלב שבו נכיר את דרכי ההתמודדות האותנטיות שלך. כדי לעשות זאת, אני אבקש ממך לתאר לי סיטואציה, אירוע מחייך שבו פעלת בדרך הרגילה והטיפוסית שלך. ככל שהאירוע יהיה 'טרי' וחי יותר בזיכרונך, כך נוכל להחיות את כל מה שהתרחש בו ולבצע עבודת אימון טובה, מדויקת ועמוקה יותר. המטרה היא שתהיה מצוי כל כולך בתוך חוויית הסיטואציה, כדי שנוכל לזהות דרכה את אופני ההתמודדות האותנטיים שלך. מה שאנחנו מכנים בשם דפוס."}
    ],
    "S3": [
        {"tags": ["רגש", "מה עוד"], "text": "מאמן: מה הרגשת באותו רגע? ... ומה עוד? ... ומה עוד?"},
        {"tags": ["כעס", "תסכול"], "text": "מאמן: מתוסכל... רגשות בדרך כלל לא באים לבד. מה עוד הרגשת שם?"},
        {"tags": ["עלבון", "רגש"], "text": "מאמן: עלבון... ומה עוד?"}
    ],
    "S4": [
        {"tags": ["מחשבה", "משפט"], "text": "מאמן: מה האמירה הפנימית שעברה לך בראש באותו רגע — מה שחשבת לעצמך בפנים, לא בהכרח מה שנאמר בקול?"},
        {"tags": ["אמרתי", "לעצמי"], "text": "מאמן: אם היית שם כתובית פנימית למשפט הזה - מה הייתה הכתובת?"},
        {"tags": ["דיוק", "מילולי"], "text": "מאמן: תן את זה במילים המדויקות שרצו לך בראש."}
    ],
    "S5": [
        {"tags": ["מעשה", "מצוי"], "text": "מאמן: מה עשית בפועל באותו רגע? איך הגבת?"},
        {"tags": ["פעולה"], "text": "מאמן: מה עשית ממש בפועל - לא מה חשבת או הרגשת?"},
    ],
    "S6": [
        {"tags": ["רצוי", "מעשה"], "text": "מאמן: מה היית רוצה לעשות במקום? איך היית רוצה להרגיש? מה לומר לעצמך?"},
        {"tags": ["סיכום", "אישור"], "text": "מאמן: בוא נסכם: באותו רגע [מצוי] והיית רוצה [רצוי]. נכון?"},
    ],
    "S7": [
        {"tags": ["פער", "שם"], "text": "מאמן: איך היית קורא לפער בין מה שעשית לבין מה שרצית?"},
        {"tags": ["ציון", "1-10"], "text": "מאמן: בסולם 1-10, כמה חזק הפער הזה עבורך?"},
        {"tags": ["אמונה", "בחירה"], "text": "מאמן: האם אתה מאמין שאתה יכול לקחת את זה למקום אחר?"},
        {"tags": ["הזדמנות"], "text": "מאמן: האם יש כאן הזדמנות בשבילך? אם כן — מהי ההזדמנות המזומנת כאן בשבילך?"},
        {"tags": ["דיוק"], "text": "מאמן: אם הפער היה מקבל שם קצר של 1-2 מילים, מה השם שלו?"}
    ],
    "S8": [
        {"tags": ["דפוס", "חוזר"], "text": "מאמן: איפה עוד אתה מזהה את אותה תגובה בדיוק?"},
        {"tags": ["דוגמאות", "אישור"], "text": "מאמן: תן לי עוד דוגמה אחת... ועוד אחת. מה חוזר ביניהן?"},
        {"tags": ["ליבה"], "text": "מאמן: המצבים שונים, אבל התגובה דומה - אתה מזהה שזה דפוס שלך?"}
    ],
}

STAGE_EXAMPLES_EN = {
    "S1": [
        {"tags": ["topic"], "text": "Coach: What exactly about this topic do you want to coach on?"},
        {"tags": ["clarify"], "text": "Coach: Tell me more - what do you mean by that?"},
        {"tags": ["focus"], "text": "Coach: What's the specific focus within this general area?"}
    ],
    "S2": [
        {"tags": ["event"], "text": "Coach: Please share one specific recent interpersonal event."},
        {"tags": ["detail"], "text": "Coach: Who was there, when did it happen, and what happened exactly?"},
        {"tags": ["external"], "text": "Coach: Let's move from inner thoughts to an external interaction moment."}
    ],
}


def _normalize_text_for_match(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def _get_relevant_examples(stage: str, user_message: str, language: str, limit: int = 3) -> list[str]:
    """
    Small in-memory example KB retrieval (dictionary-based).
    Scores examples by tag overlap with current user message.
    """
    db = STAGE_EXAMPLES_HE if language == "he" else STAGE_EXAMPLES_EN
    pool = db.get(stage, [])
    if not pool:
        return []

    msg = _normalize_text_for_match(user_message)
    scored = []
    for item in pool:
        tags = item.get("tags", [])
        score = sum(1 for t in tags if t.lower() in msg)
        scored.append((score, item["text"]))

    scored.sort(key=lambda x: x[0], reverse=True)
    selected = [text for _, text in scored[:max(1, limit)]]
    return selected


def _strip_static_examples_from_prompt(prompt: str) -> str:
    """
    Remove bulky static examples/code-fences to keep core BSD instructions.
    We keep rules and stage gates, and inject only relevant dynamic examples per turn.
    """
    lines = prompt.splitlines()
    out = []
    in_code_block = False
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block:
            continue

        # Drop explicit example lines to reduce token load.
        if (
            "דוגמה" in stripped
            or "דוגמא" in stripped
            or stripped.lower().startswith("example")
            or stripped.startswith("✅")
            or stripped.startswith("❌")
        ):
            continue
        out.append(ln)
    return "\n".join(out)


def _build_dynamic_system_prompt(base_prompt: str, stage: str, user_message: str, language: str) -> str:
    """
    Build runtime prompt:
    1) Keep core BSD methodology text.
    2) Inject only the most relevant examples for current stage.
    """
    core = _strip_static_examples_from_prompt(base_prompt)
    k = int(os.getenv("BSD_V2_EXAMPLES_PER_TURN", "3"))
    examples = _get_relevant_examples(stage=stage, user_message=user_message, language=language, limit=k)

    if not examples:
        return core

    if language == "he":
        title = "\n\n# דוגמאות ממוקדות לשלב הנוכחי (נשלפות דינמית)\n"
    else:
        title = "\n\n# Focused examples for current stage (dynamically retrieved)\n"

    example_block = title + "\n".join(f"- {e}" for e in examples)
    return core + example_block


# S12 (spec "כמ"ז בתוך אימון 3+3"): the opening turn asks permission; the answer picks the card (3+3 or the bank)
_KAMAZ_PERMISSION_MARK = "יש לי רשות"
_KAMAZ_DECLINE = re.compile(r"^\s*(?:לא(?:\s|[,.!]|$)|ממש לא|לא עכשיו|לא רוצה|לא בא לי|אני מעדיפ|אעדיף שלא|בוא נדלג|"
                            r"בואי נדלג|נדלג|דלג|אין לי כוח|פחות מתאים)")
_KAMAZ_ACCEPT = re.compile(r"^\s*(?:כן|בטח|ברור|יאללה|בסדר|אוקיי|אוקי|אפשר|בשמחה|נשמע טוב|מוכנ)")


def _kamaz_permission_answer(text: str) -> str:
    """yes / no / question — a question instead of an answer ("למה צריך?") gets one explanation."""
    t = (text or "").strip()
    if _KAMAZ_DECLINE.match(t):
        return "no"
    if "?" in t and not _KAMAZ_ACCEPT.match(t):
        return "question"
    return "yes"


def _s12_update_permission(state: Dict[str, Any], user_message: str) -> None:
    """Before the turn: read the answer to the permission question (the card and the prompt depend on it)."""
    if state.get("current_step") != "S12" or state.get("ux_version", 2) < 3 or state.get("_tool_just_submitted"):
        return
    if state.get("kamaz_permission") in ("yes", "no") or state.get("_stage_opening"):
        return
    last = next((m.get("content") or "" for m in reversed(state.get("messages") or []) if m.get("sender") == "coach"), "")
    if _KAMAZ_PERMISSION_MARK not in last:
        return
    answer = _kamaz_permission_answer(user_message)
    if answer == "question" and state.get("kamaz_permission") == "question":
        answer = "yes"  # asked once and explained — go on
    state["kamaz_permission"] = answer


def _s12_phase(state: Dict[str, Any]) -> str:
    """permission → to_card → post_card (the prompt file for S12)."""
    cd = state.get("collected_data") or {}
    forces = cd.get("forces") if isinstance(cd.get("forces"), dict) else {}
    if forces.get("source"):
        return "post_card"
    if cd.get("kamaz_answers") or state.get("kamaz_permission") in ("yes", "no"):
        return "to_card"
    return "permission"


def _get_system_prompt(
    state: Dict[str, Any],
    user_message: str,
    language: str,
    user_gender: Optional[str] = None,
) -> str:
    """
    Select runtime prompt strategy.
    BSD_V2_PROMPT_MODE=markdown -> modular prompt_manager (default)
    BSD_V2_PROMPT_MODE=compact  -> legacy compact prompt + dynamic examples
    """
    current_step = state.get("current_step", "S1")
    ux_version = state.get("ux_version", 2)
    prompt_mode = os.getenv("BSD_V2_PROMPT_MODE", "markdown").strip().lower()

    if prompt_mode == "compact":
        base_prompt = SYSTEM_PROMPT_COMPACT_HE if language == "he" else SYSTEM_PROMPT_COMPACT_EN
        prompt = _build_dynamic_system_prompt(
            base_prompt=base_prompt,
            stage=current_step,
            user_message=user_message,
            language=language,
        )
        if user_gender:
            if language == "he":
                prompt += "\n\n**מגדר:** המתאמן/ת היא אישה - פנה ב'את'." if user_gender == "female" else "\n\n**מגדר:** המתאמן/ת הוא גבר - פנה ב'אתה'."
            else:
                prompt += f"\n\n**Gender:** Coachee is {user_gender}."
        prompt += name_instruction(state.get("_user_name"), language)
        prompt += build_session_flow_prompt_addon(state, language)
        logger.info("[PROMPT] Using compact mode")
        return prompt

    logger.info("[PROMPT] Using markdown stage mode (ux_v%s)", ux_version)
    assembled = assemble_system_prompt(current_step=current_step, language=language, user_gender=user_gender,
                                       ux_version=ux_version, collected_data=state.get("collected_data"),
                                       s12_phase=_s12_phase(state) if current_step == "S12" and ux_version >= 3 else None)
    # The station-checkpoint instruction (build_station_wrap_instruction) is no longer added: its commit step
    # (maybe_commit_station_checkpoint) is never called, so after 10 minutes every turn told the model to "summarize the
    # floor" and point to a mission card that no UI shows — it drove long recaps at stage transitions
    return assembled + name_instruction(state.get("_user_name"), language) + build_session_flow_prompt_addon(state, language)


# A paradigm is an inner rule ("עדיף לשתוק", "אני חייב...", "אם אדבר זה יחמיר"); a sentence
# with none of these words usually just re-describes the reaction — i.e. the pattern.
_PARADIGM_RULE_WORDS = ("חייב", "צריך", "עדיף", "אסור", "מותר", "אם ", "כדי", "הדרך", "אחרת",
                        "אין טעם", "כדאי", "שווה", "רק כך", "נכון ל", "מוכרח", "אסור לי")


def _reads_as_rule(body: str) -> bool:
    """Inner-rule wording. "אם X — אני מתפוצץ" (if X, I react) describes the pattern, not a rule;
    "אם אגיד — יחמיר" / "אם אני לא תוקף — לא רואים אותי" are rules."""
    words_found = [w for w in _PARADIGM_RULE_WORDS if w in body]
    if words_found == ["כדי"] and re.search(rf"(?<![{_HE}])אני\s+(?!חייב|צריך|מוכרח)[{_HE}]+[^,]*\sכדי", body):
        return False  # "אני שותקת כדי לא ליצור קונפליקט" — the reaction plus its motive, not a rule (expert review)
    if re.match(rf"\s*(?!אני\s)[{_HE}]+\s+(?:זה|זו|אומר|אומרת)\s+(?:לי\s+)?ל[{_HE}]+", body):
        return True  # "כעס זה לצעוק ולצאת", "כעס אומר לי לברוח" — the client's own "ככה זה"
    if any(w in body for w in _PARADIGM_RULE_WORDS if w != "אם "):
        return True
    if "מי ש" in body:  # general-law form: "מי שלוחץ עליי חוטף"
        return True
    if "אם " not in body:
        return False
    parts = re.split(r"\s[—–-]\s|,", body.split("אם ", 1)[1], maxsplit=1)
    if len(parts) == 2:  # "אם <condition> — <consequence>": a pattern only if the consequence is "אני <act>"
        return not re.match(r"\s*(ו?אז\s+)?אני\s", parts[1])
    return not re.search(r"אם (?!אני)\S+[^—–]*?\sאני\s+\S+", body)


# The paradigm is the thought of the act — a rule for how to respond ("עדיף לשתוק", "אני חייב להקשיח"). A fear of the
# outcome alone ("אם אבקש עזרה, ידחו אותי") is not yet the rule (expert): the coach asks for the action rule, once.
_ACTION_RULE_WORDS = ("חייב", "צריך", "עדיף", "אסור", "מותר", "כדאי", "אין טעם", "שווה", "רק כך", "נכון ל", "מוכרח",
                      "הדרך", "אין ברירה")
_S9_ACTION_Q = "חוק הפעולה"
# Plain wording since the Dec 2026 volunteer test ("איזה חוק פנימי…" was met with "לא יודעת"); both are detected
_S9_PLAIN_RULE_Q = "נכון לעשות במצב כזה"
_S9_ACTION_QS = (_S9_ACTION_Q, _S9_PLAIN_RULE_Q)


def _asks_s9_action_rule(text: str) -> bool:
    return any(q in (text or "") for q in _S9_ACTION_QS)
_FEAR_WORDS = re.compile(r"(?:חושש|חוששת|מפחד|מפחדת|פוחד|פוחדת|דואג|דואגת|פחד|חשש)|(?<![\u0590-\u05FF])(?:ו|ש|וש)?אם ")


def _has_action_rule(body: str) -> bool:
    if any(w in body for w in _ACTION_RULE_WORDS):
        return True
    if re.search(r"(?<![\u0590-\u05FF])(?:ולכן|לכן|ואז|אז)\s+\S", body):  # "…ידחו אותי, אז אני שותקת"
        return True
    return bool(re.match(rf"\s*(?!אני\s)[{_HE}]+\s+(?:זה|זו|אומר|אומרת)\s+(?:לי\s+)?ל[{_HE}]+", body) or "מי ש" in body)


def _paradigm_body(paradigm: str) -> str:
    return paradigm.split("—", 1)[-1].strip() if "—" in paradigm else paradigm.replace("ככה זה אצלי", "").strip(" :")


def _s9_fear_paradigm(state: Dict[str, Any]) -> bool:
    body = _paradigm_body(str((state.get("collected_data") or {}).get("paradigm") or ""))
    return bool(body) and not _has_action_rule(body) and bool(_FEAR_WORDS.search(body))


def _s9_fear_only(state: Dict[str, Any]) -> bool:
    """The paradigm states only the feared outcome, and the action-rule question was not asked yet."""
    if not _s9_fear_paradigm(state):
        return False
    return not any(_asks_s9_action_rule(m.get("content") or "") for m in (state.get("messages") or [])
                   if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S9")


def _build_v3_paradigm_hint(state: Dict[str, Any], language: str) -> str:
    """S9 (once, before the trigger question): flag a 'ככה זה אצלי' that reads like the pattern."""
    if state.get("current_step") != "S9" or state.get("_s9_paradigm_hint_given"):
        return ""
    cd = state.get("collected_data") or {}
    paradigm = str(cd.get("paradigm") or "")
    if not paradigm or (cd.get("stance") or {}).get("activation_trigger"):
        return ""
    body = paradigm.split("—", 1)[-1] if "—" in paradigm else paradigm.replace("ככה זה אצלי", "")
    if _reads_as_rule(body) or _s9_fear_paradigm(state):
        return ""
    state["_s9_paradigm_hint_given"] = True
    if language != "he":
        return ("\n\n**System check (S9):** the paradigm the user wrote has no inner-rule wording (must / better / if… then) — "
                "it likely re-describes the reaction (the pattern). Run the pattern test: correct the floor gently and ask ONE "
                "deepening question about the hidden rule. Do NOT ask the trigger question in this turn.")
    return ("\n\n**בדיקת מערכת (S9):** ב'ככה זה אצלי' שהמשתמש כתב **עוד אין כלל** — מה 'נכון' לעשות (חייב / צריך / עדיף / "
            "אם… אז); סביר שהוא מתאר את מה שהוא עושה (הדפוס). **אל תגיד לו שטעה, ואל תשתמש מולו במילים 'דפוס', 'פרדיגמה', "
            "'חוק פנימי' או 'בשטח'.** שקף בחום את מה שכתב, במשפט קצר, ושאל **שאלה פתוחה אחת**, בלי להציע אפשרויות: "
            "\"ומה אתה אומר לעצמך שם — מה נכון לעשות במצב כזה?\" **אל תשאל את שאלת הטריגר בתור הזה.**")


# Spans the coach quotes on purpose in the client's own first-person words (S4 thought, S9 paradigm, S13 declaration)
_QUOTED_SPAN = re.compile(r'"[^"\n]*"|„[^“”\n]*[“”]|“[^”\n]*”|(?:(?<=\s)|^)\'[^\'\n]{2,}?\'(?=[\s.,;:!?—–-]|$)')
_HE = r"\u0590-\u05FF"
# The client's first-person words pasted into the coach's own sentences ("כפי שהיית רוצה להיות עם בעלי")
_FIRST_TO_SECOND = [
    (re.compile(rf"(?<![{_HE}])בעלי(?![{_HE}])(?!\s+(?:ה|חיים))"), "בעלך"),
    (re.compile(rf"(?<![{_HE}])אשתי(?![{_HE}])"), "אשתך"),
    (re.compile(rf"(?<![{_HE}])אחותי(?![{_HE}])"), "אחותך"),
    (re.compile(rf"(?<![{_HE}])חמותי(?![{_HE}])"), "חמותך"),
    (re.compile(rf"(?<![{_HE}])((?:אמא|אבא|הבוס|המנהל|המנהלת|הבת|הבן|הילדים|הנכדים|ההורים|בן הזוג|בת הזוג|החבר|החברה|המשפחה)) שלי(?![{_HE}])"), r"\1 שלך"),
]
# gpt-4.1-mini sometimes emits Arabic look-alike letters inside Hebrew words ("אצلك" for "אצלך") — never valid here
_ARABIC_LOOKALIKE = {"ل": "ל", "ك": "ך", "ن": "נ", "م": "מ", "ه": "ה", "و": "ו", "ي": "י", "ا": "א", "ر": "ר", "ت": "ת"}
_ARABIC_IN_HEBREW = re.compile(rf"[{_HE}][\u0600-\u06FF]+|[\u0600-\u06FF]+[{_HE}]")


def _fix_arabic_lookalikes(text: str) -> str:
    def repl(m: re.Match) -> str:
        out = "".join(_ARABIC_LOOKALIKE.get(ch, ch) for ch in m.group(0))
        return out[:-1] + {"כ": "ך", "מ": "ם", "נ": "ן", "פ": "ף", "צ": "ץ"}.get(out[-1], out[-1]) if out else out
    return _ARABIC_IN_HEBREW.sub(repl, text or "")


_MASC_TO_FEM = [
    (re.compile(rf"(?<![{_HE}])השלם כל משפט"), "השלימי כל משפט"),  # S12 "yes" note, copied verbatim
    (re.compile(rf"(?<![{_HE}])תבחר(?![{_HE}])"), "תבחרי"),  # "בכרטיס שמתחת תבחר 6…" (S12 note, copied verbatim)
    (re.compile(rf"(?<![{_HE}])בוא(?=\s+נ)"), "בואי"),  # "בוא נסכם" → "בואי נסכם" (templates are written for men)
    (re.compile(rf"(?<![{_HE}])(כש|ש)?את\s+חי(?![{_HE}])"), r"\1את חיה"),  # "כשאת חי מתוך האמונה" (S10 template)
    # fixed phrases of the per-turn notes, written in the masculine and copied as is
    (re.compile(rf"(?<![{_HE}])תרים את המבט"), "תרימי את המבט"),
    (re.compile(rf"(?<![{_HE}])(ו?)ספר לי על"), r"\1ספרי לי על"),
    (re.compile(rf"(?<![{_HE}])תחזור רגע"), "תחזרי רגע"),
    (re.compile(rf"(?<![{_HE}])תדמיין"), "תדמייני"),
    (re.compile(rf"(?<![{_HE}])(ו?)איך תעמוד מול"), r"\1איך תעמדי מול"),
    (re.compile(rf"(?<![{_HE}])שאתה תופס מולם"), "שאת תופסת מולם"),
    (re.compile(rf"(?<![{_HE}])(ו?)איך היית מנסח(?![{_HE}])"), r"\1איך היית מנסחת"),
    (re.compile(rf"(?<![{_HE}])מה אתה עושה בדרך כלל"), "מה את עושה בדרך כלל"),
    (re.compile(rf"(?<![{_HE}])ואתה מוביל מכאן"), "ואת מובילה מכאן"),
    (re.compile(rf"(?<![{_HE}])איך אתה רואה את עצמך"), "איך את רואה את עצמך"),
    # "צודק, זה באמת יצא חפרני" to a woman — only where it addresses her (message/sentence start, "את צודק"), not "הוא צודק"
    (re.compile(rf"(^|[.!?:\n]\s*|(?<![{_HE}])את\s+)צודק(?![{_HE}])"), r"\1צודקת"),
]

# S8: the pattern is the reaction only — a motive clause ("כדי להימנע…", "מתוך פחד ש…") belongs to the
# paradigm (expert review). Trimmed from the stored pattern so the S9 card, the chain and the request don't carry it.
# "מפחד"/"מחשש" alone is often the feeling inside the reaction ("אני מפחד להיפגע… ולכן שותק") — a motive only as "מפחד ש…"
_PATTERN_MOTIVE = re.compile(rf"\s*,?\s*(?<![{_HE}])(?:כדי|כי|מתוך פחד|מתוך חשש|מפחד ש|מחשש ש|בגלל)\s?[^,.;—–]*")
# …and neither is its emotional result ("…, וזה גורם לך להרגיש קטנה ומתוסכלת") — the pattern is the action alone (p.14)
_PATTERN_RESULT = re.compile(rf"\s*,?\s*(?<![{_HE}])(?:(?:אבל|ובסוף|בסוף|ואז)\s+)*ו?(?:זה|מה ש)\s+(?:גורם\s+ל(?:י|ך|ו|ה)\b|פוגע|מוביל|משאיר)[^.;—–]*")


_PATTERN_LEADING_CAUSE = re.compile(r"^.*?,?\s*(?<![\u0590-\u05FF])(?:ולכן|לכן|אז)\s+")
_PATTERN_FEELING = re.compile(rf"\s*,?\s*(?<![{_HE}])ו(?:מרגיש|מרגישה|נשאר מרגיש|נשארת מרגישה)\s+[^,.;—–]*")


def _strip_pattern_motive(pattern: str) -> str:
    body = re.sub(r"^\s*הדפוס שלי (?:הוא|זה)\s+", "", pattern)
    # "אני מפחדת להביע את עצמי, ולכן אני שותקת" → "אני שותקת" — only when the opening part is the fear/worry (the cause);
    # "אני נמנע מלהביע…, ולכן נשאר שקט" is reaction on both sides and stays
    m = _PATTERN_LEADING_CAUSE.match(body)
    if m and re.search(r"(?:מפחד|מפחדת|חושש|חוששת|דואג|דואגת|פוחד|פוחדת)", m.group(0)):
        after_cause = body[m.end():]
        if len(after_cause.split()) >= 2:
            body = after_cause
    trimmed = _PATTERN_FEELING.sub("", _PATTERN_RESULT.sub("", _PATTERN_MOTIVE.sub("", body))).strip(" ,.;—–")
    # a connector left hanging by the cut ("…שלי, אבל בסוף")
    trimmed = re.sub(rf"[\s,]*(?<![{_HE}])(?:אבל|ובסוף|בסוף|ואז|אז)$", "", trimmed).strip(" ,.;—–")
    return trimmed if len(trimmed.split()) >= 2 else pattern


_PATTERN_REFLECTION = re.compile(r"((?:הדפוס|התגובה) שלך\s*(?:הוא\s+|היא\s+)?[—–-]?\s*)(.+?)(?=\s[—–]\s|[.?!\n]|$)")
_PATTERN_SENTENCE = re.compile(r"[^.?!\n]*הדפוס שלך[^.?!\n]*[.!]\s*")


# The infinitive built from the client's present form — "נמנעת" → "לנמנע", "מתכווצת" → "למתכווץ" (seen: "הדפוס שלך הוא
# לנמנע…"). Only the head word of the pattern, which is always the verb.
_NIFAL_EXCEPTIONS = {"לנדנד", "לנפנף", "לנקנק", "לנצנץ"}


def _fix_infinitive(word: str) -> str:
    m = re.fullmatch(r"(ו?)לנ([^\Wויה\d_]{3})([,.]?)", word)
    if m and f"לנ{m.group(2)}" not in _NIFAL_EXCEPTIONS:
        return f"{m.group(1)}להי{m.group(2)}{m.group(3)}"
    m = re.fullmatch(r"(ו?)למת([^\W\d_]{3,})([,.]?)", word)
    if m:
        return f"{m.group(1)}להת{m.group(2)}{m.group(3)}"
    return word


def _fix_pattern_infinitive(pattern: str) -> str:
    head, _, rest = (pattern or "").strip().partition(" ")
    return (_fix_infinitive(head) + (" " + rest if rest else "")) if head else pattern


def _strip_motive_in_pattern_reflection(coach_message: str, formulated: bool = True) -> str:
    """The coach's "הדפוס שלך — <pattern>" sentence (S8 close, S9 card intro) echoed the client's motive and the arenas
    ("…מתוך חשש…, גם בעבודה וגם בבית"), also as "הדפוס שלך הוא …". Before the client formulated the pattern himself
    the sentence is dropped: the coach declared it for him and then asked (booklet p.14 — the client formulates)."""
    if not formulated and "?" in coach_message:
        coach_message = _PATTERN_SENTENCE.sub("", coach_message).strip() or coach_message
    coach_message = _PATTERN_REFLECTION.sub(
        lambda m: m.group(1) + _strip_pattern_arenas(_strip_pattern_motive(m.group(2))), coach_message, count=1)
    # the fixed confirmation (expert): "הדפוס שלך הוא ל…" — not "הדפוס שלך — ל…" / "הדפוס שלך: ל…"; never inside a
    # sentence ("זיהינו את הדפוס שלך — …" became "זיהינו את הדפוס שלך הוא …")
    coach_message = re.sub(r"(?<!את )הדפוס שלך\s*[—–:-]\s*(?=ל)", "הדפוס שלך הוא ", coach_message, count=1)
    return re.sub(r"(הדפוס שלך(?: הוא)?\s*[—–:-]?\s*)(\S+)", lambda m: m.group(1) + _fix_infinitive(m.group(2)), coach_message, count=1)


_FEM_BELIEVE = re.compile(rf"(?<![{_HE}])אני מאמין ש")


def _feminize_stances(cd: Dict[str, Any]) -> None:
    """Stored stance sentences for a woman read "אני מאמינה ש…" (they are quoted back and enter the request)."""
    stance = cd.get("stance")
    if isinstance(stance, dict):
        for k in ("reality_belief", "short"):
            if isinstance(stance.get(k), str):
                stance[k] = _FEM_BELIEVE.sub("אני מאמינה ש", stance[k])
    if isinstance(cd.get("renewal_belief"), str):
        cd["renewal_belief"] = _FEM_BELIEVE.sub("אני מאמינה ש", cd["renewal_belief"])


def _fix_addressee(coach_message: str, user_gender: Optional[str], language: str) -> str:
    """Deterministic net for two frequent slips on the prod model: first-person possessives copied from the
    client into the coach's sentences, and masculine 'בוא נ…' to women. Quoted spans are left as written."""
    if language != "he" or not coach_message:
        return coach_message
    coach_message = _fix_arabic_lookalikes(coach_message)
    if user_gender == "female":
        # her stance sentence, quoted or not — the templates say "אני מאמין ש…" and the model kept the masculine
        coach_message = _FEM_BELIEVE.sub("אני מאמינה ש", coach_message)
    rules = _FIRST_TO_SECOND + (_MASC_TO_FEM if user_gender == "female" else [])
    out, pos = [], 0
    for m in list(_QUOTED_SPAN.finditer(coach_message)) + [None]:
        end = m.start() if m else len(coach_message)
        seg = coach_message[pos:end]
        for rx, repl in rules:
            seg = rx.sub(repl, seg)
        out.append(seg)
        if m:
            out.append(m.group(0))
            pos = m.end()
    return "".join(out)


# Bold markup inside a Hebrew word in a template ("מה ה**אמירה הפנימית**") came back as control characters plus a stray
# digit ("ה\x173אמירה הפנימית\x187", even ANSI "[1m") in 43 of 2,415 coach messages — never valid in a reply
_CONTROL_ARTIFACT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+(?:\[\d{1,2}m)?\d?")


def _sanitize_coach_message(coach_message: str) -> str:
    """Remove model artifacts like role prefixes and control characters from user-facing message."""
    if not isinstance(coach_message, str):
        return coach_message
    # a bold-markup artifact (control chars + a digit / ANSI code) sits inside a word — drop it; a bare control char
    # stood where a line break was ("…התגובה שלךכשאתה מסתכל", Dec 2026) — keep the words apart
    cleaned = _CONTROL_ARTIFACT.sub(
        lambda m: "" if re.search(r"\d|\[\d{1,2}m", m.group(0)) else " ", coach_message).strip()
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    if cleaned.startswith("מאמן:"):
        cleaned = cleaned.replace("מאמן:", "", 1).strip()
    if cleaned.startswith("Coach:"):
        cleaned = cleaned.replace("Coach:", "", 1).strip()
    # "וצרך בשייכות" — the defective spelling the model writes for the nature forces ("צורך ב…")
    cleaned = re.sub(rf"(?<![{_HE}])(ו?ה?)צרך ב", r"\1צורך ב", cleaned)
    return cleaned


async def warm_prompt_cache(language: str = "he", steps: tuple = ("S0", "S1")) -> None:
    """
    Pre-warm Azure prompt cache for new conversations.
    Call when user opens/creates a conversation - before first message.
    Runs minimal LLM requests so the next real request hits cache.

    Off by default (BSD_V2_PROMPT_WARMUP=1 to enable): it warmed S0/S1 (which V3 skips) without the coach's
    tool schema, so its prefix never matched a real call — ~13K tokens of the shared Azure quota per new
    conversation for nothing. Real traffic keeps the shared prefix warm.
    """
    if os.getenv("BSD_V2_PROMPT_WARMUP", "0").strip() != "1":
        return
    try:
        # Same deployment as handle_conversation (4o mini) so TLS pool / routing match real coach calls.
        llm = get_azure_chat_llm_4o_mini()
        cache_key_prefix = os.getenv("AZURE_OPENAI_PROMPT_CACHE_KEY_PREFIX", "bsd_v2_markdown_prompt")
        from .state_schema_v2 import create_initial_state
        from .prompts.prompt_manager import assemble_system_prompt

        async def _warm_one(step: str) -> None:
            state = create_initial_state("warmup", "warmup", language)
            state["current_step"] = step
            state["saturation_score"] = 0.0
            placeholder = "כן" if language == "he" else "yes"
            context = build_conversation_context(state, placeholder, language)
            system_prompt = assemble_system_prompt(step, language)
            messages = _coach_messages(system_prompt, context)
            cache_key = f"{cache_key_prefix}:main_coach:{language}:{step}"
            _ = await _ainvoke_with_prompt_cache(llm, messages, cache_key=cache_key)
            logger.info(f"[BSD V2] Prompt cache warmed: {cache_key}")

        await asyncio.gather(*[_warm_one(s) for s in steps])
    except Exception as e:
        logger.warning(f"[BSD V2] Prompt cache warm-up failed: {e}")


async def _ainvoke_with_prompt_cache(llm, messages, cache_key: str):
    """
    Invoke Azure OpenAI with prompt_cache_key when supported.
    Falls back automatically for deployments/API versions that reject the param.
    """
    try:
        return await llm.ainvoke(messages, prompt_cache_key=cache_key)
    except Exception as cache_exc:
        err = str(cache_exc).lower()
        unsupported_cache_param = (
            "prompt_cache_key" in err
            or "unrecognized request argument" in err
            or "unknown parameter" in err
            or "additional properties are not allowed" in err
            or "unexpected keyword argument" in err
        )
        if unsupported_cache_param:
            logger.warning(
                "[BSD V2] prompt_cache_key unsupported; retrying without it. error=%s",
                cache_exc,
            )
            return await llm.ainvoke(messages)
        raise


def _safe_get_topic_from_collected(collected_data: Any) -> str:
    """Safely extract topic from collected_data - handles dict, str, or invalid types."""
    if collected_data is None:
        return ""
    if isinstance(collected_data, str):
        return collected_data
    if isinstance(collected_data, dict):
        return collected_data.get("topic") or ""
    return ""


def _check_gate_met(current_step: str, cd: Dict[str, Any]) -> str | None:
    """Check if collected_data already satisfies the gate for current_step.
    Returns the next step if gate is met, None otherwise.

    This is the AUTHORITATIVE gate check — the backend uses it to advance
    stages deterministically, regardless of what the LLM outputs for current_step.
    The LLM's step is advisory; this function decides."""
    if current_step == "S3" and cd.get("emotions"):
        return "S4"
    if current_step == "S4" and cd.get("thought"):
        return "S5"
    if current_step == "S5" and cd.get("action_actual"):
        return "S6"
    if current_step == "S6" and cd.get("action_desired") and (cd.get("emotion_desired") or cd.get("thought_desired")):
        return "S7"
    # S7→S8: require deep exploration (not just card data).
    # gap_booklet_moves tracks which questions were explored in depth.
    if current_step == "S7" and cd.get("gap_name") and cd.get("gap_score"):
        moves = cd.get("gap_booklet_moves") or []
        if "belief" in moves and "opportunity" in moves:
            return "S8"
    if current_step == "S8" and cd.get("pattern"):
        return "S9"
    if current_step == "S9" and cd.get("paradigm"):
        return "S10"
    if current_step == "S10":
        stance = cd.get("stance") or {}
        if isinstance(stance, dict) and stance.get("reality_belief"):
            return "S11"
    if current_step == "S11":
        stance = cd.get("stance") or {}
        if isinstance(stance, dict) and stance.get("gains") and stance.get("losses"):
            return "S12"
    return None


# V3: a macro-stage may only complete once its card data exists — otherwise the
# stage-complete screen would replace the card (e.g. S14→S15 before the commitment card).
_V3_STAGE_COMPLETE_REQUIRES = {
    "S8": ("pattern",),
    "S11": ("stance", "gains"),
    "S12": ("forces", "source"),
    "S13": ("renewal",),
    "S15": ("commitment",),
}


def _drop_premature_vision(state: Dict[str, Any], old_step: str) -> None:
    """The vision comes from the client's answer in S14. The model filled `vision` already in S13 (it copied the new
    stance), and at the S14 opening the coach saw a vision, summarized it and skipped the stage (4/5 on a real turn)."""
    if old_step in ("S12", "S13") or (old_step == "S14" and state.get("_stage_opening")):
        (state.get("collected_data") or {}).pop("vision", None)


def _block_v3_backward_step(state: Dict[str, Any], internal_state: Dict[str, Any], old_step: str) -> None:
    """V3: the step never moves back. The backward block lives in the Safety Net, which can be disabled
    (BSD_V2_SAFETY_NET_DISABLED); at a stage opening the model once returned S11 from S12 and the balance card
    looped 8 times."""
    def num(step: str) -> int:
        try:
            return int(str(step).replace("S", ""))
        except ValueError:
            return -1
    new_step = state.get("current_step", old_step)
    if num(old_step) >= 2 and 0 <= num(new_step) < num(old_step):
        logger.warning(f"[BSD V3] Blocked backward step {old_step}→{new_step}")
        state["current_step"] = old_step
        internal_state["current_step"] = old_step


_S15_MAX_POST_CARD_TURNS = 4


def _drop_trailing_questions(text: str) -> str:
    """The message without its closing question(s) — paragraphs first, then sentences; '' when nothing would be left."""
    paras = [p for p in (text or "").strip().split("\n") if p.strip()]
    while paras and "?" in paras[-1].rstrip()[-3:]:
        paras = paras[:-1]
    if paras and len(paras) > 0 and "?" not in "\n".join(paras).rstrip()[-3:]:
        return "\n".join(paras).strip()
    sentences = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    while sentences and "?" in sentences[-1].rstrip()[-3:]:
        sentences = sentences[:-1]
    return " ".join(sentences).strip()


def _s15_close_now(state: Dict[str, Any]) -> bool:
    """S15 ends after the closing story (Dec 2026 volunteer test: 5-6 more questions after "ואתה מוביל מכאן"), and at
    most _S15_MAX_POST_CARD_TURNS coach turns after the coaching-request card ("מה תעשה בפעם הבאה?" asked twice)."""
    if state.get("current_step") != "S15":
        return False
    if state.get("_s15_closing_given"):
        return True
    if not (state.get("collected_data") or {}).get("commitment"):
        return False
    turns = sum(1 for m in (state.get("messages") or []) if m.get("sender") == "coach"
                and (m.get("internal_state") or {}).get("current_step") == "S15")
    return turns >= _S15_MAX_POST_CARD_TURNS


def _apply_v3_stage_complete_guards(state: Dict[str, Any], internal_state: Dict[str, Any]) -> None:
    from .stage_intro_schema import MACRO_STAGE_END_STEPS
    step = state.get("current_step", "")
    cd = state.get("collected_data") or {}
    # Mid-macro completion signal (e.g. at S9) shows no screen but silences the gate — drop it
    if internal_state.get("stage_ready_to_complete") and step not in MACRO_STAGE_END_STEPS.values():
        logger.info(f"[BSD V3] Ignoring stage_ready_to_complete at {step} — not a macro-stage end step")
        internal_state["stage_ready_to_complete"] = False
    # Any stage: never open the stage-complete screen under an open question or request (Nov 15: "ספר לי על מה
    # שעשית שם" under the screen; Nov 16 probe: S15 closed and asked "מה מתוך זה תלוי בך?" in one turn). Cap 6 turns.
    if internal_state.get("stage_ready_to_complete"):
        last = next((m.get("content") or "" for m in reversed(state.get("messages") or []) if m.get("sender") == "coach"), "")
        turns = sum(1 for m in (state.get("messages") or []) if m.get("sender") == "coach"
                    and (m.get("internal_state") or {}).get("current_step") == step)
        if _open_request(last) and turns < 6:
            logger.info(f"[BSD V3] {step}: holding stage completion — the coach's message is still asking")
            internal_state["stage_ready_to_complete"] = False
            return
    required = _V3_STAGE_COMPLETE_REQUIRES.get(step)
    if internal_state.get("stage_ready_to_complete") and required:
        value: Any = cd
        for key in required:
            value = value.get(key) if isinstance(value, dict) else None
        if not value:
            logger.info(f"[BSD V3] Blocked stage_ready_to_complete at {step} — card data {'.'.join(required)} missing")
            internal_state["stage_ready_to_complete"] = False
            return
    # S13: an action-only choice gets the stance question first; never complete under an open question
    if step == "S13" and internal_state.get("stage_ready_to_complete"):
        last = next((m.get("content") or "" for m in reversed(state.get("messages") or []) if m.get("sender") == "coach"), "")
        s13_turns = sum(1 for m in (state.get("messages") or [])[-10:] if m.get("sender") == "coach"
                        and (m.get("internal_state") or {}).get("current_step") == "S13")
        if s13_turns < _S13_MAX_TURNS and ("?" in last or _s13_stance_question_pending(state)):
            logger.info("[BSD V3] S13: holding stage completion — stance question pending or open")
            internal_state["stage_ready_to_complete"] = False
            return
    # S12 anti-loop: card is full and the coach already reflected it — close the stage
    if step == "S12" and not internal_state.get("stage_ready_to_complete"):
        forces = cd.get("forces") or {}
        if len(forces.get("source") or []) >= 6 and len(forces.get("nature") or []) >= 6:
            # Count coach turns since the card was filled (the card turn = 1; one placement question allowed)
            state["_s12_post_card_turns"] = state.get("_s12_post_card_turns", 0) + 1
            if state["_s12_post_card_turns"] >= 3:
                logger.info("[BSD V3] S12: full card + %d coach turns → forcing stage_ready_to_complete", state["_s12_post_card_turns"])
                internal_state["stage_ready_to_complete"] = True


# S15: the result must be in the client's hands (booklet; expert review) — "פחות ריבים", "שהוא יקשיב" depend on others.
_OTHERS_ACT = re.compile(rf"(?<![{_HE}])(?:ש?(?:הוא|היא|הם|הן|אשתי|בעלי|הבוס|הילדים|בן הזוג|בת הזוג|אחרים|אנשים))\s+(?:לא\s+)?(?:[יתנ][{_HE}]{{2,}}|מ[{_HE}]{{3,}})")
_RELATIONAL_OUTCOME = re.compile(r"(?:פחות|בלי|אין)\s+(?:ריבים|ויכוחים|מריבות|צעקות|מתחים)|שקט בבית|ש?יקשיב|ש?יעריכו?|ש?יבינו|ש?יכבדו|ש?יגיבו?|ש?יפסיקו?|ש?ישתנו?")
_SELF_ACT = re.compile(rf"(?<![{_HE}])(?:אני|בעצמי|אסיים|אגיד|אדבר|אומר|אעצור|אשאל|אבקש|אבטא|אשתף|אקשיב|אצא|אחזור|אעשה|אנשום|אשמור|אבחר|אפעל|אציע|אכתוב|אתקשר|אפנה|אגיב)(?![{_HE}])")


_RECEIVE_FROM_OTHERS = re.compile(rf"(?<![{_HE}])[וש]?(?:אקבל|מקבל|מקבלת|לקבל|יקשיבו)(?![{_HE}])|הקשבה מ|משוב|הערכה מ")


_CONDITION_CLAUSE = re.compile(rf"(?:(?<![{_HE}])(?:בפעם הבאה|בכל פעם|כל פעם|גם)\s+ש|(?<![{_HE}])(?:כש|כאשר|אם|אחרי ש|לפני ש))"
                               rf"[^,—–\-.]*?(?=[,—–\-.]|$)")
# an empty or vague result (Nov 16 probe: "כן" and "להרגיש יותר טוב" closed the process, 2/2 each)
_VAGUE_RESULT = re.compile(r"להרגיש|ארגיש|רגוע|יותר טוב|להשתפר|אשתפר|שיהיה טוב|שקט פנימי|להיות שמח|מאושר")
_HEDGE = re.compile(rf"(?<![{_HE}])[וש]?(?:אנסה|אשתדל|ננסה|נשתדל|אולי|מנסה|לנסות|אשאף)(?![{_HE}])")
# questions after the request card; their answer updates only the result (marker phrases)
_S15_RESULT_QUESTIONS = ("תלוי בך", "מה אתה מתחייב", "מה את מתחייבת", "באיזו זירה", "איך תדע")


def _result_issue(result: str, names: tuple = ()) -> str:
    """One booklet requirement the result misses (p.9, 37): in his hands, a committed step, one real arena —
    and first of all, a result at all, measurable."""
    if _is_empty_answer(result or "") or len(re.findall(rf"[{_HE}a-zA-Z]+", result or "")) <= 1:
        return "empty"
    if _result_depends_on_others(result, names):
        return "others"
    if _HEDGE.search(result or ""):
        return "hedge"
    if _VAGUE_RESULT.search(result or "") and not _SELF_ACT.search(result or ""):
        return "vague"
    arenas = [a for a, words in _ARENA_WORDS.items() if any(w in (result or "") for w in words)]
    return "two_arenas" if len(arenas) >= 2 else ""


def _result_depends_on_others(result: str, names: tuple = ()) -> bool:
    """`names`: people the client named in the conversation — "ואיתי מגיב בשיחה" is the partner acting, like "שהוא יקשיב"."""
    if not result:
        return False
    # Nov 16 probe: "בפעם הבאה שהיא תעיר לי מול הילדים — אגיד לה בשקט…" got "מה מתוך זה תלוי בך" (3/3): "שהיא תעיר" is
    # the situation, his action is the result. Drop condition clauses before looking for the other person acting.
    result = _CONDITION_CLAUSE.sub(" ", result)
    if _OTHERS_ACT.search(result) or _RECEIVE_FROM_OTHERS.search(result):
        return True
    for name in names:
        # "ואיתי מגיב" / "כדי שנועה תקשיב" / ", דני יבין" — not a condition like "בפעם הבאה שנועה תדבר…, אסביר"
        if re.search(rf"(?:^|,\s*|\sו|\sכדי\sש){re.escape(name)}\s+(?:לא\s+)?(?:[יתנ][{_HE}]{{2,}}|מ[{_HE}]{{3,}})", result):
            return True
    return bool(_RELATIONAL_OUTCOME.search(result)) and not _SELF_ACT.search(result)


def _people_names(cd: dict) -> tuple:
    """First words of the people in the event card ("עם איתי, בעלי") and entities.people."""
    candidates = list((cd.get("entities") or {}).get("people") or [])
    m = re.search(r"(?:^| — )עם ([^—]+?)(?: — |$)", cd.get("event_description") or "")
    if m:
        candidates.append(m.group(1))
    names = []
    for person in candidates:
        first = re.split(r"[\s,()\-–—]+", str(person).strip())[0] if str(person).strip() else ""
        if len(first) >= 2 and re.fullmatch(rf"[{_HE}]+", first) and first not in names:
            names.append(first)
    return tuple(names)


# S9→S10 only once the coach asked the root question (where the rule comes from). A paradigm-deepening question
# ("איזה חוק פנימי…?") still belongs to S9 — leaving on it made S10 file the refined rule as the belief.
_ROOT_QUESTION_MARKERS = ("תפיסה", "על העולם", "על החיים", "על אנשים", "נולד", "יודע על", "יודעת על")
_S9_MAX_TURNS = 4


def _asks_root_question(coach_text: str) -> bool:
    return "?" in coach_text and any(w in coach_text for w in _ROOT_QUESTION_MARKERS)


# S10: the answer to the root question often restates the rule ("למדתי שעדיף לשתוק") — that is not the belief —
# and often already tells the origin ("גדלתי בבית ש…") — then "מאיפה זה מגיע?" is a re-ask.
_ORIGIN_MARKERS = ("גדלתי", "בילדות", "כשהייתי", "ההורים", "אבא שלי", "אמא שלי", "בבית ", "מגיל", "בית הספר",
                   "כילד", "כילדה", "במשפחה")
_S10_BELIEF_FOLLOWUP = "למשפט הזה להיות נכון"  # was "לחוק הזה" — jargon to the client (Dec 2026); detection also matches "מה אתה יודע על"
_RULE_STOPWORDS = {"אני", "את", "לא", "זה", "של", "עם", "על", "כי", "אם", "מה", "הוא", "היא", "גם", "רק", "יותר",
                   "עצמי", "אותי", "שלי", "לי", "ככה", "אצלי", "כל", "יש", "אין", "אז"}


def _restates_rule(answer: str, paradigm: str) -> bool:
    """True when the answer repeats a two-word phrase of the paradigm ("עדיף לשתוק")."""
    def stem(w: str) -> str:  # one prefix letter ("מעדיף" / "שעדיף" → "עדיף", "לשמור" → "שמור")
        return w[1:] if len(w) >= 4 and w[0] in "משהוכלב" else w
    rule = re.sub(r"^\s*ככה זה אצלי\s*[—–-]?\s*", "", paradigm or "")
    words = re.findall(rf"[{_HE}]+", rule)
    ans = [stem(w) for w in re.findall(rf"[{_HE}]+", answer or "")]
    ans_bigrams = set(zip(ans, ans[1:]))
    for a, b in zip(words, words[1:]):
        # two content words ("עדיף לשתוק"); "לשמור על" (one filler word) made every answer look like the rule
        if a in _RULE_STOPWORDS or b in _RULE_STOPWORDS or min(len(a), len(b)) < 3 or max(len(a), len(b)) < 4:
            continue
        if (stem(a), stem(b)) in ans_bigrams:
            return True
    return False


# S8 (chat): where else → what happens to you there → his one-sentence formulation → close. The model kept
# asserting "אותה תגובה" for the client and re-asking "מה עוד נשאר דומה" after he had formulated (9 turns).
_S8_ASK_REACTION = "ומה עשית אז"  # S8: the other time told only what happened to him — ask his reaction, once
_S8_DESCRIBE = "פעם אחת כזו"  # booklet p.14: describe one other time ("לתאר"), not just name a field
_S8_FORMULATE = ("במשפט אחד", "מה חוזר אצלך", "מה נשאר דומה", "איך היית מנסח", "איך היית מנסחת", "חוזר על עצמו",
                 "כשזה קורה — מה")
_S8_RETRY = "במילה או שתיים"
_S8_MAX_TURNS = 6
_S8_PLACES = ("עבודה", "בעבודה", "בית", "בבית", "חברים", "חברות", "ילדים", "הילדים", "הורים", "ההורים", "משפחה",
              "במשפחה", "אשתי", "בעלי", "הבוס", "זוג", "אחים", "אחי", "אחותי", "לימודים", "צבא", "שכנים", "בכביש", "מול")
_OCCASION = re.compile(rf"(?<![{_HE}])(?:פעם|אתמול|שלשום|השבוע|בשבוע|לפני|בחודש|בערב|בבוקר|בצהריים|בפגישה|בישיבה|"
                       rf"בארוחה|בחתונה|בטיול|ביום)(?![{_HE}])")
# nouns with "-תי" ("דעתי", "עבודתי") are no past verb — "גם בעבודה לפעמים אני נמנעת מלהביע את דעתי" passed as a described time
_FIRST_PERSON_PAST = re.compile(rf"(?<![{_HE}])(?!(?:אשתי|אחותי|בתי|ביתי|דודתי|סבתי|אותי|איתי|לאשתי|מאשתי|[לבמו]?דעתי|[לבמו]?עבודתי|"
                                rf"[לבמו]?משפחתי|[לבמו]?מטרתי|[לבמו]?תחושתי|[לבמו]?חברתי|[לבמו]?דמותי|[לבמו]?אמונתי|"
                                rf"[לבמו]?מערכתי|[לבמו]?שכונתי|[לבמו]?כיתתי|[לבמו]?[{_HE}]+ותי)(?![{_HE}]))[{_HE}]{{2,}}תי(?![{_HE}])")
_S8_OTHER_TIME = "פעם במקום אחר"
# Dec 2026 volunteer test: "רק איתה" got "איפה עוד?" for 6 turns. The same person in another situation is still a
# changing reality — ask for that time once (user-approved, fix 6)
_S8_ONLY_SAME = re.compile(rf"(?<![{_HE}])רק\s+(?:איתה|איתו|מולה|מולו|אצלה|אצלו|עם\s|בבית|בעבודה|במקרה|פה|שם|כאן)")
_S8_SAME_PERSON_Q = "פעם אחרת מול"
# a formulation that names only a feeling ("כעס ועלבון") or a self-judgment ("שאני לא מועיל") is not yet the pattern
_S8_WHAT_DO = "וכשזה קורה — מה"


def _event_reaction_text(cd: Dict[str, Any]) -> str:
    """The client's reaction in the event, in his words (S3-S5 cards) — for "do you know this reaction elsewhere?"."""
    emotions = cd.get("emotions") or []
    if isinstance(emotions, str):
        emotions = [emotions]
    parts = []
    if emotions:
        parts.append("הרגש: " + ", ".join(str(e) for e in emotions[:3]))
    if cd.get("thought") and cd.get("thought") != _S4_NO_THOUGHT:
        parts.append(f"מה אמר לעצמו: '{str(cd['thought'])[:120]}'")
    if cd.get("action_actual"):
        parts.append(f"מה עשה: {str(cd['action_actual'])[:120]}")
    return "; ".join(parts)


_ARENA = r"(?:בעבודה|בבית|בזוגיות|במשפחה|בישיבות|בישיבת צוות|עם החברים|עם חברים|מול הבוס|מול אשתי|מול בעלי|מול הילדים|עם הילדים|עם אשתי|עם בעלי)"
_ARENA_CLAUSE = re.compile(rf",?\s*(?:גם\s+)?{_ARENA}(?:\s+(?:וגם|ו)\s*{_ARENA})?")
# the arenas the client named, by the words that identify them in the event (to suggest a different one)
_ARENA_WORDS = {"בבית": ("בית", "אשתי", "אישה", "בעלי", "הילדים", "ילדים", "זוג"), "בעבודה": ("עבודה", "בוס", "ישיבת", "צוות", "קולגה"),
                "עם החברים": ("חברים", "חבר", "חברה"), "במשפחה": ("משפחה", "הורים", "אחים", "אמא", "אבא")}


def _strip_pattern_arenas(pattern: str) -> str:
    """A pattern is the reaction itself (booklet p.14) — not where it happens ("…גם בעבודה וגם בבית")."""
    trimmed = _ARENA_CLAUSE.sub("", pattern or "").strip(" ,.;—–")
    return trimmed if len(trimmed.split()) >= 2 else pattern


def _other_arena(reply: str, event: str) -> str:
    """An arena the client named that is not the opening event's ("בבית מול אשתך" when the event was at work)."""
    for arena, words in _ARENA_WORDS.items():
        if any(w in (reply or "") for w in words) and not any(w in (event or "") for w in words):
            return arena
    return ""


# words any two events share ("אמרתי", "שלי") — a work meeting matched a dinner at home on them
_EVENT_COMMON = {"אמרתי", "הרגשתי", "עשיתי", "הייתי", "היה", "היתה", "שלי", "שלו", "שלה", "אותי", "איתי", "אמר", "אמרה",
                 "פעם", "אחת", "כמה", "כלום", "במקום", "אחרי", "לפני", "שזה", "וזה", "רק", "עוד", "ולא"}


def _same_as_event(text: str, event: str) -> bool:
    """The "other time" is the original event again ("ריב על כסף, צעקתי ויצאתי" for a money fight)."""
    words = lambda t: {w for w in re.findall(rf"[{_HE}]{{3,}}", t or "") if w not in _FILLER_WORDS | _EVENT_COMMON}
    return len(words(text) & words(event)) >= 2


def _describes_occurrence(text: str) -> bool:
    """One concrete time ("בשבוע שעבר… אמרתי 'בסדר' ושתקתי"), not a general claim ("באופן כללי, גם בעבודה")."""
    t = text or ""
    return bool(_OCCASION.search(t) or len(_FIRST_PERSON_PAST.findall(t)) >= 1 and len(t.split()) >= 4)
# S9 deepening question (the paradigm read as the pattern) — the answer, when it reads as a rule, is the paradigm
_S9_DEEPEN_MARKERS = ("חוק פנימי", "כלל פנימי", "איזה כלל", "איזה חוק", "חוק הפעולה", "נכון לעשות במצב כזה")


# S10 after the trigger: the booklet's sub-question on control over the trigger (p.18) replaces the 5-link chain the
# app had invented (it recited every level again, right after each was reflected in its own turn)
_S10_CONTROL = "בכוחך להפעיל"
# Plain wording since the Dec 2026 volunteer test ("המציאות", "לא מבינה את השאלה"); both are detected
_S10_CONTROL_PLAIN = "יש לך שליטה על זה"


def _is_s10_control_q(text: str) -> bool:
    return _S10_CONTROL in (text or "") or _S10_CONTROL_PLAIN in (text or "")

# S10: a formulation that sounds like the desired belief ("אני מאמינה שאפשר לשמור על הקשר גם כשאני מבטאת…") is not the
# old stance that makes the rule true — it was accepted, and the gains of silence were credited to it in S11
_DESIRED_STANCE = re.compile(r"(?<!אי )(?<![א-ת])(?:ש|ו|וש)?אפשר|מותר לי|מגיע לי|אני ראוי|אני יכול(?:ה)? ל|זה בסדר ל")
_S10_DESIRED_ASKED = "רוצה להאמין"


def _sounds_desired(text: str) -> bool:
    return bool(_DESIRED_STANCE.search(text or ""))


# The stance is a perception of reality (booklet p.18-19), not the rule again: "אני מאמין שעדיף לשתוק" restates the
# paradigm with "אני מאמין" in front (judge: all three conversations). Normative words mark a rule; a cause-effect
# perception ("אם אביע את מה שאני מרגישה, זה יוביל לוויכוח") is a stance.
_NORMATIVE = re.compile(rf"(?<![{_HE}])ש?(?:עדיף|צריך|צריכה|חייב|חייבת|אסור|מוכרח|מוכרחה|כדאי)(?![{_HE}])|הדרך הנכונה")


_RULE_TAIL = re.compile(rf"[\s,.]+(?<![{_HE}])(?:ולכן|לכן)[\s,]+(?=[^.;]*?(?:{_NORMATIVE.pattern}))")


def _trim_rule_tail(sentence: str) -> str:
    """"אני מאמינה שכשאני מבקשת, אנשים מתרחקים, ולכן עדיף לי לשתוק" → the perception before the rule: the tail is the
    paradigm (S9) again, and the stance is one level (expert ruling)."""
    m = _RULE_TAIL.search(sentence or "")
    head = sentence[:m.start()] if m else ""
    if m and len(re.sub(r"^\s*(?:אני מאמינה?|העמדה שלי היא)\s+", "", head).split()) >= 4:
        return head.rstrip(" ,;—–")
    return sentence


def _stance_is_a_rule(sentence: str) -> bool:
    body = re.sub(r"^.*?(?:אני מאמינה?|העמדה שלי היא)\s+", "", _trim_rule_tail(sentence or ""), count=1)
    return bool(_NORMATIVE.search(body))


def _words_he(text: str) -> list:
    return re.findall(rf"[{_HE}a-zA-Z0-9]+", text or "")


def _clean_stances(cd: Dict[str, Any]) -> None:
    """Stored stance without the rule's tail; the short form keeps the client's "אני מאמין ש…" when the model dropped it
    ("כשאני מבקשת…, ולכן עדיף לי לשתוק" was quoted in S11 and entered the request)."""
    stance = cd.get("stance")
    if not isinstance(stance, dict):
        return
    for k in ("reality_belief", "short"):
        if isinstance(stance.get(k), str):
            stance[k] = _trim_rule_tail(stance[k])
    belief, short = stance.get("reality_belief") or "", stance.get("short") or ""
    if isinstance(belief, str) and isinstance(short, str) and short and belief:
        bw, sw = _words_he(belief), _words_he(short)
        # cut mid-sentence ("אני מאמינה שאם אדרוש יותר מדי או אביע את עצמי.") — the consequence was dropped
        dangling = (re.search(rf"(?<![{_HE}])(?:ש|ו|וש)?(?:אם|כש)", short)
                    and not re.search(r"(?:אם|כש)[^,—–]*?(?:,|\sאז\s|[—–])\s*\S", short))
        if (dangling and len(sw) < len(bw) and bw[:len(sw)] == sw) or len(sw) > 22:
            sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", belief) if len(_words_he(x)) >= 5]
            pick = next((x for x in sentences if re.match(r"(?:אני מאמינה? ש|העמדה שלי)", x)), sentences[0] if sentences else belief)
            stance["short"] = short = pick.rstrip(".") if len(sentences) > 1 else belief
    if (isinstance(short, str) and re.match(r"\s*(?:אני מאמינה? ש|העמדה שלי)", belief if isinstance(belief, str) else "")
            and re.match(r"\s*(?:כש|אם |ש)", short)):
        stance["short"] = ("אני מאמין" if short.lstrip().startswith("ש") else "אני מאמין ש") + short.lstrip()


def _asks_stance_formulation(text: str) -> bool:
    """The booklet's "נסח את העמדה בלשון: 'אני מאמין ש...'" question (either gender)."""
    return any(m in text for m in ("תנסח את העמדה", "תנסחי את העמדה", "את העמדה שלך במשפט", "מה המשפט?"))


def _s10_control_answered(msgs: list) -> bool:
    """The coach turn before the latest one asked the control question (and the client answered it)."""
    coach = [m.get("content") or "" for m in msgs if m.get("sender") == "coach"]
    return len(coach) >= 2 and _is_s10_control_q(coach[-2])


# S13: the card asks for a new stance (booklet p.29-30); clients often write only an action — the new pattern
# expert ruling (Oct 22 2026): the new stance is a new perception, "אני מאמין ש…" — no "איך תעמוד מול אנשים" question;
# one question only when the card holds just an action (the new pattern)
_S13_BELIEF_Q = "ומה אתה מאמין מעכשיו"
_S3_THOUGHT_Q = ("האמירה הפנימית", "עבר לך", "בראש", "המשפט הפנימי", "אמרת לעצמך")  # the S4 question asked from S3
_S13_MAX_TURNS = 4
_STANCE_VERBS = ("להיות", "לעמוד", "להרגיש", "לראות", "להאמין", "לבחור", "להתייחס")
_STANCE_MARKERS = ("להיות", "לעמוד", "מקום", "שווה", "ראוי", "בגובה", "נוכח", "חלק מ", "מול ", "עם עצמי")


_STANCE_FUTURE = ("אהיה", "אעמוד", "ארגיש", "אראה", "אאמין", "אתייחס")


def _choice_is_only_action(renewal: str) -> bool:
    """"לשמור על שקט" / "אשאר רגוע" / "לא אצעק" — an action (the new pattern), not a stance."""
    body = re.sub(r"^\s*(?:אני\s+)?(?:בוחר|בוחרת)?\s*(?:ש)?", "", (renewal or "").strip())
    words = [w for w in re.findall(rf"[{_HE}]+", body) if w not in ("אני", "לא")]
    first = words[0] if words else ""
    infinitive = first.startswith("ל") and first not in _STANCE_VERBS and len(first) > 2
    future = first.startswith("א") and first not in _STANCE_FUTURE and len(first) > 2
    return (infinitive or future) and not any(m in body for m in _STANCE_MARKERS)


def _s13_asked_deepening(text: str) -> bool:
    """The new-perception question (either gender), the joy question or the softened-choice question was asked."""
    return "?" in text and any(m in text for m in ("ומה אתה מאמין מעכשיו", "ומה את מאמינה מעכשיו", "ירגיש שלך",
                                                    "ירגיש **שלך**", "מה באמת היית רוצה", "מה **באמת** היית רוצה",
                                                    # Nov 16: the "not known yet" and "someone else changes" questions
                                                    "היית רוצה להאמין", "אתה בוחר מעכשיו", "את בוחרת מעכשיו"))


def _s13_stance_question_pending(state: Dict[str, Any]) -> bool:
    """The card's new stance is only an action and the coach has not asked for the new perception yet."""
    cd = state.get("collected_data") or {}
    if not cd.get("renewal") or not _choice_is_only_action(str(cd.get("renewal_belief") or "")):
        return False
    asked = any(_s13_asked_deepening(m.get("content") or "") for m in state.get("messages") or []
                if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S13")
    return not asked


_THIN_STAGES = ("S4", "S7", "S10", "S14")
_S4_NO_THOUGHT = "לא עלה משפט פנימי ברור"


def _thin_answer(text: str) -> bool:
    """A terse non-answer ("לא יודע, פשוט כעסתי", "סתם כעס"): short, with at most one content word."""
    words = re.findall(rf"[{_HE}a-zA-Z]+", text or "")
    content = sum(w not in _FILLER_WORDS for w in words)
    # hedged ("סתם", "פשוט", "לא יודע") — a bare one-word answer ("קטן") is an answer
    return 0 < len(words) <= 6 and content <= 1 and content < len(words)


def _thin_streak(msgs: list, step: str, current_reply: str | None = None) -> int:
    """Consecutive thin replies at the end of the step (chat replies to the coach's questions in that step)."""
    replies, after_step_coach = [], False
    for m in msgs:
        if m.get("sender") == "coach":
            after_step_coach = (m.get("internal_state") or {}).get("current_step") == step and "?" in (m.get("content") or "")
        elif m.get("sender") == "user" and after_step_coach:
            replies.append(m.get("content") or "")
            after_step_coach = False
    if current_reply is not None and after_step_coach:
        replies.append(current_reply)
    n = 0
    for r in reversed(replies):
        if not _thin_answer(r):
            break
        n += 1
    return n


# S14: the vision is a wide picture of life (booklet) — the coach accepted one-domain visions every time
_VISION_DOMAINS = {
    "home": ("בית", "בבית", "זוג", "אשתי", "בעלי", "הילדים", "ילדים", "משפחה", "במשפחה", "נישואין"),
    "work": ("עבודה", "בעבודה", "קריירה", "מקצוע", "פרנסה", "עסק", "לימודים"),
    "self": ("עם עצמי", "בעצמי", "שלמה", "שלם", "בריאות", "שקט פנימי", "ביטחון", "עצמי"),
    "people": ("חברים", "חברות", "אנשים", "קהילה", "סביבה"),
}
_S14_WIDEN = "ואם תרים את המבט"


def _vision_domains(text: str) -> int:
    return sum(any(w in (text or "") for w in ws) for ws in _VISION_DOMAINS.values())


_OPEN_REQUEST = re.compile(r"(?<![א-ת])(?:ספר|ספרי|תספר|תספרי|תאר|תארי|תתאר|תתארי|שתף|שתפי|תשתף|תשתפי|כתוב|כתבי|תכתוב|תכתבי|"
                           r"נסה|נסי|תנסה|תנסי|תן|תני)\s+(?:לי|לנו|במילים|עוד|ל[א-ת]+\s+שם|שם)")


_OTHER_CHANGES = re.compile(r"(?:^|[\s,.])ש(?:היא|הוא|הם|הן|אשתי|בעלי|הבוס|המנהל|המנהלת|אמא|אבא|הילדים|בת הזוג|בן הזוג)\s+"
                            r"(?:ת|י|י?)?[א-ת]*")


_UNKNOWN = re.compile(r"לא\s+יודע|לא\s+יודעת|אין\s+לי\s+מושג|לא\s+בטוח|לא\s+בטוחה|לא\s+ברור\s+לי|אין\s+לי\s+תשובה|אותו\s+דבר")


def _is_unknown(text: str) -> bool:
    """'אני לא יודעת מה זה יכול להיות', 'לא יודע, אותו דבר' — no answer yet (short, or only filler)."""
    t = (text or "").strip()
    if not t or _is_empty_answer(t):
        return True
    return bool(_UNKNOWN.search(t)) and len(re.findall(rf"[{_HE}a-zA-Z]+", t)) <= 10


def _choice_needs_other(text: str) -> bool:
    """The 'new choice' is that someone else changes ("שאשתי תשתנה", "שהבוס יעריך אותי") — not his own choice."""
    return bool(_OTHER_CHANGES.search((text or "").strip()))


def _open_request(text: str) -> bool:
    """The coach still waits for an answer: a question, or a request without a question mark ("ספר לי על…")."""
    return "?" in (text or "") or bool(_OPEN_REQUEST.search(text or ""))


def _s8_asks_formulation(text: str) -> bool:
    return "?" in text and (any(m in text for m in _S8_FORMULATE) or _S8_RETRY in text)


_FILLER_WORDS = {"סתם", "רגיל", "רגילה", "לא", "משהו", "יודע", "יודעת", "זוכר", "זוכרת", "כלום", "ככה",
                 "בסדר", "אין", "מושג", "נורמלי", "נורמלית", "כאילו", "אממ", "אולי", "שום", "דבר", "מיוחד", "מיוחדת", "באמת", "יודע/ת", "לי", "כן", "פשוט", "יוצא", "ברור", "בטוח", "רוצה", "יכול",
                 # confirmation-only replies ("כן, זה מדויק. בוא נמשיך") — no content to reflect as a stance
                 "מדויק", "מדויקת", "נכון", "נמשיך", "בוא", "בואי", "תמשיך", "אוקיי", "אוקי", "בסדר", "זה"}


def _is_empty_answer(text: str) -> bool:
    """'סתם, רגיל, לא משהו' — a reply that says nothing (terse clients); not a stance to build the chain on."""
    words = re.findall(rf"[{_HE}a-zA-Z]+", text or "")
    return len(words) <= 5 and all(w in _FILLER_WORDS for w in words)


def _check_gate_met_v3(state: Dict[str, Any]) -> str | None:
    """V3 gate (design: docs/bsd-redesign/synthesis.md) — cards collect the data,
    so gates differ from V2 only where a card answers more than the V2 gate assumes."""
    step = state.get("current_step", "S0")
    cd = state.get("collected_data") or {}
    # S5: an interpretive action ("נסגרתי") gets one grounding question; then the matzui summary
    # card asks "האם דייקתי?" (as in the book) — advance only once it was shown and answered.
    if step == "S5" and cd.get("action_actual"):
        from .stage_tool_triggers import _action_looks_interpretive
        if _action_looks_interpretive(cd["action_actual"]) and not state.get("_s5_grounding_asked"):
            state["_s5_grounding_asked"] = True
            return None
        if not state.get("_matzui_summary_sent"):
            s5_turns = sum(
                1 for m in state.get("messages", [])[-8:]
                if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S5"
            )
            return "S6" if s5_turns >= 3 else None  # anti-loop if the card never showed
        return "S6"
    # S2: event card filled and the coach closed with a warm statement (no question) — the
    # transition protocol for a card stage — so the emotions card should follow now
    if step == "S2" and cd.get("event_description"):
        last = (state.get("messages") or [{}])[-1]
        if last.get("sender") == "coach" and "?" not in (last.get("content") or ""):
            return "S3"
        # anti-loop: a coach that keeps asking after the card never closes the stage (Nov 1, a couple conversation:
        # 12 questions in S2, the emotions/thought/action stages asked inside it). Counts only turns since the card
        # (the couple safety check-in before it is answered outside the coach and never reaches the gate).
        state["_s2_turns_since_card"] = s2_turns = state.get("_s2_turns_since_card", 0) + 1
        return "S3" if s2_turns >= 3 else None
    # S7: the gap card only names + scores the gap; the coach asks the booklet's belief and opportunity
    # questions in chat (p.13). The LLM often forgets gap_booklet_moves — mark a question as answered when the
    # previous coach turn asked it and the user replied. Exit once both were answered (or after 4 turns).
    if step == "S7" and cd.get("gap_name"):
        msgs = state.get("messages", [])
        prev_coach = next((m for m in reversed(msgs[:-1]) if m.get("sender") == "coach"), None)
        prev_text = (prev_coach or {}).get("content") or ""
        moves = list(cd.get("gap_booklet_moves") or [])
        if "?" in prev_text and not state.get("_turn_from_card"):
            if "משהו טוב" in prev_text and "belief" not in moves:
                moves.append("belief")
            if "הזדמנות" in prev_text and "opportunity" not in moves:
                moves.append("opportunity")
        cd["gap_booklet_moves"] = moves
        if "belief" in moves and "opportunity" in moves:
            return "S8"
        # anti-loop counts only the turns since the card was filled — turns before it (an unclear answer, the card
        # shown again) ended S7 on the card turn itself and skipped the opportunity question
        # (a counter, not a message index — old messages are trimmed from the state)
        state["_s7_turns_since_card"] = s7_turns = state.get("_s7_turns_since_card", 0) + 1
        # Nov 15: a clarification ("מה הכוונה") used up the 4 turns while the coach was asking the opportunity question;
        # the answer then reached the S8 prompt, which read it as "the reaction". Hold for an answer (hard cap 6).
        last7 = next((m.get("content") or "" for m in reversed(msgs) if m.get("sender") == "coach"), "")
        asking_now = "?" in last7 and (("הזדמנות" in last7 and "opportunity" not in moves)
                                        or ("משהו טוב" in last7 and "belief" not in moves))
        if s7_turns >= 6 or (s7_turns >= 4 and not asking_now):
            return "S8"
        return None
    # S14 (chat): vision gets 2-3 turns at most, then the commitment card
    if step == "S14":
        s14_turns = sum(
            1 for m in state.get("messages", [])[-8:]
            if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S14"
        )
        return "S15" if s14_turns >= 3 else None
    # Floors one at a time (expert review vs. the booklet): S9 = the paradigm card, validated by the coach;
    # S10 = the stance in chat (explored, incl. where it comes from), then one trigger question.
    msgs = state.get("messages", [])
    prev_coach = next((m for m in reversed(msgs[:-1]) if m.get("sender") == "coach"), None)
    last_user = next((m for m in reversed(msgs) if m.get("sender") == "user"), None)
    prev_text = (prev_coach or {}).get("content") or ""
    from_chat_reply = "?" in prev_text and last_user and not state.get("_turn_from_card")

    def _turns_in(*steps: str) -> int:
        # whole history (step tags survive pruning): a 10-message window holds at most 5 coach turns, so the S10
        # cap of 7 could never fire and S10 looped for 11 turns
        return sum(
            1 for m in msgs
            if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") in steps
        )

    # S13: the declaration card + one acknowledgment close the choice floor (the overlay allows one follow-up
    # question when the choice doesn't feel right yet). Anti-loop: the model kept asking for 30 turns.
    if step == "S13" and cd.get("renewal"):
        reply13 = (last_user.get("content") or "").strip() if last_user else ""
        if from_chat_reply and _s13_asked_deepening(prev_text) and not _is_empty_answer(reply13):
            # the answer to the new-perception / joy / softened-choice question IS the new stance (his words; prefills
            # the coaching request) — it replaces the card's sentence, never glued to it (expert review of Yossi's
            # conversation: a four-sentence "new stance")
            cd["renewal_belief"] = reply13[:300]
            cd["renewal"] = ". ".join(p for p in (f"העמדה החדשה שבחרתי: {reply13.rstrip('.')}",
                                                  f"מה אעשה אחרת: {cd['new_action']}" if cd.get("new_action") else "") if p)
        last13 = next((m.get("content") or "" for m in reversed(msgs) if m.get("sender") == "coach"), "")
        # never leave under an open question, or before the stance question for an action-only choice —
        # but cap it: the model once kept asking here for 30 turns
        if _turns_in("S13") >= _S13_MAX_TURNS:
            return "S14"
        if "?" in last13 or _s13_stance_question_pending(state):
            return None
        return "S14" if _turns_in("S13") >= 2 else None
    # S4: two thin answers in a row → the coach accepted warmly and closed (note) — move on without a sentence
    if step == "S4" and not cd.get("thought") and _thin_streak(msgs, "S4") >= 2:
        last4 = next((m.get("content") or "" for m in reversed(msgs) if m.get("sender") == "coach"), "")
        if "?" not in last4:
            cd["thought"] = _S4_NO_THOUGHT
            return "S5"
    if step == "S8":
        reply8 = (last_user.get("content") or "") if last_user else ""
        last8 = next((m.get("content") or "" for m in reversed(msgs) if m.get("sender") == "coach"), "")
        # the client's answer to the formulation question is the pattern — his words, not the coach's — but only when
        # the coach took it as one this turn (closed, or marked the stage ready). Nov 15: the reply was an objection
        # ("אבל לא אמרתי עדיין מה עשיתי בעבודה"), the coach rightly asked "ספר לי…", and this net stored the
        # objection as the pattern and opened the stage-complete screen.
        coach_took_it = not _open_request(last8)
        if from_chat_reply and _s8_asks_formulation(prev_text) and not _is_empty_answer(reply8) and coach_took_it:
            cd["pattern"] = _strip_pattern_arenas(_strip_pattern_motive(
                re.sub(r"^\s*(?:כן|נכון|אכן)[,.]?\s+", "", reply8.strip())))[:300]
        # the coach's closing reflection is his formulation cleaned to the reaction ("הדפוס שלך — להימנע מלהביע…") —
        # store that, not his raw sentence with the motive and the arenas (expert review of Yossi's conversation)
        closing = re.search(r"הדפוס שלך\s*(?:הוא\s*[—–-]?|[—–-])\s*(.+?)(?:\s[—–]\s|[.!?\n]|$)", last8)
        if closing and "?" not in last8 and len(closing.group(1).split()) >= 2:
            cd["pattern"] = _strip_pattern_arenas(_strip_pattern_motive(closing.group(1).strip()))[:300]
        if not cd.get("pattern"):
            return None
        # close only on a closing statement — never show the stage-complete screen under an open question or an open
        # request ("ספר לי על מה שעשית שם." has no question mark)
        return "S9" if not _open_request(last8) else None
    # The answer to the S9 deepening / action-rule question refines the paradigm — also when the coach asked the root
    # question in the same turn and moved to S10 (the refined rule was never stored: the card's pattern-like
    # "כשאני מרגישה לא מוערכת, אני שותקת" stayed the paradigm)
    prev_step = ((prev_coach or {}).get("internal_state") or {}).get("current_step")
    if step in ("S9", "S10") and prev_step == "S9":
        reply9 = (last_user.get("content") or "") if last_user else ""
        if (from_chat_reply and any(m in prev_text for m in _S9_DEEPEN_MARKERS)
                and not _is_empty_answer(reply9) and _reads_as_rule(reply9)):
            refined = re.sub(r"^(?:ה?חוק(?: הפעולה)?(?: הפנימי)?(?: שלי)?\s+(?:הוא|אומר)\s+(?:לי\s+)?ש?)", "",
                             reply9.strip().rstrip("."))
            fear = _paradigm_body(str(cd.get("paradigm") or "")).rstrip(" .")
            if _asks_s9_action_rule(prev_text) and fear and not _has_action_rule(fear) and not refined.startswith("ככה זה"):
                # "לכן עדיף לשתוק" answers the action-rule question — the paradigm is the fear with its rule
                if fear not in refined:
                    refined = f"{fear}, " + (refined if re.match(r"(?:ו?לכן|ו?אז)\s", refined) else f"ולכן {refined}")
            cd["paradigm"] = refined if refined.startswith("ככה זה") else f"ככה זה אצלי — {refined}"
    if step == "S9":
        if not cd.get("paradigm"):
            return None
        if _s9_fear_only(state) and _turns_in("S9") < _S9_MAX_TURNS:
            return None
        # The coach moves to S10 itself once the paradigm holds and it asked the root question; anti-loop if it
        # keeps deepening
        last_coach_text = next((m.get("content") or "" for m in reversed(state.get("messages") or [])
                                if m.get("sender") == "coach"), "")
        if _turns_in("S9") >= _S9_MAX_TURNS:
            return "S10"
        if not _asks_root_question(last_coach_text):
            return None
        return "S10" if _turns_in("S9") >= (3 if state.get("_s9_paradigm_hint_given") else 2) else None
    # S15: the coaching request is composed from the card's parts. The answer to "מה מתוך זה תלוי בך" updates only
    # the result; the request is recomposed every turn, so the model cannot overwrite it (it replaced the whole
    # request with that answer)
    if step == "S15" and isinstance(cd.get("coaching_request"), dict) and cd["coaching_request"].get("floor"):
        from .coaching_request import compose_coaching_request
        req = cd["coaching_request"]
        reply15 = ((last_user.get("content") or "").strip() if last_user else "")
        if from_chat_reply and any(m in prev_text for m in _S15_RESULT_QUESTIONS) and not _is_empty_answer(reply15):
            req["result"] = reply15[:300]
        cd["commitment"] = compose_coaching_request(req)
    if step == "S10":
        stance = cd.get("stance") or {}
        if not isinstance(stance, dict):
            stance = {}
        # The LLM often doesn't extract the stance/trigger — the user's reply to the question is the answer
        # the control question ("האם יש בכוחך להפעיל את הכפתור…") is not the trigger question
        asked_trigger = not _is_s10_control_q(prev_text) and any(w in prev_text for w in ("כפתור", "טריגר", "מדליק"))
        # one level (booklet p.18-19; expert ruling): the stance IS the belief. The client's own "אני מאמין ש…"
        # formulation (asked after the origin) replaces the first answer to the root question
        asked_formulation = not asked_trigger and "?" in prev_text and _asks_stance_formulation(prev_text)
        asked_stance = not asked_trigger and not asked_formulation and any(
            w in prev_text for w in ("תפיסה", "על העולם", "על החיים", "נולד", "מאיפה", "למדת"))
        first10_coach = next((m for m in msgs if m.get("sender") == "coach"
                              and (m.get("internal_state") or {}).get("current_step") == "S10"), None)
        # the deepening question in any wording ("מה אתה יודע על החיים…"), but not the root question that opens S10
        belief_followup = (prev_coach is not first10_coach and
                           any(m in prev_text for m in (_S10_BELIEF_FOLLOWUP, "מה אתה יודע על", "מה את יודעת על")))
        reply_text = last_user.get("content") or "" if last_user else ""
        own_formulation = bool(re.search(r"אני מאמינה? ש|העמדה שלי", reply_text)) and not _stance_is_a_rule(reply_text)
        if (from_chat_reply and asked_stance and (belief_followup or not stance.get("reality_belief"))
                and not _thin_answer(reply_text)
                and not (_restates_rule(reply_text, cd.get("paradigm") or "") and not belief_followup and not own_formulation)):
            stance["reality_belief"] = _trim_rule_tail(reply_text)[:300]
        if (from_chat_reply and asked_formulation and not _thin_answer(reply_text) and not _is_empty_answer(reply_text)
                and not _same_as_event(reply_text, cd.get("event_description") or "")  # a retold event is no stance
                and not _stance_is_a_rule(reply_text)):  # "אני מאמין שעדיף…" is the rule again
            stance["reality_belief"] = _trim_rule_tail(reply_text)[:300]
        # a non-answer ("כן, זה מדויק. בוא נמשיך") is no trigger — it was saved, and S10 went on to the control question
        if (from_chat_reply and asked_trigger and not stance.get("activation_trigger")
                and not _is_empty_answer(reply_text)):
            stance["activation_trigger"] = reply_text[:300]
        cd["stance"] = stance
        if (stance.get("activation_trigger") and _s10_control_answered(msgs)
                and (stance.get("reality_belief") or _turns_in("S10") >= 3)):
            return "S11"
        return "S11" if _turns_in("S10") >= 7 else None
    # S6: the desired card fills the fields, so the V2 gate below moved on to the gap card also when the coach asked
    # what "לא יודע" means (Nov 16 probe, 2/2). The normal turn here ends in a statement (the gap card follows).
    if step == "S6" and cd.get("action_desired"):
        last6 = next((m.get("content") or "" for m in reversed(state.get("messages") or []) if m.get("sender") == "coach"), "")
        if _open_request(last6) and _turns_in("S6") < 3:
            return None
    # S3: the emotions card filled `emotions`, so the V2 gate below always moved on — also when the coach stopped to
    # clarify that a pick was a thought ("שהיא לא מבינה אותי"; Nov 16 probe). Hold while the coach asks about the
    # emotions instead of the thought question (anti-loop: 3 turns).
    if step == "S3" and cd.get("emotions"):
        msgs3 = state.get("messages") or []
        last3 = next((m.get("content") or "" for m in reversed(msgs3) if m.get("sender") == "coach"), "")
        if _open_request(last3) and not any(m in last3 for m in _S3_THOUGHT_Q) and _turns_in("S3") < 3:
            return None
    return _check_gate_met(step, cd)


def _safe_collected_dict(collected_data: Any) -> Dict[str, Any]:
    """Return collected_data as dict - handles str/invalid by returning empty dict."""
    if collected_data is None:
        return {}
    if isinstance(collected_data, dict):
        return collected_data
    if isinstance(collected_data, str):
        return {"topic": collected_data}
    return {}


def _infer_step_from_coach_message(coach_message: str, language: str) -> Optional[str]:
    """
    Infer current_step from coach message content when model returns plain text (no JSON).
    Uses same indicators as detect_stage_question_mismatch - if coach asks S2 question, we're in S2.
    """
    if not coach_message or not isinstance(coach_message, str):
        return None
    coach_lower = coach_message.lower()
    if language == "he":
        indicators = [
            ("S2", ["מה קרה", "מתי זה היה", "מי היה שם", "ספר לי על אירוע", "סיפור אחד ספציפי", "עם מי זה היה"]),
            ("S3", ["מה הרגשת", "איזה רגש", "איפה הרגשת", "מה עבר בך", "להתעמק ברגשות"]),
            ("S4", ["מה עבר לך בראש", "מה חשבת", "מה אמרת לעצמך", "אמירה פנימית", "בפנים", "לא בקול"]),
            ("S5", ["מה עשית", "איך הגבת", "מה עשית בפועל"]),
            ("S6", ["מה היית רוצה", "איך היית רוצה להרגיש", "מה לומר לעצמך"]),
            ("S7", ["איך תקרא לפער", "בסולם", "כמה חזק הפער"]),
            ("S8", ["איפה עוד", "מאיפה עוד", "האם אתה מזהה"]),
            ("S9", ["ככה זה אצלי", "טייס אוטומטי", "חוק פנימי", "פרכדיגמה"]),
            ("S10", ["אני מאמין ש", "העמדה שלי", "המציאות היא", "העולם הוא", "טריגר", "כפתור הפעלה"]),
            ("S11", ["מה אתה מרוויח", "מה אתה מפסיד", "מה ההפסד"]),
            ("S12", ["מקור", "טבע", "כוחות", "כמ״ז", "מה מדליק אור"]),
            ("S13", ["איזו עמדה", "מה אתה בוחר", "איזו בחירה"]),
        ]
    else:
        indicators = [
            ("S2", ["what happened", "when was", "who was there", "specific event", "one time"]),
            ("S3", ["what did you feel", "what emotion", "where did you feel"]),
            ("S4", ["what went through", "what did you think", "what did you tell yourself", "inner sentence", "in your mind", "inside", "not out loud"]),
            ("S5", ["what did you do", "how did you respond"]),
            ("S6", ["what would you want", "how would you want to feel"]),
            ("S7", ["what would you call", "on a scale", "how strong"]),
            ("S8", ["where else", "do you recognize", "does this happen"]),
            ("S9", ["that's how it is for me", "autopilot", "internal rule", "paradigm"]),
            ("S10", ["I believe that", "my stance", "reality is", "the world is", "trigger", "activation button"]),
            ("S11", ["what do you gain", "what do you lose"]),
            ("S12", ["source", "nature", "forces", "KaMaZ", "what lifts you"]),
            ("S13", ["what stance", "what do you choose"]),
        ]
    for step, phrases in indicators:
        if any(p in coach_lower for p in phrases):
            return step
    return None


def _clip_words(text: str, limit: int = 80) -> str:
    """Shorten at a word boundary with "…" — the topic was cut mid-word ("…ואמרתי שזה") in the insights panel."""
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:—–-")
    return (cut or t[:limit]) + "…"


def _extract_topic_from_conversation(state: Dict[str, Any], user_message: Optional[str], language: str) -> str:
    """Extract topic from conversation when model doesn't return JSON (collected_data empty)."""
    skip = ("מה שמך", "שלום", "היי", "what's your name", "hello", "hi")
    meta = ("הסביר", "מה חסר", "מה כוונתך", "לא הבנתי", "can you explain", "what do you mean")
    candidates = []
    for msg in reversed(state.get("messages", [])):
        if msg.get("sender") == "user":
            c = (msg.get("content") or "").strip()
            if len(c) >= 10 and not any(s in c.lower() for s in skip) and not any(m in c.lower() for m in meta):
                candidates.append(_clip_words(c))
    if user_message and len(user_message.strip()) >= 10:
        um = user_message.strip()
        if not any(s in um.lower() for s in skip) and not any(m in um.lower() for m in meta):
            candidates.insert(0, _clip_words(um))
    return candidates[0] if candidates else ""


def _refresh_topic_for_insights_s1_s2(
    state: Dict[str, Any],
    internal_state: Dict[str, Any],
    user_message: Optional[str],
) -> None:
    """
    Keep insights panel 'נושא האימון' in sync when the trainee refines wording in S1–S2.
    The LLM often omits `topic` in S2 (event_description only); merge rules then keep a stale S1 phrase.
    """
    step = state.get("current_step")
    if step not in ("S1", "S2") or not (user_message or "").strip():
        return
    um = user_message.strip()
    if len(um) < 8 or len(um) > 280:
        return
    narrative_starts = (
        "הייתי ",
        "הייתי ב",
        "לפני ",
        "אתמול",
        "אני עליתי",
        "הרגע ש",
        "הייתי בסלון",
        "I was ",
        "yesterday ",
    )
    if any(um.startswith(p) for p in narrative_starts):
        return
    refine_he = (
        "התכוונתי",
        "קלילות",
        "שלילות",
        "אני אישה",
        "אני איש",
        "למעשה",
        "במילים אחרות",
        "תיקון",
        "לא רק ",
        "גם שמחה",
        "גם קליל",
    )
    both_and = " וגם " in um or (um.count("גם") >= 2 and ("שמחה" in um or "קליל" in um))
    has_marker = (
        any(m in um for m in refine_he)
        or any(m in um.lower() for m in ("i meant", "actually", "not "))
        or both_and
    )
    if step == "S2":
        if len(um) > 130 and not has_marker:
            return
        if not has_marker:
            return
    elif step == "S1" and not has_marker:
        return
    prev = (_safe_collected_dict(state.get("collected_data")).get("topic") or "").strip()
    llm_t = str((internal_state.get("collected_data") or {}).get("topic") or "").strip()
    if llm_t and llm_t != prev and llm_t not in ("[נושא]", "[topic]"):
        return
    cd = internal_state.setdefault("collected_data", {})
    cd["topic"] = um[:160]


def _parse_json_response(
    response_text: str, state: Dict[str, Any], user_message: Optional[str], language: str
) -> Tuple[str, Dict[str, Any]]:
    """Parse JSON from LLM response (fallback when Structured Output not used)."""
    if response_text.startswith("```"):
        response_text = response_text.split("```")[1]
        if response_text.startswith("json"):
            response_text = response_text[4:]
        response_text = response_text.strip()

    parsed = None
    trailing_text = ""
    try:
        raw = json.loads(response_text)
        parsed = raw if isinstance(raw, dict) else None
        if parsed is None and isinstance(raw, str):
            parsed = {
                "coach_message": raw,
                "internal_state": {"current_step": state.get("current_step", "S1"), "saturation_score": state.get("saturation_score", 0.3), "reflection": "Parsed as string"}
            }
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for start_idx, ch in enumerate(response_text):
            if ch != "{":
                continue
            try:
                candidate, end_idx = decoder.raw_decode(response_text[start_idx:])
                if isinstance(candidate, dict):
                    parsed = candidate
                    trailing_text = response_text[start_idx + end_idx :].strip().strip('"')
                    break
            except json.JSONDecodeError:
                continue

    if parsed is None and response_text.strip():
        plain = response_text.strip()
        if not plain.startswith("{"):
            # Model returned plain text - infer step from message content so we can progress
            inferred_step = _infer_step_from_coach_message(plain, language) or state.get("current_step", "S1")
            if inferred_step == "S0" and user_message and len(user_message.strip()) >= 2:
                inferred_step = "S1"
            collected = _safe_collected_dict(state.get("collected_data"))
            if not collected.get("topic") and state.get("current_step") in ("S0", "S1"):
                topic = _extract_topic_from_conversation(state, user_message, language)
                if topic:
                    collected["topic"] = topic
            parsed = {
                "coach_message": plain,
                "internal_state": {
                    "current_step": inferred_step,
                    "saturation_score": state.get("saturation_score", 0.3),
                    "reflection": "Synthetic from plain text (inferred step from content)",
                    "collected_data": collected,
                }
            }
    if parsed is None:
        raise json.JSONDecodeError("Could not parse model JSON payload", response_text, 0)

    if isinstance(parsed, str):
        parsed = {"coach_message": parsed, "internal_state": {"current_step": state.get("current_step", "S1"), "saturation_score": state.get("saturation_score", 0.3), "reflection": "Parsed as string"}}

    coach_message = parsed.get("coach_message", "") or parsed.get("response", "") or parsed.get("question", "") or trailing_text
    internal_state = parsed.get("internal_state", {})

    if not internal_state:
        stage = parsed.get("stage", state["current_step"])
        saturation = parsed.get("saturation_score", parsed.get("Saturation Score", state["saturation_score"]))
        internal_state = {"current_step": stage if isinstance(stage, str) else state["current_step"], "saturation_score": float(saturation) if isinstance(saturation, (int, float)) else state["saturation_score"], "reflection": "Parsed legacy metadata payload"}

    if isinstance(coach_message, str) and coach_message.strip().startswith("{"):
        coach_message = trailing_text or ""
    if not coach_message:
        coach_message = get_next_step_question(state.get("current_step", "S1"), language, state=state)

    return coach_message, internal_state


# ══════════════════════════════════════════════════════════════════════════════
# SYSTEM PROMPT - Uses prompt_manager (markdown) or prompt_compact (compact)
# ══════════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════════
# SAFETY NETS - Minimal validation to prevent premature transitions
# ══════════════════════════════════════════════════════════════════════════════

def count_turns_in_step(state: Dict[str, Any], step: str) -> int:
    """
    Count how many coach-user exchanges happened in a specific step.
    
    Returns:
        Number of turns (coach messages) in that step
    """
    count = 0
    for msg in state.get("messages", []):
        is_coach = msg.get("sender") == "coach" or msg.get("role") == "assistant"
        internal = msg.get("internal_state") or msg.get("metadata", {}).get("internal_state", {})
        if is_coach and (internal or {}).get("current_step") == step:
            count += 1
    return count


def detect_stage_question_mismatch(
    coach_message: str, current_step: str, language: str = "he", state: Optional[Dict[str, Any]] = None
) -> Optional[str]:
    """
    Detect if coach asked a question from a different stage than current_step.
    This happens when LLM moves forward in content but forgets to update current_step in JSON.

    Rules:
    - Only allow advancing by ONE stage at a time (never skip stages).
    - Never advance S1/S2 → S3+ when no event has been collected.
    - S5 indicators require STRONG specificity (not just "איך הגבת" which can appear in S2 context).

    Returns:
        The correct next stage if mismatch detected (and it's safe to advance), None otherwise.
    """
    stage_order = ["S0", "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10", "S11", "S12", "S13", "S14", "S15"]

    if language == "he":
        stage_indicators = {
            "S2": ["מה קרה", "מתי זה היה", "מי היה שם", "מי עוד היה"],
            "S3": ["מה הרגשת", "איזה רגש", "איפה הרגשת", "מה עבר בך", "להתעמק ברגשות"],
            "S4": ["מה עבר לך בראש", "מה חשבת", "מה אמרת לעצמך", "אמירה פנימית", "בפנים", "לא בקול"],
            # S5: require strong behavior indicators — avoid false positives from S2/S3 context
            "S5": ["מה עשית בפועל", "מה היית עושה", "אם הייתי צופה מהצד מה הייתי רואה"],
            "S6": ["מה היית רוצה", "איך היית רוצה להרגיש", "מה לומר לעצמך"],
            "S7": ["איך תקרא לפער", "בסולם", "כמה חזק הפער"],
            "S8": ["איפה עוד", "מאיפה עוד", "האם אתה מזהה", "האם זה קורה"],
            "S9": ["ככה זה אצלי", "טייס אוטומטי", "חוק פנימי", "פרכדיגמה"],
            "S10": ["אני מאמין ש", "העמדה שלי", "המציאות היא", "העולם הוא", "טריגר", "כפתור הפעלה"],
            "S11": ["מה אתה מרוויח", "מה אתה מפסיד", "מה ההפסד", "מה הרווח"],
            "S12": ["מקור", "טבע", "כוחות", "כמ״ז", "מה מדליק אור"],
            "S13": ["איזו עמדה", "מה אתה בוחר", "איזו בחירה"]
        }
    else:
        stage_indicators = {
            "S2": ["what happened", "when was", "who was there"],
            "S3": ["what did you feel", "what emotion", "where did you feel"],
            "S4": ["what went through", "what did you think", "what did you tell yourself", "inner sentence", "in your mind", "inside", "not out loud"],
            "S5": ["what did you do in practice", "what would you have done", "if i were watching"],
            "S6": ["what would you want", "how would you want to feel"],
            "S7": ["what would you call", "on a scale", "how strong"],
            "S8": ["where else", "do you recognize", "does this happen"],
            "S9": ["that's how it is for me", "autopilot", "internal rule", "paradigm"],
            "S10": ["I believe that", "my stance", "reality is", "the world is", "trigger", "activation button"],
            "S11": ["what do you gain", "what do you lose"],
            "S12": ["source", "nature", "forces", "KaMaZ", "what lifts you"],
            "S13": ["what stance", "what do you choose"]
        }

    coach_lower = coach_message.lower()
    current_idx = stage_order.index(current_step) if current_step in stage_order else -1

    # Check each stage's indicators
    for stage, indicators in stage_indicators.items():
        if any(ind in coach_lower for ind in indicators):
            if stage == current_step:
                continue  # No mismatch — correct stage

            detected_idx = stage_order.index(stage) if stage in stage_order else -1

            # RULE 1: Never skip stages — only allow advancing by exactly 1
            if detected_idx > current_idx + 1:
                logger.warning(f"[Stage Mismatch!] Coach asked {stage} but current_step={current_step} — skipping stages, BLOCKING")
                return None

            # RULE 2: Don't advance S1/S2 → S3+ without an event
            if current_step in ("S1", "S2") and stage in ("S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10", "S11", "S12", "S13"):
                if state:
                    has_event, _ = has_sufficient_event_details(state)
                    if not has_event:
                        logger.warning(f"[Stage Mismatch!] Coach asked {stage} but current_step={current_step} and NO EVENT - BLOCKING advance")
                        return None

            logger.warning(f"[Stage Mismatch!] Coach asked {stage} question but current_step={current_step}")
            logger.warning(f"[Stage Mismatch!] Question: {coach_message[:100]}")
            return stage  # Safe to advance by 1

    return None  # No mismatch detected


def has_clear_topic_for_s2(state: Dict[str, Any], user_message: Optional[str] = None) -> Tuple[bool, str]:
    """
    Minimal safety net: block S1→S2 only in extreme cases.
    Criteria are now in the prompt (s1_topic.md); this is a fallback for edge cases.
    
    IMPORTANT: user_message is the CURRENT turn's message - it's not in state yet when we validate.
    If user gives event in this message (e.g. "לפני יומיים רציתי לתרום... בעלי חשב אחרת"), we must allow.
    
    Returns:
        (has_clear_topic, reason_if_not)
    """
    messages = state.get("messages", [])
    recent_user_msgs = [
        msg.get("content", "").strip()
        for msg in messages[-8:]
        if msg.get("sender") == "user" and msg.get("content", "").strip()
    ]
    
    # ✅ FIX: Include current user message - it's not in state yet during validation!
    if user_message and user_message.strip():
        recent_user_msgs = list(recent_user_msgs)  # copy
        recent_user_msgs.append(user_message.strip())
    
    # ✅ FIX: If current message contains event (מתי, איפה, מי, מה) - allow immediately
    if user_message and len(user_message.strip()) >= 30:
        um_lower = user_message.lower()
        event_indicators_he = ["אתמול", "לפני", "שבוע", "חודש", "בעלי", "אשתי", "בן ", "בת ", "חבר", "קרה", "אמר", "דיברנו", "שיחה"]
        event_indicators_en = ["yesterday", "last week", "husband", "wife", "said", "happened", "told", "talked"]
        if any(p in um_lower for p in event_indicators_he + event_indicators_en):
            return True, ""
    
    # Block only if: 0-1 user messages (extreme case). Trust LLM when 2+
    if len(recent_user_msgs) < 2:
        return False, "need_more_clarification"
    
    # With 2+ messages, trust the prompt/LLM - topic criteria are in s1_topic.md
    return True, ""


def get_s1_explanation_for_missing_info(reason: str, language: str) -> str:
    """
    Generate explanatory response when user is frustrated in S1 but topic is not clear enough.
    
    User asked "what's missing?" - explain WHY we need more clarity.
    """
    if language == "he":
        explanations = {
            "need_more_clarification": (
                "אני מבין את השאלה. אני שואל עוד כי **צריך שהנושא יהיה מוגדר היטב** לפני שנמשיך. "
                "כדי לזהות את הדפוס שלך, אני צריך להבין במדויק על מה אתה רוצה להתאמן. "
                "מה **בדיוק** בנושא הזה מעסיק אותך? במה אתה מרגיש תקוע?"
            ),
            "too_vague": (
                "אני מבין שאתה רוצה להמשיך. אני שואל עוד כי **הנושא עדיין כללי מדי**. "
                "כדי לעזור לך באמת, אני צריך להבין - באיזה **מצבים ספציפיים** או **הקשרים** "
                "הדבר הזה מעסיק אותך במיוחד?"
            ),
            "missing_context": (
                "אני שומע אותך. אני מבקש עוד הבהרה כי **חסר לי הקשר**. "
                "כדי שנוכל לזהות את הדפוס שלך, חשוב שאבין - "
                "**עם מי** או **באיזה סיטואציות** זה מעסיק אותך במיוחד?"
            )
        }
        return explanations.get(reason, explanations["missing_context"])
    else:
        explanations = {
            "need_more_clarification": (
                "I understand you want to continue. "
                "The reason I'm asking for more clarification is that to identify your pattern, "
                "I need to understand exactly what you want to work on. "
                "Tell me - what specifically concerns you about this topic?"
            ),
            "too_vague": (
                "I understand. "
                "To really help you, I need to understand more deeply - "
                "in what situation or context does this concern you?"
            ),
            "missing_context": (
                "I hear you. "
                "To identify your pattern, it's important I understand - "
                "in what situations or with whom does this particularly concern you?"
            )
        }
        return explanations.get(reason, explanations["missing_context"])


def _s12_fallback_question(state: Optional[Dict[str, Any]], language: str) -> str:
    """S12 fallback: decide whether to ask about source or nature based on what's been collected."""
    forces = (state or {}).get("collected_data", {}).get("forces", {})
    src = forces.get("source", [])
    nat = forces.get("nature", [])
    if len(src) >= 6 and len(nat) >= 6:
        if language == "he":
            return "יש לנו כרטיס כוחות מלא — 6 מקור ו-6 טבע. בוא נסכם ונמשיך."
        return "We have a full forces card — 6 source and 6 nature. Let's summarize and continue."
    if len(src) >= 6:
        if len(nat) == 0:
            if language == "he":
                return "עכשיו לצד הטבע — מה הדבר הכבד, ההגנה או הדחף שמוכר לך בחיים? מה מושך אותך למטה?"
            return "Now for the nature side — what is the heavy thing, the defense or urge you recognize? What pulls you down?"
        if language == "he":
            return f"יש לנו כבר {len(nat)} תכונות טבע. מעבר לאלה, מה עוד מושך אותך למטה או מקשה עלייך?"
        return f"We have {len(nat)} nature traits so far. Beyond those, what else pulls you down?"
    if len(src) >= 3:
        if language == "he":
            return "עכשיו לצד הטבע — אילו תכונות ונטיות טבעיות שלך מוכרות לך, הכלים שאיתם אתה פועל בעולם?"
        return "Now for the nature side — what needs, defenses or urges do you recognize that pull you down?"
    if language == "he":
        return "איזה אור או ערכים את מזהה בעצמך כשאת במיטבך?"
    return "What light or values do you recognize in yourself when you're at your best?"


def get_next_step_question(current_step: str, language: str = "he", state: Optional[Dict[str, Any]] = None) -> str:
    """
    Get appropriate next question based on current step (for loop prevention).

    Instead of always jumping to S4, this returns the right question for progression.
    """
    if language == "he":
        step_questions = {
            "S0": "על מה תרצה להתאמן?",
            "S1": "עכשיו כדי שנוכל להבין לעומק, אני מבקש שתשתף אותי בסיפור אחד ספציפי – שיחה או אינטראקציה שהתרחשה לאחרונה, עם אנשים נוספים, שבה הייתה סערה רגשית. ספר לי: עם מי זה היה? מתי? מה קרה שם?",  # Move to S2! (avoid "הרגשת" - triggers S3 mismatch)
            "S2": "ספר לי על רגע אחד ספציפי שבו זה קרה - מתי זה היה?",
            "S3": "אני מבין. עכשיו אני רוצה להבין את הרגשות באותו רגע — מה הרגשת?",
            "S4": "מה האמירה הפנימית שעברה לך בראש באותו רגע — מה שחשבת לעצמך בפנים, לא בהכרח מה שנאמר בקול?",
            "S5": "מה עשית בפועל? איך הגבת?",
            "S6": "מה היית רוצה לעשות במקום? איך היית רוצה להרגיש? מה היית רוצה לומר לעצמך?",
            "S7": "איך תקרא לפער הזה? תן לו שם משלך.",
            "S8": "איפה עוד זה קורה?",
            "S9": "מהו ה'ככה זה אצלי' שממנו מופיע הדפוס הזה?",
            "S10": "מאיזו תפיסת מציאות או אמונה הפרכדיגמה הזו נובעת? מה מדליק אותה?",
            "S11": "מה אתה מרוויח מלהחזיק בתפיסת המציאות ובעמדה שזיהינו — לא רק מהדפוס בשטח?",
            "S12": _s12_fallback_question(state, "he"),
            "S13": "איזו עמדה חדשה אתה בוחר?",
            "S14": "איפה הבחירה הזו מובילה אותך?",
            "S15": "מה תעשה בפעם הבאה?"
        }
    else:
        step_questions = {
            "S0": "What would you like to work on?",
            "S1": "Tell me about one specific time when this happened - when was it?",  # Move to S2!
            "S2": "Tell me about one specific moment when this happened - when was it?",
            "S3": "I understand. Now I want to hear — what did you **feel** in that moment?",
            "S4": "What was the **inner** sentence in your mind then — what you were saying to yourself **inside**, not necessarily out loud?",
            "S5": "What did you actually do? How did you respond?",
            "S6": "What would you have wanted to do instead? How would you want to feel? What would you want to tell yourself?",
            "S7": "What would you call this gap? Give it a name.",
            "S8": "Where else does this happen?",
            "S9": "What is the 'that's how it is for me' from which this pattern emerges?",
            "S10": "From what reality perception or belief does this paradigm stem? What activates it?",
            "S11": "What do you gain from holding the stance and reality-perception we named—not only from the surface pattern?",
            "S12": _s12_fallback_question(state, "en"),
            "S13": "What new stance do you choose?",
            "S14": "Where does this choice lead you?",
            "S15": "What will you do next time?"
        }
    
    return step_questions.get(current_step, "בוא נמשיך הלאה." if language == "he" else "Let's continue.")


def detect_re_asking_for_event(
    coach_message: str,
    state: Dict[str, Any],
    language: str = "he",
    user_message: Optional[str] = None
) -> Optional[Tuple[str, str]]:
    """
    If coach asks for event again but user already gave full event - override with
    the *next valid stage question* (usually S3 from S2).
    Prevents the "ספרתי לך על הרגע במגרש" loop.
    Also runs in S1 when user_message contains event (e.g. "אתמול עם בעלי...").
    """
    current_step = state.get("current_step", "")
    if current_step not in ("S1", "S2", "S3"):
        return None
    coach_lower = coach_message.lower()
    event_asking_phrases = [
        "אירוע ספציפי", "תיקח אותי לרגע", "ספר לי על אירוע",
        "פעם אחת ספציפית", "רגע מסוים שבו", "מתי זה היה", "עם מי זה היה"
    ]
    if not any(p in coach_lower for p in event_asking_phrases):
        return None
    has_event, _ = has_sufficient_event_details(state)
    # S1: user may have given event in current message (not yet in state)
    user_gave_event_in_msg = False
    if current_step == "S1" and user_message and len(user_message.strip()) >= 30:
        um_lower = user_message.lower()
        event_indicators = ["אתמול", "לפני", "שבוע", "חודש", "בעלי", "אשתי", "בן ", "בת ", "חבר", "קרה", "אמר", "דיברנו", "שיחה", "yesterday", "last week", "husband", "wife", "said", "happened"]
        user_gave_event_in_msg = any(p in um_lower for p in event_indicators)
    if not has_event and not user_gave_event_in_msg:
        return None
    current_step = state.get("current_step", "S2")
    logger.warning(f"[Safety Net] Coach re-asking for event but user already gave it - overriding with stage-aware next question")

    if current_step == "S1":
        # User gave event in S1 message - move to S3 (emotions) to avoid re-asking
        if language == "he":
            return ("מצטער על החזרה! שמעתי את האירוע. עכשיו בוא ניכנס פנימה - מה הרגשת באותו רגע?", "S3")
        return ("Sorry for repeating! I heard the event. Now let's go into that moment - what did you feel right then?", "S3")

    if current_step == "S2":
        if language == "he":
            return (
                "מצטער על החזרה! שמעתי את האירוע. עכשיו בוא ניכנס פנימה לרגע הזה - מה הרגשת באותו רגע?",
                "S3",
            )
        return (
            "Sorry for repeating! I heard the event. Now let's go into that moment - what did you feel right then?",
            "S3",
        )

    # If we're already in S3 and still got an event-reask, move to S4 question.
    if language == "he":
        return (
            "מצטער על החזרה! כבר יש לנו את האירוע. עכשיו — מה האמירה **הפנימית** שעברה לך בראש באותו רגע (לא בהכרח מה שנאמר בקול)?",
            "S4",
        )
    return (
        "Sorry for repeating! We already have the event. What was the **inner** sentence in your mind in that moment—not necessarily anything said out loud?",
        "S4",
    )


def check_repeated_question(coach_message: str, history: list, current_step: str, language: str = "he", user_message: Optional[str] = None) -> Optional[Tuple[str, Optional[str]]]:
    """
    Check if coach is repeating a question that was already answered or sent recently.
    
    Returns:
        None if no override needed.
        str: correction message only (step unchanged).
        (str, str): (correction message, step_override) when we should advance (e.g. S1→S3).
    """
    # Get recent messages
    recent_coach_messages = [
        msg.get("content", "") for msg in history[-8:]
        if msg.get("sender") in ["coach", "assistant"]
    ]
    
    recent_user_messages = [
        msg.get("content", "").lower() for msg in history[-4:]
        if msg.get("sender") == "user"
    ]
    
    # === CRITICAL: S0/S1/S2 + emotions question without event = wrong! Block immediately ===
    if current_step in ("S0", "S1", "S2"):
        emotions_indicators_he = [
            "מה הרגשת", "איזה רגש", "להתעמק ברגשות", "מה עבר בך", "איפה הרגשת",
            "עכשיו אני רוצה להתעמק ברגשות", "מה הרגשת באותו רגע"  # exact phrases from bug
        ]
        emotions_indicators_en = ["what did you feel", "what emotion", "delve into emotions", "how did you feel"]
        indicators = emotions_indicators_he if language == "he" else emotions_indicators_en
        coach_lower = coach_message.lower()
        if any(ind in coach_lower for ind in indicators):
            _bsd_log("REPETITION_RULE", rule="S1_emotions_question", step=current_step)
            logger.warning(f"[Safety Net] {current_step} but coach asked emotions question - BLOCKING (no event yet!)")
            return (get_next_step_question(current_step, language), None)
    
    if language == "he":
        # === CRITICAL: Check if user said they're done ===
        import re
        
        # Phrases (can appear anywhere)
        completion_phrases = [
            "זה מסכם", "זה הכל", "כל הרגשות", "זה כל הרגשות",
            "די לי", "כבר כתבתי", "אמרתי את כל", "זה מספיק", 
            "סיימתי", "זה מה שיש", "אין יותר", "אין עוד",
            # NEW: From infinite loop bug analysis
            "לא קרה כלום", "לא קרה שום דבר", "לא היה כלום",
            "כתבתי לך", "אמרתי לך", "עניתי כבר", "עניתי על זה",
            "מה עכשיו", "אולי נמשיך", "בוא נמשיך"
        ]
        
        # Short words (need word boundaries)
        completion_words = ["זהו", "די", "מספיק", "הכל"]
        
        user_said_done = any(
            any(phrase in msg for phrase in completion_phrases) or
            any(re.search(rf'\b{word}\b', msg) for word in completion_words)
            for msg in recent_user_messages
        )
        
        # === Check for "מה עוד?" variants (most common loop) ===
        asking_what_else = any(
            pattern in coach_message.lower()
            for pattern in ["מה עוד", "עוד משהו", "מה נוסף"]
        )
        
        # Count how many "מה עוד?" questions in recent history
        what_else_count = sum(
            1 for msg in recent_coach_messages
            if any(pattern in msg for pattern in ["מה עוד", "עוד משהו"])
        )
        
        # S1: If user gave event (in current or recent msg) and coach asks "מה עוד" - progress, don't loop
        event_indicators = ["אתמול", "לפני", "שבוע", "חודש", "בעלי", "אשתי", "בן ", "בת ", "חבר", "קרה", "אמר", "דיברנו", "שיחה"]
        all_user_text = list(recent_user_messages)
        if user_message and user_message.strip():
            all_user_text.append(user_message.strip().lower())
        user_gave_event = any(any(p in t for p in event_indicators) for t in all_user_text if len(t) >= 20)
        if current_step == "S1" and user_gave_event and asking_what_else:
            _bsd_log("REPETITION_RULE", rule="S1_user_gave_event_what_else", step=current_step)
            logger.warning(f"[Safety Net] S1: User gave event, coach asking 'מה עוד?' - progressing to S3")
            msg = "מצטער על החזרה! שמעתי את האירוע. עכשיו בוא ניכנס פנימה - מה הרגשת באותו רגע?" if language == "he" else "Sorry for repeating! I heard the event. Now let's go into that moment - what did you feel right then?"
            return (msg, "S3")  # Advance to S3
        
        # If user said done + coach asking "what else?" again = LOOP!
        if user_said_done and asking_what_else:
            _bsd_log("REPETITION_RULE", rule="user_said_done_but_what_else", step=current_step)
            logger.warning(f"[Safety Net] User said done, but coach asking 'מה עוד?' - BLOCKING")
            return (get_next_step_question(current_step, language), None)
        
        # If "מה עוד?" asked 3+ times = LOOP!
        if what_else_count >= 3:
            _bsd_log("REPETITION_RULE", rule="what_else_3plus", count=what_else_count, step=current_step)
            logger.warning(f"[Safety Net] 'מה עוד?' asked {what_else_count} times - BLOCKING")
            return (get_next_step_question(current_step, language), None)
        
        # === Check if coach is sending the EXACT same message again ===
        if coach_message in recent_coach_messages[-2:]:
            _bsd_log("REPETITION_RULE", rule="exact_repeat", step=current_step)
            logger.warning(f"[Safety Net] Detected EXACT repeated message")
            return (get_next_step_question(current_step, language), None)
        
        # === Generic patterns (S1 loop: "תוכל לספר לי יותר" etc.) ===
        # SKIP override if user asked for clarification - coach's response is explanation, not a loop
        clarification_phrases_he = ["מה כוונה", "מה הכוונה", "לא הבנתי", "להבין", "להסביר", "מה את מתכוונת", "מה אתה מתכוון"]
        user_asked_clarification = user_message and any(
            p in user_message.strip().lower() for p in clarification_phrases_he
        )
        # SKIP override if coach already asks for event - that's progression, not a loop!
        event_asking_he = ["אירוע ספציפי", "ספר לי על אירוע", "פעם אחת ספציפית", "רגע מסוים שבו", "מתי זה היה", "עם מי זה היה"]
        coach_asks_for_event = any(p in coach_message for p in event_asking_he)
        if not user_asked_clarification and not coach_asks_for_event:
            generic_patterns = [
                "ספר לי עוד על הרגע הזה",
                "מה בדיוק קרה",
                "ספר לי יותר על",
                "תוכל לספר לי יותר",
                "תוכל לספר לי יותר על",
                "מה בדיוק ב", "מה בדיוק היית", "מה בדיוק",
                "מה בזה מעסיק", "מה בזה מעסיק אותך",  # S1 drilling loop
                "על איזה היבט", "מה בדיוק היית רוצה",  # S1 drilling variants
            ]
            
            generic_count = sum(
                1 for msg_content in recent_coach_messages
                if any(pattern in msg_content for pattern in generic_patterns)
            )
            
            # S1: trigger after 2 (not 3) - catch loop earlier. Advance to S2 when topic is clear.
            threshold = 2 if current_step == "S1" else 3
            if generic_count >= threshold:
                _bsd_log("REPETITION_RULE", rule="generic_patterns", count=generic_count, threshold=threshold, step=current_step)
                logger.warning(f"[Safety Net] Too many generic questions ({generic_count})")
                # In S1: advance to S2 (ask for event) to break the drilling loop
                step_override = "S2" if current_step == "S1" and len(recent_user_messages) >= 2 else None
                return (get_next_step_question(current_step, language), step_override)
    
    else:  # English
        # Check if user said they're done
        completion_keywords = [
            "that's all", "that's it", "all the", "i'm done",
            "that's everything", "nothing else", "no more",
            # NEW: From infinite loop bug analysis
            "nothing happened", "nothing else happened",
            "i told you", "already told", "already answered",
            "what now", "let's continue", "let's move on"
        ]
        
        user_said_done = any(
            keyword in msg for msg in recent_user_messages
            for keyword in completion_keywords
        )
        
        asking_what_else = any(
            pattern in coach_message.lower()
            for pattern in ["what else", "anything else", "what more"]
        )
        
        what_else_count = sum(
            1 for msg in recent_coach_messages
            if "what else" in msg.lower() or "anything else" in msg.lower()
        )
        
        if user_said_done and asking_what_else:
            logger.warning(f"[Safety Net] User said done, but coach asking 'what else?' - BLOCKING")
            return (get_next_step_question(current_step, language), None)
        
        if what_else_count >= 3:
            logger.warning(f"[Safety Net] 'What else?' asked {what_else_count} times - BLOCKING")
            return (get_next_step_question(current_step, language), None)
        
        if coach_message in recent_coach_messages[-2:]:
            logger.warning(f"[Safety Net] Detected EXACT repeated message")
            return (get_next_step_question(current_step, language), None)
        
        # === Generic patterns (English S1 loop) ===
        # SKIP override if user asked for clarification
        clarification_phrases_en = ["what do you mean", "what do you mean by", "i don't understand", "can you explain", "clarify", "what are you asking"]
        user_asked_clarification = user_message and any(
            p in user_message.strip().lower() for p in clarification_phrases_en
        )
        # SKIP override if coach already asks for event
        event_asking_en = ["specific event", "tell me about a time", "when was it", "who was there", "one specific time"]
        coach_asks_for_event = any(p in coach_message.lower() for p in event_asking_en)
        if not user_asked_clarification and not coach_asks_for_event:
            generic_patterns_en = [
                "tell me more about",
                "can you tell me more",
                "what exactly about",
                "what specifically"
            ]
            generic_count = sum(
                1 for msg_content in recent_coach_messages
                if any(pattern in msg_content.lower() for pattern in generic_patterns_en)
            )
            threshold = 2 if current_step == "S1" else 3
            if generic_count >= threshold:
                logger.warning(f"[Safety Net] Too many generic questions ({generic_count})")
                return (get_next_step_question(current_step, language), None)
    
    return None


async def user_already_gave_emotions_llm(state: Dict[str, Any], llm, language: str = "he") -> bool:
    """
    Use LLM to detect if user already shared emotions (smart detection).
    More accurate than keyword list - detects "רע", "חנוק", "לא טבעי", etc.
    """
    messages = state.get("messages", [])
    recent_user_messages = [
        msg.get("content", "")
        for msg in messages[-6:]
        if msg.get("sender") == "user" and msg.get("content")
    ]
    
    if not recent_user_messages:
        return False
    
    if language == "he":
        prompt = f"""האם במסרים הבאים המשתמש שיתף רגשות?

רגשות = כעס, עצב, שמחה, פחד, קנאה, תסכול, רע, טוב, חנוק, נזהר, חסום, וכו'

מסרים:
{chr(10).join(f"- {msg}" for msg in recent_user_messages)}

ענה רק: כן או לא"""
    else:
        prompt = f"""Did the user share emotions in the following messages?

Emotions = anger, sadness, joy, fear, jealousy, frustration, bad, good, stuck, scared, etc.

Messages:
{chr(10).join(f"- {msg}" for msg in recent_user_messages)}

Answer only: yes or no"""
    
    try:
        detection_messages = [
            SystemMessage(content="You detect emotions in text." if language == "en" else "אתה מזהה רגשות בטקסט."),
            HumanMessage(content=prompt)
        ]
        
        response = await _ainvoke_with_prompt_cache(
            llm,
            detection_messages,
            cache_key=f"{os.getenv('AZURE_OPENAI_PROMPT_CACHE_KEY_PREFIX', 'bsd_v2')}:emotion_detection:{language}",
        )
        answer = response.content.strip().lower()
        
        has_emotions = "כן" in answer or "yes" in answer
        logger.info(f"[Emotion Detection] LLM detected emotions: {has_emotions}")
        return has_emotions
        
    except Exception as e:
        logger.error(f"[Emotion Detection] LLM call failed: {e}")
        # Fallback to simple keyword check
        return user_already_gave_emotions_simple(state)


def user_already_gave_emotions_simple(state: Dict[str, Any], last_turns: int = 3) -> bool:
    """
    Fallback: Simple keyword-based emotion detection.
    Used if LLM detection fails.
    """
    emotion_keywords_he = [
        "קנאה", "כעס", "עצב", "שמחה", "פחד", "תסכול", "אכזבה",
        "גאווה", "בושה", "אשם", "מבוכה", "עלבון", "ניצול",
        # Extended list
        "רע", "טוב", "חנוק", "נזהר", "לא טבעי", "מתוח", "לחוץ",
        "מבולבל", "מופתע", "נעלב", "מוטרד", "דאוג",
        "הרגשתי", "מרגיש"
    ]
    emotion_keywords_en = [
        "jealous", "anger", "sad", "happy", "fear", "frustrat",
        "disappoint", "proud", "shame", "guilt", "embarrass",
        "bad", "good", "stuck", "scared", "nervous", "worried",
        "felt", "feeling"
    ]
    
    messages = state.get("messages", [])
    recent_user_messages = [
        msg.get("content", "").lower() 
        for msg in messages[-last_turns * 2:] 
        if msg.get("sender") == "user" and msg.get("content")
    ]
    
    for msg in recent_user_messages:
        if any(emotion in msg for emotion in emotion_keywords_he):
            return True
        if any(emotion in msg for emotion in emotion_keywords_en):
            return True
    
    return False


def user_already_gave_emotions(state: Dict[str, Any], last_turns: int = 3) -> bool:
    """
    Synchronous wrapper for backwards compatibility.
    Uses simple keyword detection.
    
    For better detection, use user_already_gave_emotions_llm() in async context.
    """
    return user_already_gave_emotions_simple(state, last_turns)


# ── S3: emotional congruence (prompt says probe joy-in-tragedy etc.; LLM often skips) ──
_S3_POSITIVE_EMOTION_HE = (
    "שמחה",
    "אושר",
    "הקלה",
    "נחת",
    "שמח",
    "מאושר",
    "עליז",
    "נהנה",
    "מרוצה",
)
_S3_NEGATIVE_EMOTION_HE = (
    "עצב",
    "כעס",
    "פחד",
    "בושה",
    "אשמה",
    "תסכול",
    "דכאון",
    "דכדוך",
    "עלבון",
    "חרדה",
    "בדידות",
    "אכזבה",
    "זעם",
)
_DISTRESS_CONTEXT_HE = (
    "הרבצ",
    "הכיתי",
    "מכות",
    "אלימות",
    "כמו זבל",
    " זבל",
    "אבא בלאי",
    "התפרצ",
    "צעקתי",
    "בכיתי",
)

_S3_POSITIVE_EMOTION_EN = (
    "joy",
    "happy",
    "happiness",
    "relief",
    "relieved",
    "glad",
    "cheerful",
    "pleased",
    "delighted",
)
_S3_NEGATIVE_EMOTION_EN = (
    "sad",
    "sadness",
    "anger",
    "angry",
    "fear",
    "afraid",
    "shame",
    "guilty",
    "guilt",
    "frustrat",
    "anxious",
    "anxiety",
    "disappoint",
    "lonely",
    "hurt",
    "rage",
)
_DISTRESS_CONTEXT_EN = (
    " hit ",
    "beating",
    "violence",
    "trash",
    "terrible",
    "awful",
    " cried",
    " yelled",
    " hit my",
)


def _s3_token_padded_blob(text: str) -> str:
    """Spaces around tokens for substring checks; normalize punctuation."""
    t = (text or "").lower()
    t = re.sub(r"[\.,;:!?\u2026…]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return f" {t} " if t else "  "


def _s3_recent_user_blob(state: Dict[str, Any], user_message: Optional[str], max_msgs: int = 16) -> str:
    parts: List[str] = []
    for msg in (state.get("messages") or [])[-max_msgs:]:
        if msg.get("sender") == "user" and msg.get("content"):
            parts.append(str(msg.get("content", "")))
    if user_message and user_message.strip():
        parts.append(user_message.strip())
    return _s3_token_padded_blob("\n".join(parts))


def _s3_he_word_present(pad: str, word: str) -> bool:
    w = word.lower().strip()
    if not w or len(pad) < 3:
        return False
    if f" לא {w} " in pad or pad.startswith(f"לא {w} "):
        return False
    if f" {w} " in pad:
        return True
    return False


def _s3_en_word_present(pad: str, word: str) -> bool:
    w = word.lower().strip()
    if not w:
        return False
    if re.search(rf"\bnot\s+{re.escape(w)}\b", pad):
        return False
    if re.search(rf"\b{re.escape(w)}\b", pad):
        return True
    return False


def s3_emotional_congruence_emotion_needed(
    user_message: Optional[str],
    state: Dict[str, Any],
    language: str,
) -> Optional[str]:
    """
    If the user named a typically 'positive' emotion in a painful / mixed context,
    return one surface label (Hebrew or English) we must ask about before leaving S3.

    Heuristic only (no extra LLM call). Mirrors s3_emotions.md / persona emotional-congruence rule.
    """
    if not user_message or not str(user_message).strip():
        return None
    um_pad = _s3_token_padded_blob(user_message)
    blob_pad = _s3_recent_user_blob(state, user_message)

    if language == "he":
        pos_found = [w for w in _S3_POSITIVE_EMOTION_HE if _s3_he_word_present(um_pad, w)]
        if not pos_found:
            return None
        neg_same_turn = any(_s3_he_word_present(um_pad, w) for w in _S3_NEGATIVE_EMOTION_HE)
        distress = any(d in blob_pad for d in _DISTRESS_CONTEXT_HE)
        neg_in_blob = any(_s3_he_word_present(blob_pad, w) for w in _S3_NEGATIVE_EMOTION_HE)
        if neg_same_turn or (distress and (neg_in_blob or distress)):
            return pos_found[0]
        return None

    pos_found = [w for w in _S3_POSITIVE_EMOTION_EN if _s3_en_word_present(um_pad, w)]
    if not pos_found:
        return None
    neg_same_turn = any(_s3_en_word_present(um_pad, w) for w in _S3_NEGATIVE_EMOTION_EN)
    distress = any(d in blob_pad for d in _DISTRESS_CONTEXT_EN)
    neg_in_blob = any(_s3_en_word_present(blob_pad, w) for w in _S3_NEGATIVE_EMOTION_EN)
    if neg_same_turn or (distress and (neg_in_blob or distress)):
        return pos_found[0]
    return None


def coach_addresses_s3_emotional_congruence(
    coach_message: str, positive_emotion: str, language: str
) -> bool:
    """True if coach already probed incongruence for this emotion (or generic surprise probe)."""
    if not coach_message or not positive_emotion:
        return False
    cm = coach_message.lower()
    pe = positive_emotion.lower()
    if language == "he":
        if "מפתיע" in cm:
            return True
        if "מפתיעה" in cm:
            return True
        if "הופיע" in cm and "איך" in cm:
            return True
        if pe in cm and any(x in cm for x in ("ספר", "תספר", "יותר על", "איך דווקא", "באותו רגע")):
            return True
    else:
        if "surpris" in cm:
            return True
        if "show up" in cm or "showed up" in cm:
            return True
        if pe in cm and any(x in cm for x in ("tell me more", "how did", "in that moment")):
            return True
    return False


def s3_emotional_congruence_followup_message(positive_emotion: str, language: str) -> str:
    if language == "he":
        return (
            f"{positive_emotion} לצד הרגשות הקשים שתיארת – זה מפתיע אותי קצת. "
            f"איך דווקא {positive_emotion} הופיעה שם, באותו רגע?"
        )
    pe = positive_emotion.strip()
    return (
        f"{pe.capitalize()} alongside the harder feelings you described – that surprises me a little. "
        f"How did {pe} show up there, in that moment?"
    )


def detect_stuck_loop(state: Dict[str, Any], last_n: int = 4) -> bool:
    """
    Detect if coach is stuck repeating the same question.
    """
    messages = state.get("messages", [])
    recent_coach = [
        msg.get("content", "")
        for msg in messages[-last_n:]
        if msg.get("sender") == "coach" and msg.get("content")
    ]
    
    if len(recent_coach) < 2:
        return False
    
    # Check exact repetition
    if recent_coach[-1] == recent_coach[-2]:
        logger.warning(f"[Loop Detection] Exact repetition detected!")
        return True
    
    # Check similar questions
    key_phrases = ["מה עוד קרה", "מה הרגשת", "what else happened", "what did you feel"]
    for phrase in key_phrases:
        count = sum(1 for msg in recent_coach if phrase in msg)
        if count >= 2:
            logger.warning(f"[Loop Detection] Repeated question detected: '{phrase}' x{count}")
            return True
    
    return False


def count_pattern_examples_in_s7(state: Dict[str, Any]) -> int:
    """
    Count how many pattern examples user gave in S7 (by content, not just turns).
    """
    messages = state.get("messages", [])
    
    # Get user messages (approximate S7 by looking at recent messages)
    user_msgs = [
        msg.get("content", "")
        for msg in messages[-12:]
        if msg.get("sender") == "user" and msg.get("content")
    ]
    
    if not user_msgs:
        return 0
    
    all_text = " ".join(user_msgs)
    example_count = 0
    
    # Method 1: Count explicit example markers
    example_count += all_text.count("למשל")
    example_count += all_text.count("גם")
    example_count += all_text.count("וגם")
    
    # Method 2: Count location/context indicators
    # "עם חברים", "בעבודה", "עם בן הזוג"
    context_patterns = [
        "עם חברים", "עם משפחה", "עם בן הזוג", "עם אישתי", "עם בעלי",
        "בעבודה", "בבית", "במשרד", "בפגישה",
        "with friends", "with family", "at work", "at home"
    ]
    
    for pattern in context_patterns:
        if pattern in all_text:
            example_count += 1
    
    # Method 3: Check if user explicitly said multiple places
    multiple_indicators = [
        "בהרבה מקומות", "בכל מקום", "בהמון", "בכמה",
        "in many places", "everywhere", "in multiple"
    ]
    
    if any(ind in all_text for ind in multiple_indicators):
        example_count += 2  # "many places" = at least 2 examples
    
    logger.info(f"[Pattern Examples] Counted {example_count} examples in S7")
    return example_count


def user_said_already_gave_examples(user_message: str) -> bool:
    """Check if user explicitly said they already gave examples"""
    phrases_he = [
        "אמרתי כבר", "כבר אמרתי", "כבר נתתי",
        "זה מופיע ב", "זה קורה ב",
        "אמרתי לך"
    ]
    phrases_en = [
        "i already said", "already told", "already gave",
        "it happens in", "it occurs in"
    ]
    
    msg_lower = user_message.lower()
    return any(p in msg_lower for p in phrases_he + phrases_en)


async def validate_situation_quality(state: Dict[str, Any], llm, language: str = "he") -> Tuple[bool, Optional[str]]:
    """
    Validate that the situation (S2) meets basic criteria using FAST rule-based checks.
    We rely on the LLM's prompt instructions for detailed validation to avoid double LLM calls.
    
    This function only performs lightweight checks to catch obvious issues.
    
    Returns:
        (is_valid, guidance_message_if_invalid)
    """
    messages = state.get("messages", [])
    
    # Get user messages from S2
    user_msgs_s2 = [
        msg.get("content", "")
        for msg in messages[-20:]
        if msg.get("sender") == "user" and msg.get("content")
    ]
    
    if len(user_msgs_s2) < 2:
        # Not enough data yet
        return True, None
    
    situation_text = "\n".join(user_msgs_s2[-5:])  # Last 5 user messages
    situation_lower = situation_text.lower()
    
    # FAST rule-based checks (no LLM call!)
    
    # Check 1: Basic length (too short = not enough details)
    if len(situation_text) < 50:
        logger.info(f"[Situation Validation] Too short ({len(situation_text)} chars)")
        return True, None  # Let LLM handle it
    
    # Check 2: "I was alone" = no interpersonal arena
    alone_indicators = ["הייתי לבד", "הייתי בבית לבד", "לבד בבית", "i was alone", "by myself", "all alone"]
    if any(ind in situation_lower for ind in alone_indicators):
        logger.info(f"[Situation Validation] Detected 'alone' situation - needs interpersonal")
        if language == "he":
            return False, """אני מבין את החוויה שתיארת. כדי לזהות דפוס אנחנו מחפשים אירוע שהיו מעורבים בו אנשים נוספים מלבדיך.

בוא ננסה משהו אחר - ספר לי על **אירוע מהחיים שלך** (יכול להיות מהעבודה, עם חברים, עם משפחה, בכל מצב) שבו היו אנשים אחרים וחווית סערה רגשית.

**חשוב:** האירוע לא חייב להיות קשור לנושא האימון - הדפוס שלך מתגלה בכל תחומי החיים, ולפעמים דווקא באירוע מתחום אחר לגמרי."""
        else:
            return False, "I understand the experience you described. To identify a pattern we're looking for an event where other people were involved besides you. Let's try something else - tell me about **an event from your life** (can be from work, with friends, with family, any situation) where other people were present and you experienced emotional turmoil. **Important:** The event doesn't have to be related to the coaching topic - your pattern shows up in all areas of life, sometimes most clearly in a completely different area."
    
    # All basic checks passed - let the LLM prompt handle detailed validation
    logger.info(f"[Situation Validation] Basic checks passed (fast mode, no LLM call)")
    return True, None


def user_wants_to_continue(user_message: str) -> bool:
    """
    Check if user is signaling they want to move forward.
    Indicators: "already told you", "let's continue", "nothing happened"
    
    NOTE: This is just an INDICATOR. Don't automatically allow transition!
    Check if we have sufficient info first, then explain if not.
    """
    continue_signals = [
        # Hebrew
        "כתבתי לך", "אמרתי לך", "עניתי", "כבר אמרתי",
        "לא קרה כלום", "לא קרה שום דבר", "לא היה",
        "אולי נמשיך", "בוא נמשיך", "מה עכשיו",
        "זהו", "די", "אין עוד",
        
        # English
        "i told you", "already said", "already answered",
        "nothing happened", "nothing else",
        "let's continue", "let's move on", "what now"
    ]
    
    msg_lower = user_message.lower()
    return any(signal in msg_lower for signal in continue_signals)


def _check_event_criteria_bsd(state: Dict[str, Any], language: str = "he", current_message: Optional[str] = None) -> Tuple[bool, List[str]]:
    """
    BSD methodology: אירוע מפורט = מתי + איפה + מי + מה קרה.
    Returns (has_sufficient, list of missing: "מתי"|"איפה"|"מי"|"מה").
    
    current_message: the user's current message (may not be in state yet).
    """
    collected = _safe_collected_dict(state.get("collected_data"))
    event_desc = collected.get("event_description") or ""
    messages = state.get("messages", [])
    recent_user = [
        msg.get("content", "")
        for msg in messages[-10:]
        if isinstance(msg, dict) and (msg.get("sender") == "user" or msg.get("role") == "user") and msg.get("content")
    ]
    # Include current user message even if not yet saved to state
    if current_message and current_message not in recent_user:
        recent_user.append(current_message)
    all_text = " ".join(recent_user).lower() if recent_user else ""

    # Fast path: LLM extracted structured event
    if event_desc and len(event_desc.strip()) >= 40:
        return True, []

    if len(recent_user) < 2:
        return False, ["מתי", "איפה", "מי", "מה"]

    missing: List[str] = []

    # מתי - מסגרת זמן ספציפית (לא "כשאני לחוץ" - זה תנאי, לא זמן)
    mati_he = ["אתמול", "שבועיים", "לפני שבוע", "לפני חודש", "ביום שישי", "בשבוע שעבר", "בחודש שעבר", "לא מזמן", "לאחרונה"]
    mati_en = ["yesterday", "last week", "last month", "a few weeks", "recently"]
    mati_ok = any(p in all_text for p in mati_he) or any(p in all_text for p in mati_en)
    if not mati_ok:
        missing.append("מתי")

    # איפה - מיקום/זירה
    eyfa_he = ["בבית", "בחדר", "בסלון", "בעבודה", "במשרד", "בפגישה", "באוטו", "במטבח", "בכניסה"]
    eyfa_en = ["at home", "at work", "in the", "in a meeting"]
    eyfa_ok = any(p in all_text for p in eyfa_he) or any(p in all_text for p in eyfa_en)
    if not eyfa_ok:
        missing.append("איפה")

    # מי - אנשים מעורבים (לא "אני" לבד)
    mi_he = ["אשתי", "בעלי", "בן ", "בת ", "חבר", "עמית", "מנהל", "בוס", "ילדים", "משפחה", "עם ", "איתה", "איתו"]
    mi_en = ["wife", "husband", "son", "daughter", "friend", "boss", "manager", "with "]
    mi_ok = any(p in all_text for p in mi_he) or any(p in all_text for p in mi_en)
    if not mi_ok:
        missing.append("מי")

    # מה - מה קרה (אינטראקציה, דיאלוג, תגובה)
    ma_he = ["קרה", "אמר", "אמרה", "שאל", "הגיב", "נאמר", "נפגע", "דיברנו", "שיחה", "מריבה", "ראיתי", "שמעתי", "מתייחס"]
    ma_en = ["said", "asked", "happened", "told", "talked", "argued", "saw", "heard"]
    ma_ok = any(p in all_text for p in ma_he) or any(p in all_text for p in ma_en)
    if not ma_ok:
        missing.append("מה")

    # BSD: אם יש 3+ מ-4 = מספיק (גמישות סבירה)
    has_enough = (mati_ok and mi_ok and ma_ok) or (eyfa_ok and mi_ok and ma_ok)
    if has_enough:
        return True, []
    return False, missing if missing else ["מתי", "איפה", "מי", "מה"]


def has_sufficient_event_details(state: Dict[str, Any], current_message: Optional[str] = None) -> Tuple[bool, str]:
    """
    Check if we have enough event details per BSD: מתי, איפה, מי, מה קרה.
    Returns (has_sufficient, reason_if_not) - reason is comma-separated missing criteria.
    
    current_message: the user's current message (may not be in state yet).
    """
    has_enough, missing = _check_event_criteria_bsd(state, current_message=current_message)
    if has_enough:
        return True, ""
    if not missing:
        return False, "need_more_responses"
    return False, ",".join(missing)


def get_explanatory_response_for_missing_details(reason: str, language: str) -> str:
    """
    BSD-aligned: ask TARGETED questions based on what's missing (מתי, איפה, מי, מה).
    """
    missing = [m.strip() for m in reason.split(",") if m.strip()] if reason else []
    if not missing:
        missing = ["מתי", "איפה", "מי", "מה"]

    if language == "he":
        # שאלות ממוקדות לפי מה שחסר (BSD: מתי, איפה, מי, מה)
        q = []
        if "מתי" in missing:
            q.append("מתי זה היה לאחרונה? לפני שבוע? אתמול?")
        if "איפה" in missing:
            q.append("איפה הייתם? בבית? בעבודה? בשיחה?")
        if "מי" in missing:
            q.append("עם מי היה? מי עוד היה שם?")
        if "מה" in missing:
            q.append("מה בדיוק קרה? מה נאמר? איך הגיבו?")
        if not q:
            q = ["מה בדיוק קרה שם?"]
        prefix = "אני מבין שאתה רוצה להמשיך. כדי שנוכל לזהות את הדפוס, אני צריך רגע אחד ספציפי. "
        return prefix + " ".join(q)
    else:
        q = []
        if "מתי" in missing:
            q.append("When did it happen? Last week? Recently?")
        if "איפה" in missing:
            q.append("Where were you? At home? At work?")
        if "מי" in missing:
            q.append("Who was there? Who else was involved?")
        if "מה" in missing:
            q.append("What exactly happened? What was said? How did they react?")
        if not q:
            q = ["What exactly happened there?"]
        prefix = "I understand you want to continue. To identify your pattern, I need one specific moment. "
        return prefix + " ".join(q)


def _is_recall_request(user_message: Optional[str], language: str = "he") -> bool:
    """Detect requests to summarize/recall previous content without changing stage."""
    if not user_message:
        return False
    msg = user_message.lower().strip()
    if not msg:
        return False

    if language == "he":
        recall_keywords = [
            "תזכיר", "תזכירי", "תזכרי", "תזכור", "סכם", "סיכום", "תסכם",
            "מה היה", "מה היתה", "מה הייתה", "מה אמרתי", "מה כתבתי",
            "מה העמדה", "מה הדפוס", "מה בחרתי", "תחזור", "תחזרי", "נזכיר"
        ]
    else:
        recall_keywords = [
            "remind me", "summarize", "summary", "what did i say", "what was",
            "recap", "go over", "old stance", "previous stance", "pattern was"
        ]

    return any(k in msg for k in recall_keywords)


def _build_recall_response(state: Dict[str, Any], old_step: str, language: str = "he") -> str:
    """Build a concise recall/summary response from collected_data while keeping current step."""
    collected = _safe_collected_dict(state.get("collected_data"))

    topic = collected.get("topic")
    event_description = collected.get("event_description")
    emotions = collected.get("emotions") or []
    thought = collected.get("thought")
    pattern = collected.get("pattern")
    renewal = collected.get("renewal")
    commitment = collected.get("commitment")
    stance = collected.get("stance") or {}

    if language == "he":
        parts: List[str] = ["בטח. הנה תזכורת קצרה:"]
        if topic:
            parts.append(f"- נושא: {topic}")
        if event_description:
            parts.append(f"- האירוע: {event_description}")
        if emotions:
            parts.append(f"- רגשות: {', '.join(emotions[:5])}")
        if thought:
            parts.append(f"- מחשבה מרכזית: {thought}")
        if pattern:
            parts.append(f"- דפוס: {pattern}")
        if isinstance(stance, dict):
            gains = stance.get("gains") or []
            losses = stance.get("losses") or []
            if gains or losses:
                if gains:
                    parts.append(f"- רווחים בדפוס: {', '.join(gains[:3])}")
                if losses:
                    parts.append(f"- מחירים בדפוס: {', '.join(losses[:3])}")
        if renewal:
            parts.append(f"- בחירה חדשה: {renewal}")
        if commitment:
            parts.append(f"- מחויבות: {commitment}")

        parts.append(f"\nאנחנו כרגע בשלב {old_step}. רוצה שנמשיך מכאן?")
        return "\n".join(parts)

    parts_en: List[str] = ["Sure. Here is a short recap:"]
    if topic:
        parts_en.append(f"- Topic: {topic}")
    if event_description:
        parts_en.append(f"- Event: {event_description}")
    if emotions:
        parts_en.append(f"- Emotions: {', '.join(emotions[:5])}")
    if thought:
        parts_en.append(f"- Core thought: {thought}")
    if pattern:
        parts_en.append(f"- Pattern: {pattern}")
    if isinstance(stance, dict):
        gains = stance.get("gains") or []
        losses = stance.get("losses") or []
        if gains:
            parts_en.append(f"- Gains from pattern: {', '.join(gains[:3])}")
        if losses:
            parts_en.append(f"- Costs of pattern: {', '.join(losses[:3])}")
    if renewal:
        parts_en.append(f"- New choice: {renewal}")
    if commitment:
        parts_en.append(f"- Commitment: {commitment}")

    parts_en.append(f"\nWe are currently in {old_step}. Want to continue from here?")
    return "\n".join(parts_en)


_STAGE_ORDER = [f"S{i}" for i in range(16)]


def _safe_stage_index(step: Any, stage_order: List[str]) -> int:
    """Return stage index or -1 if invalid. Never raises."""
    if step is None or not isinstance(step, str):
        return -1
    s = step.strip()
    return stage_order.index(s) if s in stage_order else -1


def _nonempty_trait_list(val: Any) -> List[str]:
    if not isinstance(val, list):
        return []
    return [str(x).strip() for x in val if isinstance(x, str) and str(x).strip()]


def _merged_forces_after_turn(
    state: Dict[str, Any],
    proposed_collected_data: Optional[Dict[str, Any]],
) -> Tuple[List[str], List[str]]:
    """Simulate add_message merge for forces.source / forces.nature (union-merge, matching state_schema_v2)."""
    base_cd = state.get("collected_data") or {}
    existing = dict(base_cd.get("forces") or {})
    src = _nonempty_trait_list(existing.get("source"))
    nat = _nonempty_trait_list(existing.get("nature"))
    if not proposed_collected_data:
        return src, nat
    value = proposed_collected_data.get("forces")
    if not isinstance(value, dict):
        return src, nat
    for sub_k, sub_v in value.items():
        if sub_v is not None and sub_v != [] and isinstance(sub_v, list):
            new_items = _nonempty_trait_list(sub_v)
            if sub_k == "source":
                seen = set(src)
                for item in new_items:
                    if item not in seen:
                        src.append(item)
                        seen.add(item)
            elif sub_k == "nature":
                seen = set(nat)
                for item in new_items:
                    if item not in seen:
                        nat.append(item)
                        seen.add(item)
    return src, nat


def _kamaz_short_card_consent(
    user_message: Optional[str],
    coach_message: str,
    proposed_reflection: Optional[str],
    language: str,
) -> bool:
    """Explicit trainee consent to a shorter-than-6+6 KaMaZ card (Heuristic — reflection should document)."""
    blob = " ".join(
        [
            (user_message or "").lower(),
            (coach_message or "").lower(),
            (proposed_reflection or "").lower(),
        ]
    )
    if language == "he":
        keys = (
            "גרסה מקוצרת",
            "כרטיס מקוצר",
            "פחות משש",
            "פחות מ-6",
            "לא שש",
            "מסכימה לקצר",
            "מסכים לקצר",
            "הסכמה לקיצור",
            "קיצור הכמ",
            "כמ״ז_מקוצר",
            "kamaz_short",
            "shorter card",
        )
    else:
        keys = (
            "shorter card",
            "fewer than six",
            "fewer than 6",
            "agree to shorten",
            "short version",
            "kamaz_short",
        )
    return any(k in blob for k in keys)


def validate_stage_transition(
    old_step: str,
    new_step: str,
    state: Dict[str, Any],
    language: str,
    coach_message: str = "",
    user_message: Optional[str] = None,
    proposed_collected_data: Optional[Dict[str, Any]] = None,
    proposed_reflection: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Safety net: validate if stage transition is premature.
    
    Args:
        old_step: Current step before transition
        new_step: Proposed new step
        state: Current conversation state
        language: "he" or "en"
        coach_message: The LLM's proposed message (to check if already in new stage)
        proposed_collected_data: This turn's `collected_data` from the model (for S12→S13 forces gate).
        proposed_reflection: This turn's `reflection` string (shorter-card consent may appear here).
    
    Returns:
        (is_valid, correction_message)
        - If is_valid=True, allow the transition
        - If is_valid=False, return correction message to override LLM response
    """
    # Compute stage indexes once - ALWAYS set (guards against UnboundLocalError)
    stage_order = ["S0", "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10", "S11", "S12", "S13", "S14", "S15"]
    old_idx = _safe_stage_index(old_step, stage_order)
    new_idx = _safe_stage_index(new_step, stage_order)

    # KaMaZ / forces gate: do not enter stance redesign (S13) without a complete card or explicit consent
    if old_step == "S12" and new_step == "S13":
        src, nat = _merged_forces_after_turn(state, proposed_collected_data)
        if len(src) >= 6 and len(nat) >= 6:
            pass  # satisfied — fall through to other rules (e.g. move-on)
        elif _kamaz_short_card_consent(user_message, coach_message, proposed_reflection, language):
            logger.info(
                f"[Safety Net] S12→S13: allowing shorter KaMaZ (src={len(src)}, nat={len(nat)}) — consent heuristic"
            )
        else:
            logger.warning(
                f"[Safety Net] Blocked S12→S13: incomplete forces (src={len(src)}, nat={len(nat)})"
            )
            return False, coach_message

    # GENERIC SOLUTION: Check if user wants to move on
    recent_user_messages = [
        msg.get("content", "").lower() for msg in state.get("messages", [])[-3:]
        if msg.get("sender") == "user"
    ]
    
    if language == "he":
        # NOTE: "לא" removed - too generic, matched "לא לוותר" (I don't want to give up)
        move_on_keywords = [
            "מסכם", "זה הכל", "זהו", "נתקדם", "הלאה", "די", "די לי",
            "כל הרגשות", "כבר כתבתי", "בוא נתקדם", "מה הלאה",
            "אמרתי כבר", "כבר אמרתי", "עניתי", "זה מספיק"
        ]
    else:
        move_on_keywords = [
            "that's all", "let's move", "move on", "enough", "that's it",
            "i already said", "already told", "move forward", "what's next"
        ]
    
    user_wants_to_move_on = any(
        keyword in msg for msg in recent_user_messages
        for keyword in move_on_keywords
    )
    
    # If user explicitly wants to move on, ALWAYS allow transition
    if user_wants_to_move_on:
        logger.info(f"[Safety Net] User wants to move on - allowing {old_step}→{new_step}")
        return True, None
    
    # Otherwise, check minimum turns for critical transitions
    
    # 🚨 CRITICAL: S1→S2 - Must have clear topic!
    if old_step == "S1" and new_step == "S2":
        has_topic, reason = has_clear_topic_for_s2(state, user_message=user_message)
        
        if not has_topic:
            logger.warning(f"[Safety Net] Blocking S1→S2: topic not clear ({reason})")
            if language == "he":
                return False, "אני מבין שאתה רוצה להמשיך. אבל **לפני שניקח אירוע ספציפי, אני צריך להבין בדיוק על מה אתה רוצה להתאמן**. ספר לי - מה מעסיק אותך?"
            else:
                return False, "I understand you want to continue. But **before we take a specific event, I need to understand exactly what you want to work on**. Tell me - what's on your mind?"
    
    # 🚨 CRITICAL: Block S1→S3 (can't skip S2 event!)
    if old_step == "S1" and new_step == "S3":
        # ✅ EXCEPTION: If user already gave event details, allow S3 (state may be stale)
        has_event, _ = has_sufficient_event_details(state)
        # ✅ EXCEPTION: User gave event in CURRENT message (not in state yet) - e.g. "אתמול עם בעלי..."
        user_gave_event_in_msg = False
        if user_message and len(user_message.strip()) >= 30:
            um_lower = user_message.lower()
            event_indicators = ["אתמול", "לפני", "שבוע", "חודש", "בעלי", "אשתי", "בן ", "בת ", "חבר", "קרה", "אמר", "דיברנו", "שיחה", "yesterday", "husband", "wife", "said", "happened"]
            user_gave_event_in_msg = any(p in um_lower for p in event_indicators)
        if has_event or user_gave_event_in_msg:
            logger.info(f"[Safety Net] User already gave event (state or current msg) → allowing S1→S3")
            return True, None
        logger.error(f"[Safety Net] 🚫 BLOCKED S1→S3: Cannot skip S2 (event)!")
        topic = _safe_get_topic_from_collected(state.get("collected_data"))
        # Sanitize: LLM might copy placeholder "[נושא]" from prompt
        if topic and ("[" in topic or "]" in topic or topic.strip() in ("[נושא]", "[topic]")):
            topic = ""
        if not topic:
            # Fallback: use first substantial user message as topic hint (e.g. "לומר לא", "נאמנות לעצמי")
            # Skip greetings/meta: "מה שמך?", "שלום" - prefer topic messages (len >= 10)
            skip_for_topic = ("מה שמך", "שלום", "היי", "what's your name", "hello", "hi")
            for msg in (state.get("messages") or []):
                if msg.get("sender") == "user":
                    content = (msg.get("content") or "").strip()
                    if len(content) >= 10 and len(content) <= 80:
                        if not any(skip in content.lower() for skip in skip_for_topic):
                            topic = content
                            break
        if language == "he":
            if topic:
                msg = f"בוא ניקח **אירוע ספציפי אחד** שקרה לאחרונה. ספר לי על פעם אחת ש{topic} - מתי זה היה? עם מי?"
            else:
                msg = "בוא ניקח **אירוע ספציפי אחד** שקרה לאחרונה. ספר לי על פעם אחת - מתי זה היה? עם מי?"
            return False, msg
        else:
            if topic:
                msg = f"Let's take **one specific event** that happened recently. Tell me about one time when {topic} - when was it? Who was there?"
            else:
                msg = "Let's take **one specific event** that happened recently. Tell me about one time - when was it? Who was there?"
            return False, msg
    
    # 🚨 CRITICAL: Block S1→S4, S1→S5, etc. (can't skip multiple stages!)
    if old_step == "S1" and new_idx > 2:
        # ✅ EXCEPTION: If user already gave event details (e.g. re_ask_check moved us), allow
        has_event, _ = has_sufficient_event_details(state)
        if has_event:
            logger.info(f"[Safety Net] User already gave event → allowing S1→{new_step}")
            return True, None
        logger.error(f"[Safety Net] 🚫 BLOCKED S1→{new_step}: Cannot skip S2!")
        if language == "he":
            return False, "רגע, בוא קודם ניקח אירוע ספציפי אחד. ספר לי על פעם אחת לאחרונה - מתי זה היה?"
        else:
            return False, "Wait, let's first take one specific event. Tell me about one time recently - when was it?"
    
    # 🚨 CRITICAL: Block S2→S4 (can't skip S3 emotions!)
    if old_step == "S2" and new_step == "S4":
        logger.error(f"[Safety Net] 🚫 BLOCKED S2→S4: Cannot skip S3 (emotions)!")
        if language == "he":
            return False, "רגע, לפני שנדבר על מחשבות - ספר לי קודם **מה הרגשת** באותו רגע?"
        else:
            return False, "Wait, before we talk about thoughts - tell me first **what did you feel** in that moment?"
    
    # 🚨 CRITICAL: Block backwards transitions (can't go backwards!)
    # Don't allow going backwards (except to S0/S1 which are resets)
    if old_idx >= 2 and new_idx >= 2 and new_idx < old_idx:
        if _is_recall_request(user_message, language):
            logger.info(f"[Safety Net] Recall request detected during backward transition {old_step}→{new_step} - returning summary without stage change")
            return False, _build_recall_response(state, old_step, language)
        logger.error(f"[Safety Net] 🚫 BLOCKED backwards transition {old_step}→{new_step}")
        if language == "he":
            return False, "בוא נמשיך הלאה במקום לחזור אחורה."
        else:
            return False, "Let's move forward instead of going backwards."
    
    # S2→S3: Need detailed event (at least 3 turns in S2)
    if old_step == "S2" and new_step == "S3":
        s2_turns = count_turns_in_step(state, "S2")
        
        # 🚨 CRITICAL: Check if stuck in loop
        if detect_stuck_loop(state):
            logger.error(f"[Safety Net] 🔄 LOOP DETECTED! Forcing progression to S3")
            return True, None  # Force progression!
        
        # 🚨 CRITICAL: Check if user already gave emotions (wrong stage!)
        if user_already_gave_emotions(state):
            logger.info(f"[Safety Net] ✅ User already gave emotions, allowing S2→S3 transition")
            return True, None  # Allow transition
        
        # 🚨 NEW LOGIC: Check if user is frustrated
        user_msg = state.get("messages", [])[-1].get("content", "") if state.get("messages") else ""
        if user_wants_to_continue(user_msg):
            logger.warning(f"[Safety Net] 🤔 User frustrated - checking if we have sufficient info...")
            
            # Check if we actually have enough event details
            has_info, reason = has_sufficient_event_details(state)
            
            if has_info:
                # Good to go - user is frustrated but we have enough info
                logger.info(f"[Safety Net] ✅ User frustrated BUT has sufficient details → allowing S2→S3")
                return True, None
            else:
                # Need more info - EXPLAIN why instead of just asking again
                logger.warning(f"[Safety Net] ⚠️ User frustrated BUT missing details ({reason}) → explaining")
                explanation = get_explanatory_response_for_missing_details(reason, language)
                return False, explanation
        
        # 🎯 Check if LLM already asked an S3 question (emotions)
        # If yes, allow the transition even if s2_turns < 3
        # This prevents overriding good LLM responses
        if language == "he":
            s3_indicators = ["מה הרגשת", "איזה רגש", "מה עבר בך", "מה נגע בך", "התעמק ברגשות"]
        else:
            s3_indicators = ["what did you feel", "what emotion", "how did you feel", "feelings", "emotions"]
        
        llm_already_in_s3 = any(indicator in coach_message.lower() for indicator in s3_indicators)
        
        if llm_already_in_s3:
            logger.info(f"[Safety Net] LLM already asked S3 question, allowing transition despite {s2_turns} turns")
            return True, None  # Allow transition
        
        # If LLM hasn't moved to S3 yet: use BSD-aligned targeted questions (מתי, איפה, מי, מה)
        if s2_turns < 3:
            # Pass user_message so we check the CURRENT message even if not yet in state
            has_info, reason = has_sufficient_event_details(state, current_message=user_message)
            if has_info:
                return True, None  # We have enough per BSD criteria
            logger.warning(f"[Safety Net] Blocked S2→S3: missing ({reason})")
            question = get_explanatory_response_for_missing_details(reason, language)
            return False, question
    
    # S3→S4: Need emotions (at least 3 turns in S3)
    if old_step == "S3" and new_step == "S4":
        s3_turns = count_turns_in_step(state, "S3")
        
        # 🚨 CRITICAL: Check if stuck in loop
        if detect_stuck_loop(state):
            logger.error(f"[Safety Net] 🔄 LOOP DETECTED! Forcing progression to S4")
            return True, None  # Force progression!
        
        # 🚨 NEW LOGIC: Check if user is frustrated
        user_msg = state.get("messages", [])[-1].get("content", "") if state.get("messages") else ""
        if user_wants_to_continue(user_msg):
            logger.warning(f"[Safety Net] 🤔 User frustrated in S3 - checking if we have sufficient emotions...")
            
            # For S3, if user already gave emotions, that's usually enough
            # Check if we have at least some emotion words
            if user_already_gave_emotions(state):
                logger.info(f"[Safety Net] ✅ User frustrated BUT has emotions → allowing S3→S4")
                return True, None
            else:
                # Missing emotions - explain why we need them
                logger.warning(f"[Safety Net] ⚠️ User frustrated BUT no emotions yet → explaining")
                if language == "he":
                    explanation = (
                        "אני מבין שאתה רוצה להמשיך. "
                        "הסיבה שאני צריך לשמוע על הרגשות שלך היא שהן חלק מרכזי בדפוס - "
                        "הדפוס הוא השילוב של המצב, הרגש והמחשבה שחוזרים. "
                        "מה הרגשת באותו רגע?"
                    )
                else:
                    explanation = (
                        "I understand you want to continue. "
                        "The reason I need to hear about your emotions is that they're a central part of the pattern - "
                        "the pattern is the combination of situation, emotion, and thought that repeats. "
                        "What did you feel in that moment?"
                    )
                return False, explanation
        
        # 🎯 Check if LLM already asked an S4 question (thoughts)
        # If yes, allow the transition even if s3_turns < 3
        if language == "he":
            s4_indicators = ["מה עבר לך בראש", "מה חשבת", "מה אמרת לעצמך", "אמירה פנימית", "בפנים", "לא בקול", "איזה משפט", "מחשב"]
        else:
            s4_indicators = ["what went through your mind", "what did you think", "what did you tell yourself", "inner sentence", "in your mind", "not out loud", "thought"]
        
        llm_already_in_s4 = any(indicator in coach_message.lower() for indicator in s4_indicators)
        
        if llm_already_in_s4:
            logger.info(f"[Safety Net] LLM already asked S4 question, allowing transition despite {s3_turns} turns")
            return True, None  # Allow transition
        
        # If user already gave emotions (2+), allow S3→S4 - no need to drill each one
        if user_already_gave_emotions(state):
            logger.info(f"[Safety Net] User gave emotions → allowing S3→S4 (no per-emotion drilling)")
            return True, None
        
        # If LLM hasn't moved to S4 yet, check turns count
        # Keep the LLM's own phrasing — just block the stage advance.
        # Returning coach_message as-is preserves natural language while staying in S3.
        if s3_turns < 3:
            logger.warning(f"[Safety Net] Blocked S3→S4: only {s3_turns} turns in S3 — keeping LLM message, blocking advance")
            return False, coach_message
    
    # S8→S9: Need pattern confirmation
    if old_step == "S8" and new_step == "S9":
        # Hard floor: require at least one follow-up user response in S8
        # (don't allow immediate S8→S9 jump with no additional completion turn).
        s8_turns = count_turns_in_step(state, "S8")
        if s8_turns < 2:
            logger.warning(f"[Safety Net] Blocked S8→S9: no additional S8 completion turn yet (s8_turns={s8_turns})")
            return False, coach_message

        # Check if user explicitly said they don't understand the pattern
        if language == "he":
            confusion_keywords = ["לא יודע מה הדפוס", "לא מבין מה הדפוס", "מה הדפוס", "איזה דפוס"]
        else:
            confusion_keywords = ["don't know the pattern", "what pattern", "which pattern", "what is the pattern"]
        
        user_confused = any(
            keyword in msg for msg in recent_user_messages
            for keyword in confusion_keywords
        )
        
        if user_confused:
            logger.warning(f"[Safety Net] Blocked S8→S9: user doesn't understand the pattern yet")
            if language == "he":
                # Need to explicitly summarize the pattern
                return False, "אני מבין. בוא נסכם: הדפוס הוא שאתה מגיב בדרך מסוימת במצבים שונים. מה התגובה שלך שחוזרת? מה משותף בין המצבים שתיארת?"
            else:
                return False, "I understand. Let's summarize: the pattern is that you respond in a certain way in different situations. What's your response that repeats? What's common between the situations you described?"
        
        # 🚨 NEW: Check if user already gave examples and said so
        user_msg = state.get("messages", [])[-1].get("content", "") if state.get("messages") else ""
        example_count = count_pattern_examples_in_s7(state)
        
        if example_count >= 2 and user_said_already_gave_examples(user_msg):
            logger.info(f"[Safety Net] User gave {example_count} examples + said 'already told' → allowing S8→S9")
            return True, None
        
        # 🚨 NEW: Check if stuck in loop asking "where else?"
        if detect_stuck_loop(state) and example_count >= 2:
            logger.error(f"[Safety Net] LOOP in S8 with {example_count} examples → forcing S9")
            return True, None
        
        # Check if we have sufficient examples (content-based, not just turns)
        if example_count >= 2 and s8_turns >= 3:
            # Has enough examples and turns → allow transition
            logger.info(f"[Safety Net] S8 has {example_count} examples + {s8_turns} turns → allowing S8→S9")
            return True, None
        
        if s8_turns < 3:
            logger.warning(f"[Safety Net] Blocked S8→S9: only {s8_turns} turns and {example_count} examples — keeping LLM message, blocking advance")
            # Keep the LLM's own phrasing — just block the stage advance.
            return False, coach_message
    
    # All other transitions: trust the LLM
    return True, None


# ══════════════════════════════════════════════════════════════════════════════
# CONTEXT BUILDER
# ══════════════════════════════════════════════════════════════════════════════

def build_conversation_context(
    state: Dict[str, Any],
    user_message: str,
    language: str
) -> str:
    """
    Build rich context for LLM.
    
    Includes:
    - Current state (step, collected data)
    - Recent conversation history
    - User's new message
    
    Args:
        state: Current conversation state
        user_message: User's new message
        language: "he" or "en"
    
    Returns:
        Context string for LLM
    """
    # Context window tuning (preserve methodology, reduce repetitive token load)
    # Default keeps enough turns for BSD stage continuity while avoiding long-tail drift.
    history_last_n = int(os.getenv("BSD_V2_HISTORY_LAST_N", "8"))
    max_msg_chars = int(os.getenv("BSD_V2_HISTORY_MSG_MAX_CHARS", "420"))

    # Some stages benefit from slightly wider local context.
    if state.get("current_step") in {"S2", "S3", "S8"}:
        history_last_n = max(history_last_n, 10)

    # Later stages (S5+) need more memory to avoid repetition — the LLM must
    # see what was already collected across desired/gap/pattern exploration.
    if state.get("current_step") in {"S5", "S6", "S7", "S8", "S9", "S10", "S11", "S12", "S13"}:
        history_last_n = max(history_last_n, 14)
        max_msg_chars = max(max_msg_chars, 600)

    # Get recent history
    history = get_conversation_history(state, last_n=history_last_n)
    logger.info(
        f"[BSD V2 CONTEXT] History window={history_last_n}, max_msg_chars={max_msg_chars}, loaded={len(history)}"
    )
    
    # Build context
    context_parts = []
    
    # Stage lock — prominent so the model doesn't skip ahead
    step = state['current_step']
    if language == "he":
        context_parts.append(f"⚠️ שלב נעול: {step}. current_step חייב להיות {step} אלא אם ה-Gate מתקיים.")
    else:
        context_parts.append(f"⚠️ STAGE LOCK: {step}. current_step MUST be {step} unless Gate is met.")
    context_parts.append(f"Saturation Score: {state['saturation_score']:.1f}")

    ot = (state.get("coach_context_onboarding_topics") or "").strip()
    if ot and state.get("current_step") in ("S1", "S2"):
        context_parts.append(
            "\n# הקשר קליטה — תחומי עניין (שימוש מוגבל)\n" + ot
            if language == "he"
            else "\n# Intake context — focus areas (limited use)\n" + ot
        )

    # Couple process: each partner works alone on the same event; the partner's data never reaches this coach
    couple_title = ((state.get("couple") or {}).get("event_title") or "").strip()
    if couple_title:
        context_parts.append(
            "\n# תהליך זוגי\n"
            f"המתאמן ובן/בת הזוג עובדים כל אחד לבד, בשיחה נפרדת, על אותו אירוע: \"{couple_title}\". "
            "עבוד רק על מה שקרה בתוכו — הרגש, המחשבה, המעשה והעמדה שלו — כמו בכל תהליך. "
            "אל תנתח את בן/בת הזוג, אל תשער מה הוא/היא הרגיש/ה ואל תיקח צד. "
            "אם ישאל מה יראה בן/בת הזוג: רק את מה שיבחר לשתף בסוף שלב הגילוי, אחרי תצוגה מקדימה; השיחה עצמה לא מוצגת."
            # only before the event card: after it, this kept the coach asking about the event (Nov 1: 12 turns in S2)
            + (" בשלב הזה בקש לתאר את האירוע הזה עצמו — לא אירוע אחר."
               if step == "S2" and not (state.get("collected_data") or {}).get("event_description") else "")
            if language == "he" else
            "\n# Couple process\n"
            f"The client and their partner each work alone, in separate conversations, on the same event: \"{couple_title}\". "
            "Work only on what happened inside the client — emotion, thought, action, stance — as in any process. "
            "Don't analyze the partner, don't guess what they felt, don't take sides. "
            "If asked what the partner will see: only what the client chooses to share at the end of the discovery "
            "stage, after a preview; the conversation itself is never shown."
        )
    
    # Entities section — prominent placement so LLM uses real names/places throughout
    entities = (state.get("collected_data") or {}).get("entities") or {}
    has_entities = any(entities.get(k) for k in ("people", "places", "key_examples"))
    if has_entities:
        entity_header = "# 📌 פרטים אישיים — השתמש בהם בכל תגובה!" if language == "he" else "# 📌 Personal Context — Use in Every Response!"
        context_parts.append(entity_header)
        if entities.get("people"):
            label = "אנשים" if language == "he" else "People"
            context_parts.append(f"{label}: {', '.join(entities['people'])}")
        if entities.get("places"):
            label = "מקומות" if language == "he" else "Places"
            context_parts.append(f"{label}: {', '.join(entities['places'])}")
        if entities.get("key_examples"):
            label = "דוגמאות שנתן" if language == "he" else "Examples given"
            context_parts.append(f"{label}:")
            for ex in entities["key_examples"]:
                context_parts.append(f"  • {ex}")

    # S2 anchor — raw event messages preserved as long-term memory. Not in V3: the event card keeps the event in
    # collected_data, and the anchor's "last 3 user messages" included the intake line ("אני מרגיש: חולשה…") under
    # "תיאור האירוע המקורי — השתמש בפרטים אלה" — the intake feeling then showed up as the event's emotion
    s2_anchor = (state.get("s2_anchor") or []) if state.get("ux_version", 2) < 3 else []
    if s2_anchor:
        # Only inject if the anchor is not already fully covered by the recent history window
        recent_contents = {m.get("content", "") for m in get_conversation_history(state, last_n=history_last_n)}
        anchor_msgs_not_in_recent = [msg for msg in s2_anchor if msg not in recent_contents]
        if anchor_msgs_not_in_recent:
            anchor_header = "# 🔖 תיאור האירוע המקורי (S2 — עוגן)" if language == "he" else "# 🔖 Original Event Description (S2 Anchor)"
            context_parts.append(anchor_header)
            if language == "he":
                context_parts.append("(זכור: השתמש בשמות ובפרטים אלה לאורך כל השיחה)")
            else:
                context_parts.append("(Remember: use these names and details throughout the conversation)")
            for msg in anchor_msgs_not_in_recent:
                label = "משתמש" if language == "he" else "User"
                safe_msg = msg.replace('"', "'")
                context_parts.append(f"{label}: {safe_msg}")

    # Stage intro context (structured answers from macro-stage entry)
    stage_intro_ctx = state.get("stage_intro_context", {})
    current_macro = None
    from .stage_intro_schema import step_to_macro_stage
    current_macro = step_to_macro_stage(state.get("current_step", "S0"))
    intro_ctx_str = stage_intro_ctx.get(current_macro, "") if current_macro else ""
    if intro_ctx_str:
        context_parts.append(
            "\n# תשובות מובנות בכניסה לקומה" if language == "he"
            else "\n# Structured Entry Answers"
        )
        context_parts.append(intro_ctx_str)

    # Stage opening: "אני מוכן להתחיל" is sent by the stage-intro button, not typed — the coach was reflecting it
    # back ("אתה שוב אומר שאתה מוכן להתחיל")
    if state.get("_stage_opening"):
        context_parts.append(
            "\n# פתיחת שלב\nההודעה האחרונה (\"אני מוכן להתחיל\") נשלחה אוטומטית מכפתור המעבר — לא המתאמן כתב אותה. "
            "אל תשקף אותה ואל תתייחס אליה; פתח ישירות את השלב החדש."
            if language == "he" else
            "\n# Stage opening\nThe last message (\"I'm ready to start\") was sent automatically by the stage button — "
            "the client did not type it. Do not reflect or mention it; open the new stage directly."
        )

    # S7 (gap, chat after the card): the booklet's belief → opportunity questions, one per turn. The model asked
    # "מה הטוב שאתה רואה בו?" even after a detailed answer — say what comes next.
    if state.get("current_step") == "S7" and state.get("ux_version", 2) >= 3:
        msgs7 = state.get("messages") or []
        coach_s7 = [m.get("content") or "" for m in msgs7
                    if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S7"]
        asked_belief = any("משהו טוב" in c for c in coach_s7)
        asked_good = any("מה הטוב" in c for c in coach_s7)
        asked_opp = any("הזדמנות" in c and "?" in c for c in coach_s7)
        last_answer = next((m.get("content") or "" for m in reversed(msgs7) if m.get("sender") == "user"), "")
        nxt7 = None
        if asked_belief and not asked_opp:
            if len(last_answer.split()) <= 3 and not asked_good:
                nxt7 = "הוא ענה בקצרה — שאל שאלת העמקה אחת: \"מה הטוב שאתה רואה בו?\""
            else:
                nxt7 = ("הוא כבר ענה על שאלת האמונה" + (" ופירט" if len(last_answer.split()) > 3 else "") +
                        " — **אל תשאל 'מה הטוב'**. שקף בקצרה את הטוב שתיאר, במילים שלו — **בלי המילה 'הזדמנות'** (היא שמורה "
                        "לשאלה) — ושאל עכשיו את **שאלת ההזדמנות**: \"האם יש בפער הזדמנות בשבילך? אם כן — מהי?\"")
        elif asked_opp:
            reaction7 = _event_reaction_text(state.get("collected_data") or {})
            nxt7 = ("שאלת ההזדמנות נענתה — שקף אותה (אם ענה 'לא' — אל תגיב לשלילה), עדכן `current_step` ל-\"S8\" ושאל את שאלת "
                    "הדפוס: **קודם אמור במילים שלו מה הייתה התגובה שלו באירוע**, ואז: \"האם אתה מכיר אצלך את התגובה הזו גם במקומות "
                    "אחרים בחיים?\" — לא \"ככה\" ולא \"אותו רגש, אותה מחשבה\" בלי לומר מה הם."
                    + (f"\nהתגובה מהאירוע — {reaction7}" if reaction7 else ""))
        if nxt7:
            context_parts.append("\n# שלב 7 — השאלה הבאה\n" + nxt7)

    # Terse clients ("לא יודע, פשוט כעסתי"): the coach asked the same question 7 times (S4) or reflected the
    # non-answer as content ("העמדה שלך היא סתם", S10). One different, concrete question; then accept and move on.
    step_now = state.get("current_step")
    if step_now in _THIN_STAGES and state.get("ux_version", 2) >= 3 and not state.get("_tool_just_submitted"):
        streak = _thin_streak(state.get("messages") or [], step_now, user_message or "")
        if streak == 1:
            context_parts.append(
                "\n# תשובה קצרה מאוד\n"
                "התשובה האחרונה כמעט ריקה. **אל תחזור על אותה שאלה במילים אחרות.** שאל **פעם אחת, בדרך אחרת** — קונקרטית, "
                "מעוגנת ברגע מהאירוע שסיפר, קצרה, ואפשר להזמין מילה אחת או שתיים. **אל תשקף את התשובה הריקה כאילו היא תוכן.**")
        elif streak >= 2:
            move_on = {
                "S4": ("ושקף בחום שלא עלה משפט ברור — וזה בסדר. סיים בהצהרה בלבד: \"עכשיו נראה מה עשית בפועל באותו רגע.\" "
                       f"**בלי שאלה.** שמור `thought`: \"{_S4_NO_THOUGHT}\"."),
                "S10": ("ועבור לשאלה הבאה בשלב (מקור → ניסוח העמדה → טריגר → שליטה). **אל תשמור את התשובה הריקה כעמדה** "
                        "ואל תשקף אותה כאילו היא תוכן ('העמדה שלך היא סתם' — אסור). אם העמדה לא נוסחה — המשך עם מה שאמר קודם."),
            }.get(step_now, "ועבור לשאלה הבאה בשלב (או למעבר הרגיל לשלב הבא), עם מה שיש.")
            context_parts.append(
                "\n# שתי תשובות ריקות ברצף\n"
                "**אל תשאל שוב.** קבל בחום (\"זה בסדר — לא תמיד יש לזה מילים\"), בלי ללחוץ ובלי לנתח, " + move_on)

    # S14 (vision): one widening question for a one-domain or empty vision, then close to the request card
    if state.get("current_step") == "S14" and state.get("ux_version", 2) >= 3 and user_message:
        coach_s14 = [m.get("content") or "" for m in (state.get("messages") or [])
                     if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S14"]
        widened = any(_S14_WIDEN in c or "תמונה" in c and "?" in c and "לבית" in c for c in coach_s14)
        # only once the vision question itself was asked and answered — not on the stage-opening turn
        asked_vision = bool(coach_s14) and "?" in coach_s14[-1]
        if asked_vision and not widened and (_thin_answer(user_message) or _is_empty_answer(user_message)):
            context_parts.append(
                "\n# שלב 14 — תמונת העתיד עוד לא נוצרה\n"
                "התשובה כמעט ריקה — זה בסדר. שאלה **אחת**, עם רשות לחלום: \"כאן מותר לחלום. תדמיין שנה מהיום, כשאתה חי מתוך "
                "הבחירה הזו — מה רואים בחיים שלך?\" **אל תציע תוכן.**")
        elif asked_vision and not widened and _vision_domains(user_message) < 3:
            context_parts.append(
                "\n# שלב 14 — הרחבת תמונת העתיד\n"
                "תמונת העתיד שתיאר נוגעת בתחום אחד או שניים. **לפני המעבר לבקשה** — שקף בקצרה במילים שלו, ושאל **שאלת הרחבה אחת** "
                f"(בלי להציע תוכן): \"זו תמונה חשובה. {_S14_WIDEN} — לבית, לקשרים, לעבודה ולמי שאתה — איך נראים החיים שאתה רוצה?\" "
                "**אל תעדכן `current_step` ל-S15 בתור הזה.**")

    # S12/S13: the leading traits are the first of each כמ"ז list (booklet p.28) — the coach once named another one
    # ("זהירות" for "רגישות לאחרים"), and the request card must carry the same ones
    cd12 = state.get("collected_data") or {}
    forces12 = cd12.get("forces") or {}
    sel_src = [t for t in (cd12.get("selected_makor") or []) if t]
    sel_nat = [t for t in (cd12.get("selected_teva") or []) if t]
    lead_src = (forces12.get("source") or [None])[0] if isinstance(forces12, dict) else None
    lead_nat = (forces12.get("nature") or [None])[0] if isinstance(forces12, dict) else None
    if state.get("current_step") in ("S12", "S13") and state.get("ux_version", 2) >= 3 and (sel_src or sel_nat):
        # the forces he chose for this event (spec, S12 step 4) — they go into the request too
        context_parts.append(
            "\n# הכוחות שבחר לאירוע הזה\n"
            + (f"מקור: {', '.join(repr(t) for t in sel_src)}. " if sel_src else "")
            + (f"טבע: {', '.join(repr(t) for t in sel_nat)}. " if sel_nat else "")
            + "כשאתה מזכיר כוח מוביל — **רק את אלה, בשמם**; אל תחליף בתכונה אחרת מהרשימה.")
    elif state.get("current_step") in ("S12", "S13") and state.get("ux_version", 2) >= 3 and (lead_src or lead_nat):
        context_parts.append(
            "\n# התכונות המובילות (הראשונות שבחר בכל צד)\n"
            + (f"מקור: '{lead_src}'. " if lead_src else "") + (f"טבע: '{lead_nat}'. " if lead_nat else "")
            + "כשאתה מזכיר כוח מוביל — **רק את אלה, בשמם**; אל תחליף בתכונה אחרת מהרשימה.")
    # S12 (3+3 flow): which card appears under this turn, or the closing reflection
    if state.get("current_step") == "S12" and state.get("ux_version", 2) >= 3:
        phase12 = _s12_phase(state)
        perm12 = state.get("kamaz_permission")
        nxt12 = ""
        if phase12 == "permission" and perm12 == "question":
            nxt12 = ("הוא שאל במקום לענות. ענה במשפט אחד פשוט — למה זה חשוב לבחירה שלו — ושאל שוב את שאלת הרשות "
                     "(\"יש לי רשות…?\").")
        elif phase12 == "to_card" and cd12.get("kamaz_answers"):
            nxt12 = ("הוא השלים את הבזקי המקור והטבע. **אל תסכם את התשובות** ואל תזכיר תכונות או פחדים — הכרטיס מציג "
                     "אותם. כתוב רק: \"מתוך מה שכתבת עלו כמה כוחות — בכרטיס שמתחת תבחר 6 מכל צד.\" **בלי שאלה.**")
        elif phase12 == "to_card" and perm12 == "yes":
            nxt12 = ("הוא הסכים. **בלי הגדרות ובלי הסבר** — ההסבר כבר ניתן. כתוב רק: \"תודה. בכרטיס שמתחת — השלם כל "
                     "משפט במילים שלך, מה שעולה ראשון.\" **בלי שאלה.**")
        elif phase12 == "to_card" and perm12 == "no":
            nxt12 = ("הוא העדיף לא להיכנס לשאלות — זה בסדר, בלי לשכנע. כתוב רק: \"בסדר גמור. בכרטיס שמתחת תבחר 6 כוחות "
                     "מקור ו-6 כוחות טבע.\" **בלי שאלה.**")
        elif phase12 == "post_card" and (sel_src or sel_nat):
            from .coaching_request import he_list
            chosen12 = "בחרת לגייס היום " + ("מהמקור: " + he_list(sel_src) if sel_src else "") \
                + (", ומהטבע: " + sel_nat[0] if sel_src and sel_nat else ("מהטבע: " + sel_nat[0] if sel_nat else "")) + "."
            nxt12 = ("הוא אישר את הכרטיס ובחר את הכוחות לאירוע הזה. כתוב **בדיוק** את שני המשפטים האלה (בגוף ובמין שלו), "
                     f"בלי להוסיף: \"{chosen12} השכל שלך — 'ראש העיר' — הוא שיכוון את הטבע הזה לשירות המקור, בבחירת "
                     "העמדה החדשה.\" **בלי שאלה**, וסמן `stage_ready_to_complete: true`.")
        if nxt12:
            context_parts.append("\n# שלב 12 — התור הזה\n" + nxt12)

    # S13: a choice that is only an action gets the "from which new place" question (the model celebrated it)
    last_coach13 = next((m.get("content") or "" for m in reversed(state.get("messages") or [])
                         if m.get("sender") == "coach"), "")
    if (state.get("current_step") == "S13" and state.get("ux_version", 2) >= 3
            and not _s13_stance_question_pending(state) and _s13_asked_deepening(last_coach13)):
        old13 = ((state.get("collected_data") or {}).get("stance") or {})
        old_pos = (old13.get("short") or old13.get("reality_belief")) if isinstance(old13, dict) else ""
        context_parts.append(
            "\n# שלב 13 — סיום הבחירה\n"
            "הוא ענה על שאלת ההעמקה — **זו העמדה החדשה שלו** (עדכן `renewal` למילים שלו). **אל תשאל עוד שאלה.** "
            "תור אחד: צטט את העמדה החדשה שלו **פעם אחת**"
            + (f", העמד אותה במשפט אחד מול העמדה הישנה ('{str(old_pos)[:100]}')" if old_pos else "")
            + ", וחבר במשפט אחד לכוח המקור שבחר לאירוע (או המוביל שלו מכרטיס הכוחות) — **בלי להוסיף תוכן משלך**. "
            "סמן `stage_ready_to_complete: true`.")
    if state.get("current_step") == "S13" and state.get("ux_version", 2) >= 3 and (
            _s13_stance_question_pending(state)
            or (state.get("_tool_just_submitted") == "declaration_card"
                and _is_unknown(str((state.get("collected_data") or {}).get("renewal_belief") or "")))):
        cd13 = state.get("collected_data") or {}
        renewal = str(cd13.get("renewal_belief") or "")
        feels_no = "מרגיש לי נכון: עדיין לא" in (user_message or "")
        fem = state.get("_user_gender") == "female"
        g = (lambda m, f: f if fem else m)
        old13 = str(((cd13.get("stance") or {}).get("short") or (cd13.get("stance") or {}).get("reality_belief")
                     or cd13.get("paradigm") or "")).strip()
        if _is_unknown(renewal):
            # Nov 16 (a client's conversation): "אני לא יודעת מה זה יכול להיות" + "עדיין לא" got "מה צריך להשתנות
            # בניסוח כדי שזה ירגיש שלך?" — her "I don't know" quoted as her new stance. Not knowing yet is an answer.
            q = (f"\"זה בסדר שעוד לא ברור. העמדה הישנה {g('שלך', 'שלך')} הייתה '{old13[:120]}'. אם {g('היית יכול', 'היית יכולה')} "
                 f"לבחור להאמין במשהו אחר במקום — מה {g('היית רוצה', 'היית רוצה')} להאמין?\"")
            context_parts.append(
                "\n# שלב 13 — עוד אין בחירה\n"
                f"מה שכתב{g('', 'ה')} ('{renewal[:120]}') **אינו עמדה חדשה** — {g('הוא', 'היא')} עוד לא {g('יודע', 'יודעת')}. "
                "**אל תצטט את זה כבחירה, אל תקרא לזה 'העמדה החדשה' ואל תשאל על הניסוח.** אל תציע לו מה לבחור. "
                f"**התור הזה חייב להסתיים בשאלה הזו:** {q} ואל תסמן `stage_ready_to_complete`.")
        else:
            if feels_no:
                q = "\"מה צריך להשתנות בניסוח כדי שזה ירגיש שלך?\""
            elif _choice_needs_other(renewal):
                # Nov 16 probe: "שאשתי תשתנה ותפסיק להעיר לי" got "זה מה שתעשה" — a wish for someone else is no choice
                q = (f"\"זה מה שהיית רוצה שיקרה אצל [האדם, במילים {g('שלו', 'שלה')}]. הבחירה כאן היא שלך — מה "
                     f"{g('אתה בוחר', 'את בוחרת')} מעכשיו: איך {g('היית מנסח', 'היית מנסחת')} את העמדה החדשה שלך: "
                     f"'{g('אני מאמין', 'אני מאמינה')} ש…'?\"")
            else:
                q = (f"\"זה מה {g('שתעשה', 'שתעשי')}. {g(_S13_BELIEF_Q, 'ומה את מאמינה מעכשיו')} — איך "
                     f"{g('היית מנסח', 'היית מנסחת')} את העמדה החדשה: '{g('אני מאמין', 'אני מאמינה')} ש…'?\"")
            context_parts.append(
                "\n# שלב 13 — שאלת העמקה אחת לפני הסיום\n"
                f"**התור הזה חייב להסתיים בשאלה הזו:** {q} לפניה — משפט אחד שמצטט את מה שבחר ('{renewal[:120]}')"
                + (" — וזו פעולה, כלומר מה שיעשה; עוד לא העמדה" if _choice_is_only_action(renewal) else "")
                + ". **אל תחגוג, אל תוסיף תוכן**, ואל תסמן `stage_ready_to_complete`.")

    # S8 (pattern, chat): one move per turn, the client formulates, then close (the model asserted the reaction for
    # him and kept asking "מה עוד נשאר דומה" after he had formulated)
    if state.get("current_step") == "S8" and state.get("ux_version", 2) >= 3:
        coach_s8 = [m.get("content") or "" for m in (state.get("messages") or [])
                    if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S8"]
        last8 = coach_s8[-1] if coach_s8 else ""
        reply8 = (user_message or "").strip()
        asked_describe = any(_S8_DESCRIBE in c for c in coach_s8)
        retried = any(_S8_RETRY in c for c in coach_s8)
        close = ("**זה הדפוס.** אשר אותו **פעם אחת** במבנה הקבוע: \"הדפוס שלך הוא ל…\" — הפעולה החוזרת **בשם הפועל** (נמנעת → להימנע, "
                 "מתכווץ → להתכווץ, שותקת → לשתוק), מתוך המילים שלו, **רק הפעולה**: בלי הסיבה ('כדי', 'מתוך פחד') ובלי התוצאה הרגשית (מה זה גורם לו להרגיש). שמור "
                 "ב-`pattern` את אותה פעולה, וסיים בהצהרה בלבד: \"עכשיו נגלה מה מפעיל את הדפוס מבפנים.\" **בלי שאלה**, וסמן "
                 "`stage_ready_to_complete: true`.")
        formulate = ("שקף בקצרה במילים שלו את מה שתיאר, ושאל את **שאלת הזיהוי והניסוח** (חוברת) — **אל תנסח בשבילו** ואל תכריז "
                     "'הדפוס שלך —': \"כשאתה מסתכל על שני הרגעים — האם אתה מזהה כאן משהו שחוזר על עצמו? אם כן — איך היית "
                     "מנסח אותו במשפט אחד?\"")
        nxt8 = ""
        asked_same = any(_S8_SAME_PERSON_Q in c for c in coach_s8)
        asked_what_do = any(_S8_WHAT_DO in c for c in coach_s8)
        what_do = ("" if asked_what_do else
                   " **אם הניסוח הוא רק רגש או תחושה על עצמו** (למשל 'כעס ועלבון', 'הרגשה לא נעימה', 'שאני לא שווה') — זה עוד לא "
                   "הדפוס: הדפוס הוא מה שהוא **עושה**. שקף בחום במשפט קצר ושאל שאלה **אחת**: \"וכשזה קורה — מה אתה עושה?\" "
                   "ואל תסמן `stage_ready_to_complete`.")
        if _s8_asks_formulation(last8):
            if not _is_empty_answer(reply8):
                # not asserted any more (Nov 15: "אבל לא אמרתי עדיין מה עשיתי בעבודה" was announced as "the pattern"):
                # the model judges whether the reply formulates his reaction or objects / asks / adds
                nxt8 = (f"תשובתו: \"{reply8[:200]}\". **אם היא מנסחת את התגובה החוזרת שלו** (מה הוא מרגיש / חושב / עושה) — "
                        "זה הדפוס שלו. " + close + " **אם היא שאלה, התנגדות או השלמה** (למשל 'עוד לא סיפרתי מה עשיתי', "
                        "'מה הכוונה?') — **זה לא ניסוח**: היענה לה בפשטות, בקש את מה שחסר בשאלה **אחת**, ואל תסמן "
                        "`stage_ready_to_complete`." + what_do
                        + " **אם הוא אומר שאינו רואה חזרה** — אל תחזור ל'איפה עוד': קח את המילים שלו על מה שעשה ו" + close)
            elif not retried:
                nxt8 = (f"התשובה לא נתנה עוד ניסוח — זה בסדר. שאלה **אחת**, פשוטה: \"{_S8_RETRY} שלך — מה אתה עושה בדרך כלל "
                        "כשזה קורה?\"")
            else:
                nxt8 = "גם עכשיו אין ניסוח — אל תלחץ. קח את **המילים שהוא עצמו אמר** בשיחה על התגובה שלו (לא מילים שלך). " + close
        elif len(coach_s8) >= _S8_MAX_TURNS:
            nxt8 = "השלב ארוך מדי — אל תשאל עוד. קח את **המילים שהוא עצמו אמר** על התגובה שלו. " + close
        elif any(_s8_asks_formulation(c) for c in coach_s8):
            # Dec 2026 (conv 97): after the formulation question the coach went back to "איפה עוד?" and the client left
            nxt8 = ("שאלת הזיהוי והניסוח **כבר נשאלה** — **אל תחזור ל'איפה עוד' ואל תבקש דוגמה נוספת.** אם עכשיו ניסח את התגובה "
                    "שלו — זה הדפוס. אם הוא לא רואה חזרה או מסביר את האחר — אל תלחץ: קח את **המילים שהוא עצמו אמר** על מה "
                    "שעשה. " + close)
        elif (asked_describe and not any(_S8_OTHER_TIME in c for c in coach_s8)
              and _same_as_event(reply8, (state.get("collected_data") or {}).get("event_description") or "")):
            arena8 = _other_arena(" ".join(m.get("content") or "" for m in (state.get("messages") or [])[-6:]
                                           if m.get("sender") == "user"), (state.get("collected_data") or {}).get("event_description") or "")
            nxt8 = ("מה שתיאר הוא **האירוע שכבר סיפר** — לא פעם נוספת (חוברת עמ' 14: לצאת מהסיטואציה המסוימת). שאלה אחת, "
                    "בעדינות: \"את הרגע הזה כבר הכרנו לעומק. ספר לי על רגע ספציפי בזירה אחרת"
                    + (f" — למשל {arena8}" if arena8 else "") + " — מה קרה שם, ומה עשית?\"")
        elif (not asked_same and _S8_ONLY_SAME.search(reply8) and not _describes_occurrence(reply8)
              and len(reply8.split()) < 12):
            nxt8 = ("הוא אומר שזה קורה **רק** מול האדם הזה / רק שם — **כבד את זה ואל תחפש זירה אחרת.** גם מצב אחר מול אותו "
                    "אדם הוא מציאות משתנה. שאלה **אחת**: \"ספר לי על " + _S8_SAME_PERSON_Q + "ו / מולה — ביום אחר, במצב אחר — "
                    "מה קרה, ומה עשית?\" (בחר מולו / מולה לפי האדם)")
        elif asked_describe or asked_same or _describes_occurrence(reply8) or len(reply8.split()) >= 12:
            # Dec 2026 (conv 139): a detailed general answer ("כשחבר צוות לא עומד בזמנים אני מתרגז… לוקח את המשימה")
            # got "ספר לי על פעם אחת כזו" again — a described reaction in another arena is enough
            # the example is his reaction there, not only what happened to him (booklet p.14: "לזהות את אותה התנהלות").
            # Nov 15: "אמרו עלי שאני לא מצליח…" got "don't ask again" and the formulation question; the client
            # protested "but I haven't said what I did". One short question for the missing reaction, once.
            asked_reaction = any(_S8_ASK_REACTION in c for c in coach_s8)
            nxt8 = ("יש פעם נוספת שתוארה" + (" (גם אם בקצרה)" if asked_describe else "") + ". "
                    + ("" if asked_reaction else
                       "**אם תיאר רק מה קרה לו** (מה אמרו לו, מה עשו לו) **ולא את התגובה שלו** — שאלה אחת קצרה בלבד: "
                       f"\"{_S8_ASK_REACTION}?\" (ואל תשאל עדיין את שאלת הניסוח). **אם תיאר גם מה הוא הרגיש, חשב או עשה** — ")
                    + formulate)
        elif coach_s8:
            if not any(w in reply8 for w in _S8_PLACES):
                nxt8 = "הוא לא אמר איפה. שאלה אחת: \"איפה למשל? מול מי?\""
            else:
                arena8 = _other_arena(reply8, (state.get("collected_data") or {}).get("event_description") or "")
                nxt8 = (f"הוא ציין מקום (\"{reply8[:120]}\") — עוד לא **פעם אחת שתוארה**. **אל תקבע בשבילו שזו 'אותה תגובה'** "
                        "ואל תמנה רגש / מחשבה / פעולה במקומו. הדוגמה צריכה להיות **מזירה אחרת מהאירוע שכבר סיפר** "
                        f"(חוברת עמ' 14). שאל (חוברת: 'לתאר'): \"ספר לי על {_S8_DESCRIBE}"
                        + (f" {arena8}" if arena8 else " — במקום אחר מהרגע שכבר סיפרת") + " — מה קרה, ומה עשית?\"")
        if nxt8:
            context_parts.append("\n# שלב 8 — השאלה הבאה\n" + nxt8)
        reaction8 = _event_reaction_text(state.get("collected_data") or {})
        if reaction8 and not any(_s8_asks_formulation(c) for c in coach_s8):
            # Dec 2026 (conv 142): "התגובה הזו מופיעה גם במקומות אחרים?" → "איזו תגובה?"
            context_parts.append("\n# התגובה מהאירוע (כשאתה שואל אם היא חוזרת — אמור אותה במילים שלו, לא 'ככה' או "
                                 "'התגובה הזו' לבד)\n" + reaction8)

    # S9 (paradigm): accept a valid rule (no fishing for a "deeper" one or for the literal 'ככה זה אצלי'); after one
    # deepening answer, accept and ask the root question
    if state.get("current_step") == "S9" and state.get("ux_version", 2) >= 3:
        par = str((state.get("collected_data") or {}).get("paradigm") or "")
        body9 = par.split("—", 1)[-1] if "—" in par else par.replace("ככה זה אצלי", "")
        coach_s9 = [m.get("content") or "" for m in (state.get("messages") or [])
                    if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S9"]
        deepened = any("?" in c and any(mk in c for mk in _S9_DEEPEN_MARKERS) for c in coach_s9)
        root = ("\"המשפט הזה — מאיזו תפיסה על החיים, על אנשים או על עצמך הוא נולד? מה אתה יודע על העולם שגורם לו "
                "להרגיש נכון?\" ועדכן `current_step` ל-\"S10\".")
        nxt9 = ""
        if par and _s9_fear_only(state):
            nxt9 = (f"מה שכתב ('{body9.strip()[:140]}') הוא **החשש** מהתוצאה — עוד לא **חוק הפעולה**: איך נכון להגיב. "
                    "**אל תאשר אותו כפרדיגמה** ואל תשאל עדיין על השורש. שאלה **אחת**, בלי להציע תשובה: \"[החשש, במשפט קצר "
                    "במילים שלו] — זה החשש. ומה זה אומר לך — מה נכון לעשות במצב כזה?\"")
        elif state.get("_tool_just_submitted") == "sentence_builder" and par and _has_action_rule(body9):
            nxt9 = ("הפרדיגמה שכתב **מנסחת חוק — היא תקינה.** אל תחפש ניסוח 'עמוק יותר', אל תבקש את המילים 'ככה זה אצלי' "
                    "ואל תסביר תיאוריה. שקף אותה פעם אחת, מילה במילה, ושאל **שאלה אחת** — את שאלת השורש: " + root)
        elif deepened and not state.get("_tool_just_submitted"):
            nxt9 = ("שאלת ההעמקה על החוק **כבר נשאלה ונענתה** — אל תשאל אותה שוב. קבל את הניסוח הכי קרוב שלו (גם אם לא מושלם), "
                    "שקף אותו פעם אחת, ושאל את שאלת השורש: " + root)
        if nxt9:
            context_parts.append("\n# שלב 9 — השאלה הבאה\n" + nxt9)

    # S10 (stance, chat): the model loses track of which question it already asked (it asked "מאיפה" three times
    # and never the trigger) — tell it, each turn, what was asked and what comes next.
    if state.get("current_step") == "S10" and state.get("ux_version", 2) >= 3:
        coach_s10 = [m.get("content") or "" for m in (state.get("messages") or [])
                     if m.get("sender") == "coach" and (m.get("internal_state") or {}).get("current_step") == "S10"]
        asked_origin = any(("מאיפה" in c or "למדת" in c) and "?" in c for c in coach_s10)
        asked_formulation = any(_asks_stance_formulation(c) and "?" in c for c in coach_s10)
        def _asks_trigger(c: str) -> bool:
            return not _is_s10_control_q(c) and any(w in c for w in ("כפתור", "טריגר", "מדליק"))
        # answered, not asked: the trigger asked out of order and met with "בוא נמשיך" sent the model on to the
        # control question with "the last answer is the trigger" after the client had just formulated the stance
        trigger_q_last = bool(coach_s10) and _asks_trigger(coach_s10[-1])
        stored_trigger = (((state.get("collected_data") or {}).get("stance") or {}).get("activation_trigger") or "")
        trigger_answered = bool(stored_trigger) or (trigger_q_last and bool(user_message)
                                                    and not _is_empty_answer(user_message))
        msgs10 = state.get("messages") or []
        first10 = next((i for i, m in enumerate(msgs10) if m.get("sender") == "coach"
                        and (m.get("internal_state") or {}).get("current_step") == "S10"), None)
        s10_user = [m.get("content") or "" for m in msgs10[first10 + 1:] if m.get("sender") == "user"] if first10 is not None else []
        # the reply being answered now is not in the history yet
        if user_message and first10 is not None and (not s10_user or s10_user[-1] != user_message):
            s10_user.append(user_message)
        told_origin = any(w in u for u in s10_user for w in _ORIGIN_MARKERS)
        formulated = any(m in u for u in s10_user for m in ("אני מאמין ש", "אני מאמינה ש", "העמדה שלי"))
        belief_followup_asked = any(m in c for c in coach_s10[1:]  # [0] is the root question
                                    for m in (_S10_BELIEF_FOLLOWUP, "מה אתה יודע על", "מה את יודעת על"))
        rule_word = re.sub(r"^\s*ככה זה אצלי\s*[—–-]?\s*", "", (state.get("collected_data") or {}).get("paradigm") or "")[:60]
        formulate_q = "\"ואם תנסח את העמדה שלך במשפט אחד — 'אני מאמין ש…' — מה המשפט?\""
        # one level (booklet p.18-19; expert ruling): stance = belief → origin → his "אני מאמין ש…" → trigger → control
        formulated_first = bool(s10_user) and bool(re.search(r"אני מאמינה? ש|העמדה שלי", s10_user[0])) \
            and not _stance_is_a_rule(s10_user[0])
        if (not asked_origin and not asked_formulation and s10_user and not belief_followup_asked and not formulated_first
                and _restates_rule(s10_user[0], (state.get("collected_data") or {}).get("paradigm") or "")):
            nxt = (f"מה שענה חוזר על **החוק** ('{rule_word}') — זו עוד לא **העמדה** (תפיסת המציאות). "
                   + ("שקף בקצרה רק את מה שסיפר על המקור (הוא כבר סיפר — **אל תשאל 'מאיפה'**), " if told_origin else "שקף בקצרה, ")
                   + "ושאל **שאלה אחת** שמעמיקה מתחת לחוק, בלי להציע תשובה: "
                   f"\"ומה אתה יודע על החיים או על אנשים שגורם {_S10_BELIEF_FOLLOWUP}?\"")
        elif not asked_origin and not told_origin:
            nxt = ("שקף בקצרה, במילים שלו, את מה שתיאר (העמדה — תפיסת המציאות שלו) — **בלי לתייג** ('העמדה / הפרדיגמה / החוק שלך'); "
                   "אם לא תיאר כלום, החזר אליו את השאלה בעדינות, בלי לענות בשבילו. ושאל את **שאלת המקור — פעם אחת**: "
                   "\"מאיפה זה מגיע אצלך? יש מקום, תקופה או אדם שממנו למדת שככה זה?\"")
        elif not asked_formulation and not formulated:
            nxt = (("הוא **כבר סיפר מאיפה זה מגיע** — **אל תשאל 'מאיפה'**. " if told_origin and not asked_origin else
                    "שאלת המקור **כבר נשאלה ונענתה** — אל תשאל שוב. ")
                   + "שקף את לב המקור במשפט קצר, ובקש ממנו **לנסח את העמדה בעצמו** (חוברת עמ' 19), בלי להציע משפט: " + formulate_q)
        elif (not trigger_answered and not belief_followup_asked and s10_user
              and any(m in s10_user[-1] for m in ("אני מאמין", "העמדה שלי")) and _stance_is_a_rule(s10_user[-1])):
            nxt = (f"המשפט שניסח ('{s10_user[-1][:120]}') הוא עדיין **חוק** — מה עדיף / צריך לעשות — ולא **תפיסה של "
                   "המציאות** שממנה החוק נולד. אל תקבל אותו כעמדה ואל תסביר תיאוריה. שאלה **אחת**, בלי להציע תשובה: "
                   f"\"ומה אתה יודע על החיים או על אנשים שגורם {_S10_BELIEF_FOLLOWUP}?\"")
        elif (not trigger_answered and s10_user and formulated and _sounds_desired(s10_user[-1])
              and not any(_S10_DESIRED_ASKED in c for c in coach_s10)):
            nxt = (f"המשפט שניסח ('{s10_user[-1][:120]}') נשמע כמו מה שהוא **רוצה** להאמין — העמדה החדשה — ולא מה שהוא מאמין "
                   f"**היום**, שבגללו החוק ('{rule_word}') מרגיש נכון. אל תקבל אותו כעמדה. שקף אותו בעדינות כרצון, ושאל **שאלה אחת**, "
                   "בלי להציע תשובה: \"זה נשמע כמו מה שהיית רוצה להאמין. ומה אתה מאמין **היום** — מה שבגללו [החוק, במילים "
                   "שלו] — מה המשפט?\"")
        elif not trigger_answered:
            nxt = ("העמדה **כבר נוסחה** ('אני מאמין ש…') — **אל תבקש לנסח אותה שוב.** "
                   + ("שקף בקצרה את המקור שסיפר, ואז " if told_origin and not asked_formulation else "")
                   + "שמור ב-`stance.reality_belief` את המשפט שלו, וב-`stance.short` אותו משפט **מקוצר בהשמטה בלבד** — עד 12 "
                   "מילים, אותן מילים שלו באותו סדר, **ומשפט שלם** (אם יש 'אם…' — גם מה יקרה; אם אי אפשר לקצר בלי לקטוע — השאר שלם); **אל תהפוך שלילה לחיוב** ואל תחליף מילים (מותר רק לתקן שגיאת הקלדה בולטת). "
                   "צטט פעם אחת את הניסוח המקוצר — ומכאן והלאה, כשאתה מזכיר את העמדה, רק אותו. שאל **שאלת טריגר אחת**: "
                   "\"ומה בדרך כלל קורה — מה מישהו אומר או עושה, או מה קורה סביבך — שמדליק אצלך את זה?\" **אל תחזיר אותו לאירוע.**")
        elif not any(_is_s10_control_q(c) for c in coach_s10):
            nxt = (("שאלת הטריגר נשאלה — התשובה האחרונה היא **הטריגר** (שמור ב-`stance.activation_trigger`). שקף אותו **במשפט קצר אחד** "
                    "במילים שלו, ושאל **שאלה אחת**: " if trigger_q_last else
                    f"הטריגר **כבר נענה** ('{stored_trigger[:100]}') — אל תשאל עליו שוב. שקף **במשפט קצר אחד** את מה שענה עכשיו, "
                    "ושאל **שאלה אחת** על הטריגר הזה: ")
                   + "\"ויש לך שליטה על זה — אתה יכול להימנע מזה, או שזה קורה מעצמו?\" "
                   "**בלי שרשרת** ובלי לחזור על העמדה, החוק או הדפוס.")
        else:
            nxt = ("שאלת השליטה נענתה. שקף **במשפט קצר אחד** את מה שענה (גם 'לא' או 'לא יודע' הם תשובה — בלי לשכנע), "
                   "ואז הצהרה חמה למאזן: \"עכשיו נבדוק מה העמדה הזו נותנת לך, ומה היא לוקחת ממך.\" **בלי שאלה**, "
                   "ועדכן `current_step` ל-\"S11\".")
        if len(coach_s10) >= 6 and "S11" not in nxt:
            # this turn is the 7th — the gate's anti-loop moves to the balance card; a question here is never answered
            nxt = ("זה התור האחרון בעמדה. שקף **במשפט קצר אחד** את מה שענה עכשיו, ואז הצהרה חמה למאזן: "
                   "\"עכשיו נבדוק מה העמדה הזו נותנת לך, ומה היא לוקחת ממך.\" **בלי שאלה**, ועדכן `current_step` ל-\"S11\".")
        context_parts.append("\n# שלב 10 — השאלה הבאה\n" + nxt)

    # S15: right after the coaching-request card, a result that depends on others gets the booklet question
    # (the overlay rule alone was ignored: "פחות ריבים, יותר שקט בבית" was accepted and the process closed)
    if state.get("_tool_just_submitted") == "commitment_card":
        result = ((state.get("collected_data") or {}).get("coaching_request") or {}).get("result") or ""
        issue = _result_issue(result, _people_names(state.get("collected_data") or {}))
        ask = {
            "empty": ("**אין כאן תוצאה**", "מה התוצאה שתרצה להשיג — איך תדע שהשגת אותה? מה תראה שקרה?"),
            "vague": ("התוצאה עמומה — רגש או שיפור כללי, שאי אפשר לראות. בקשה לאימון מסתיימת בתוצאה **מדידה** (חוברת עמ' 37)",
                      "איך תדע שהשגת את זה? מה תראה שקרה?"),
            "others": ("התוצאה תלויה גם בתגובה של אחרים. באימון התוצאה היא **מה שבידיו**",
                       "מה מתוך זה תלוי בך — מה אתה תעשה, או איך תהיה, שאפשר יהיה לראות?"),
            "hedge": ("התוצאה כתובה בלשון היסוס ('אנסה' / 'אשתדל'). בקשה לאימון היא **בחירה ומחויבות** (חוברת עמ' 36)",
                      "במקום 'אנסה' — מה אתה מתחייב לעשות, שאפשר יהיה לראות?"),
            "two_arenas": ("התוצאה מחברת שתי זירות שונות למדד אחד, וזה לא מציאותי. התוצאה צריכה להיות ממוקדת בזירה אחת",
                           "באיזו זירה הכי חשוב לך להתחיל — ומה תעשה שם, שאפשר יהיה לראות?"),
        }.get(issue)
        if ask:
            context_parts.append(
                "\n# שלב 15 — התוצאה\n"
                f"התוצאה שכתב (\"{result[:200]}\"): {ask[0]}. אל תסכם ואל תסמן `stage_ready_to_complete` בתור הזה. "
                f"שקף בקצרה את הבקשה, ושאל **שאלה אחת**: \"{ask[1]}\"")

    # S15: the client answered "מה מתוך זה תלוי בך" — now the full closing turn (it closed with one sentence)
    if state.get("current_step") == "S15" and state.get("ux_version", 2) >= 3:
        prev_coach = next((m.get("content") or "" for m in reversed(state.get("messages") or [])
                           if m.get("sender") == "coach"), "")
        if state.get("_s15_closing_given"):
            context_parts.append(
                "\n# שלב 15 — התהליך הסתיים\n"
                "סיפור המסע כבר נאמר והבקשה לאימון סגורה. ענה בחום, **במשפט או שניים**, למה שכתב עכשיו. "
                "**בלי שאלה**, בלי סיכום חוזר, בלי לפתוח נושא חדש. אם ירצה להמשיך — אפשר לפתוח תהליך חדש על אירוע אחר. "
                "סמן `stage_ready_to_complete: true`.")
        elif any(m in prev_coach for m in _S15_RESULT_QUESTIONS) and "?" in prev_coach:
            context_parts.append(
                "\n# שלב 15 — סגירה\n"
                "הוא ענה על שאלת התוצאה — זו התוצאה המעודכנת (עדכן אותה בבקשה). עכשיו **התור המלא** מההוראות: "
                "(1) שקף את הבקשה במשפט טבעי עם התוצאה החדשה; (2) משפט חירות ואחריות בגוף שני — ברוח \"הבקשה שלך, הכוחות כבר "
                "אצלך, ואתה מוביל מכאן\"; (3) סיפור מסע קצר, 3–5 משפטים חמים — מאיזה רגע יצאנו, מה גילה (הדפוס והאמונה, במילים שלו), "
                "ומה בחר. סמן `stage_ready_to_complete: true`. בלי שאלה.")

    # Right after the client answered a safety check-in that they're OK: one-turn note (not in the static
    # prompt — a permanent rule there shifted the coach's attention on every turn)
    from .safety_check import is_safety_message
    from .partner_safety import is_partner_safety_message
    last_coach = next((m for m in reversed(state.get("messages") or []) if m.get("sender") == "coach"), None)
    last_coach_text = (last_coach or {}).get("content")
    if last_coach and (
        (is_safety_message(last_coach_text) and (state.get("safety") or {}).get("status") == "cleared")
        or (is_partner_safety_message(last_coach_text) and (state.get("partner_safety") or {}).get("status") == "cleared")
    ):
        context_parts.append(
            "\n# הערת בטיחות\nהמתאמן ענה הרגע לבדיקת הבטיחות שהוא בסדר. אל תשאל שוב על בטיחות ואל תחזור על קווי העזרה — "
            "הכר בתשובה במשפט חם אחד (\"תודה שענית לי\"), והמשך בעדינות מאיפה שעצרתם."
            if language == "he" else
            "\n# Safety note\nThe client just answered the safety check-in that they are okay. Do not ask about safety "
            "again or repeat the help lines — acknowledge in one warm sentence and gently continue where you left off."
        )

    # Collected data (non-null only, excluding entities which are shown above)
    # In early stages, hide future-stage fields to prevent the LLM from "jumping ahead"
    _future_fields_by_stage = {
        "S0": {"action_desired", "emotion_desired", "thought_desired", "gap_name", "gap_score", "gap_booklet_moves", "pattern", "paradigm", "stance", "forces", "renewal", "vision", "commitment"},
        "S1": {"action_desired", "emotion_desired", "thought_desired", "gap_name", "gap_score", "gap_booklet_moves", "pattern", "paradigm", "stance", "forces", "renewal", "vision", "commitment"},
        "S2": {"action_desired", "emotion_desired", "thought_desired", "gap_name", "gap_score", "gap_booklet_moves", "pattern", "paradigm", "stance", "forces", "renewal", "vision", "commitment"},
        "S3": {"action_desired", "emotion_desired", "thought_desired", "gap_name", "gap_score", "gap_booklet_moves", "pattern", "paradigm", "stance", "forces", "renewal", "vision", "commitment"},
    }
    hide_fields = _future_fields_by_stage.get(state.get("current_step"), set())
    collected = {
        k: v for k, v in state['collected_data'].items()
        if v is not None and v != [] and v != {} and k != "entities" and k not in hide_fields
    }
    # S7: always show gap_booklet_moves (even []) so the model never re-asks the same gap-work question type
    if state.get("current_step") == "S7":
        moves = (state.get("collected_data") or {}).get("gap_booklet_moves")
        if moves is not None:
            collected["gap_booklet_moves"] = moves
        else:
            collected["gap_booklet_moves"] = []
    if collected:
        context_parts.append("\nנתונים שנאספו:" if language == "he" else "\nCollected Data:")
        context_parts.append(json.dumps(collected, ensure_ascii=False, indent=2))
        if state.get("current_step") in ("S5", "S6", "S7"):
            context_parts.append("\n🚨 השתמש בנתונים האלה לבניית הסיכום! אל תסכם בלי לדעת מה נאסף." if language == "he" else "\n🚨 Use this data to build the summary! Don't summarize without knowing what was collected.")
    
    # S6/S7: inject what has already been collected to prevent repetition
    if state['current_step'] in ('S6', 'S7') and history:
        already_done = []
        cd = state.get('collected_data') or {}
        if state['current_step'] == 'S6':
            if cd.get('action_desired'):
                already_done.append(f"✓ פעולה רצויה: {cd['action_desired']}")
            if cd.get('emotion_desired'):
                already_done.append(f"✓ רגש רצוי: {cd['emotion_desired']}")
            if cd.get('thought_desired'):
                already_done.append(f"✓ מחשבה רצויה: {cd['thought_desired']}")
            missing = []
            if not cd.get('action_desired'):
                missing.append("פעולה רצויה")
            if not cd.get('emotion_desired'):
                missing.append("רגש רצוי")
            if not cd.get('thought_desired'):
                missing.append("מחשבה רצויה")
            if already_done:
                if language == "he":
                    context_parts.append("\n🚨 ממדי הרצוי שכבר נאספו — אל תשאל עליהם שוב!")
                else:
                    context_parts.append("\n🚨 Desired dimensions already collected — do NOT ask again!")
                context_parts.extend(already_done)
            if missing:
                if language == "he":
                    context_parts.append(f"⏳ עדיין חסר: {', '.join(missing)}")
                else:
                    context_parts.append(f"⏳ Still missing: {', '.join(missing)}")
        elif state['current_step'] == 'S7':
            moves = cd.get('gap_booklet_moves') or []
            if cd.get('gap_name'):
                already_done.append(f"✓ שם הפער: {cd['gap_name']}")
            if cd.get('gap_score'):
                already_done.append(f"✓ ציון הפער: {cd['gap_score']}")
            if cd.get('gap_belief'):
                already_done.append(f"✓ תשובת אמונה מהכרטיס: {cd['gap_belief']}")
            if cd.get('gap_opportunity'):
                already_done.append(f"✓ תשובת הזדמנות מהכרטיס: {cd['gap_opportunity']}")
            if moves:
                move_labels = {"belief": "אמונה", "opportunity": "הזדמנות", "dwelling": "שהייה", "authenticity": "אותנטיות/3 מסכים"}
                done_labels = [move_labels.get(m, m) for m in moves]
                already_done.append(f"✓ שאלות שכבר נשאלו ונענו: {', '.join(done_labels)}")
                remaining = [v for k, v in move_labels.items() if k not in moves]
                if remaining:
                    already_done.append(f"⏳ שאלות שעדיין לא נשאלו: {', '.join(remaining)}")
            if already_done:
                if language == "he":
                    context_parts.append("\n🚨 מה כבר נעשה בשלב הפער — אל תחזור על שאלות שכבר נענו!")
                else:
                    context_parts.append("\n🚨 Gap work already done — do NOT repeat answered questions!")
                context_parts.extend(already_done)

    # Extract event details from history for S2 (to prevent repeated questions)
    if state['current_step'] == 'S2' and history:
        event_summary = []
        for msg in history:
            if msg['sender'] == 'user':
                content = msg['content'].lower()
                # Check for location mentions
                if 'בחדר' in content or 'בבית' in content or 'במקום' in content:
                    event_summary.append(f"✓ מקום כבר נאמר: {msg['content'][:80]}...")
                # Check for time mentions
                if 'אתמול' in content or 'שישי' in content or 'שבוע' in content or 'חודש' in content:
                    event_summary.append(f"✓ זמן כבר נאמר: {msg['content'][:80]}...")
                # Check for people mentions
                if 'אשתי' in content or 'בת זוג' in content or 'ילדים' in content:
                    event_summary.append(f"✓ מי כבר נאמר: {msg['content'][:80]}...")
        
        if event_summary:
            context_parts.append("\n🚨 חשוב - פרטים שכבר נאמרו על האירוע:" if language == "he" else "\n🚨 Important - Event details already mentioned:")
            context_parts.extend(event_summary)
            if language == "he":
                context_parts.append("⚠️ אל תשאל שוב על פרטים שכבר נאמרו!")
            else:
                context_parts.append("⚠️ Don't ask again about details already mentioned!")
    
    # Conversation history with EMPHASIS
    if history:
        context_parts.append("\n# היסטוריה אחרונה - קרא בעיון!" if language == "he" else "\n# Recent History - Read Carefully!")
        if language == "he":
            context_parts.append("🚨 חשוב: אל תשאל שאלות שהמשתמש כבר ענה עליהן בהיסטוריה!")
        else:
            context_parts.append("🚨 Important: Don't ask questions the user already answered in the history!")
        
        for msg in history:
            sender_value = msg.get("sender", "unknown")
            content_value = msg.get("content", "")
            if not content_value:  # Skip empty messages
                continue
            # Sanitize: replace double quotes with single to avoid breaking JSON when model echoes
            content_value = content_value.replace('"', "'")
            # Keep only the informative head of long turns to reduce repeated token cost.
            if len(content_value) > max_msg_chars:
                content_value = content_value[:max_msg_chars] + " ...[truncated]"
            sender = "משתמש" if sender_value == "user" else "מאמן"
            if language == "en":
                sender = "User" if sender_value == "user" else "Coach"
            context_parts.append(f"{sender}: {content_value}")
    
    # New message (sanitize quotes to avoid JSON breakage when model echoes)
    user_msg_safe = (user_message or "").replace('"', "'")
    context_parts.append("\n# הודעה חדשה" if language == "he" else "\n# New Message")
    context_parts.append(f"משתמש: {user_msg_safe}" if language == "he" else f"User: {user_msg_safe}")
    # No JSON instruction here - Structured Outputs / JSON Mode enforce format

    context = "\n".join(context_parts)
    logger.info(
        f"[PERF] Context size chars={len(context)}, history_msgs={len(history)}, step={state.get('current_step')}"
    )
    return context


# ══════════════════════════════════════════════════════════════════════════════
# MAIN HANDLER
# ══════════════════════════════════════════════════════════════════════════════

_CONVO_HEADERS = ("\n# היסטוריה אחרונה", "\n# Recent History", "\n# הודעה חדשה", "\n# New Message")


def _coach_messages(system_prompt: str, context: str, extra_notes: str = "") -> list:
    """System prompt, then this turn's notes (stage lock, next question, collected data) as their own system message,
    then the conversation as the user message. In the user message, Azure Prompt Shields scored the notes as a
    jailbreak; the retry with the trimmed context then dropped them and the model answered without its note."""
    cut = min((i for i in (context.find(h) for h in _CONVO_HEADERS) if i >= 0), default=-1)
    notes, convo = (context[:cut].strip(), context[cut:].strip()) if cut > 0 else ("", context)
    notes = (notes + ("\n" + extra_notes.strip() if extra_notes.strip() else "")).strip()
    msgs = [SystemMessage(content=system_prompt)]
    if notes:
        msgs.append(SystemMessage(content=notes))
    return msgs + [HumanMessage(content=convo)]


def _handle_early_returns(
    user_message: str, state: Dict[str, Any], language: str
) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Handle clarification requests and frustrated users before the LLM call.
    Returns (coach_message, updated_state) if handled, None to continue to LLM."""
    clarification_only_phrases_he = ["מה כוונה", "מה הכוונה", "לא הבנתי", "מה כוונתך", "אתה יכול להסביר", "מה חסר", "למה אתה חוקר"]
    clarification_only_phrases_en = ["what do you mean", "i don't understand", "can you explain", "what's missing", "why are you asking"]
    user_msg_lower = (user_message or "").lower()
    is_clarification_only = (
        (language == "he" and any(p in user_msg_lower for p in clarification_only_phrases_he))
        or (language == "en" and any(p in user_msg_lower for p in clarification_only_phrases_en))
    )
    real_frustration_phrases_he = [
        "אמרתי כבר", "אמרתי לך", "כבר אמרתי", "כבר סיפרתי",
        "ספרתי לך", "ספרתי לך על", "עשינו זאת כבר", "בוא נתקדם",
        "זה חוזר שוב", "זה חוזר", "כבר ספרתי על",
        "חזרת על עצמך", "אתה חוזר", "עניתי כבר", "עניתי לך",
        "עניתי הכי טוב", "עניתי הכי טוב שהצלחתי", "זה הכי טוב שיכולתי",
        "די כבר", "די די", "מספיק כבר", "די לי כבר",
    ]
    real_frustration_phrases_en = [
        "i already said", "i told you", "already told you", "i told you about",
        "you're repeating", "i already answered", "stop repeating",
        "this is repeating", "it keeps repeating",
        "i answered the best i could", "that's the best i could do",
    ]
    has_real_frustration = (
        (language == "he" and any(p in user_msg_lower for p in real_frustration_phrases_he))
        or (language == "en" and any(p in user_msg_lower for p in real_frustration_phrases_en))
    )

    # S1 clarification request — explain, stay in S1
    if not SAFETY_NET_DISABLED and is_clarification_only and not has_real_frustration and state.get("current_step") == "S1":
        logger.info(f"[Safety Net] User asked for clarification ('{user_message[:40]}...') - explaining, staying in S1")
        if language == "he":
            explanation = "אני שואל עוד כי הנושא צריך להיות מוגדר היטב לפני שנמשיך. כדי לאמן אותך, אני צריך להבין במדויק על מה אתה רוצה להתאמן."
            has_topic, _ = has_clear_topic_for_s2(state)
            if has_topic:
                topic_hint = _safe_get_topic_from_collected(state.get("collected_data"))
                for msg in reversed(state.get("messages", [])):
                    if msg.get("sender") == "user":
                        c = (msg.get("content") or "").strip()
                        if c and len(c) > 3 and not any(p in c.lower() for p in clarification_only_phrases_he):
                            topic_hint = topic_hint or (c[:40] + "..." if len(c) > 40 else c)
                            break
                if topic_hint:
                    explanation += f" מה בדיוק ב\"{topic_hint}\" מעסיק אותך?"
        else:
            explanation = "I'm asking more because the topic needs to be well defined before we continue. To coach you, I need to understand exactly what you want to work on."
        state = add_message(state, "user", user_message)
        state = add_message(state, "coach", explanation, {"current_step": "S1", "saturation_score": state.get("saturation_score", 0.3), "reflection": "Explained why we need more clarity"})
        return explanation, state

    # Frustrated user — progress to next step
    user_frustrated = has_real_frustration and not SAFETY_NET_DISABLED
    if user_frustrated:
        _bsd_log("USER_FRUSTRATED", step=state['current_step'], user_msg=user_message[:60])
        logger.warning(f"[Safety Net] User is frustrated ('{user_message}') - checking if can progress")
        current_step = state['current_step']
        state = add_message(state, "user", user_message)

        if current_step == "S1":
            has_event, _ = has_sufficient_event_details(state)
            has_topic, reason = has_clear_topic_for_s2(state)
            if has_event:
                logger.info(f"[Safety Net] User frustrated in S1, but already gave event → moving to S3")
                apology_message = "מצטער על החזרה! שמעתי על האירוע. עכשיו – מה הרגשת באותו רגע?" if language == "he" else "Sorry for repeating! I heard about the event. Now – what did you feel in that moment?"
                next_step = "S3"
            elif has_topic:
                logger.info(f"[Safety Net] User frustrated/confused in S1, but topic is clear → moving to S2")
                confusion_phrases = ["מה הכונה", "מה הכוונה", "לא הבנתי", "מה כוונתך", "what do you mean", "i don't understand"]
                is_confusion = any(p in user_message.lower() for p in confusion_phrases)
                prefix = ("סליחה על השאלה המסובכת. " if is_confusion else "אני מבין. ") if language == "he" else ("Sorry for the confusing question. " if is_confusion else "I understand. ")
                apology_message = f"{prefix}{get_next_step_question(current_step, language, state=state)}"
                next_step = "S2"
            else:
                logger.warning(f"[Safety Net] User frustrated in S1, but topic not clear ({reason}) → explaining")
                apology_message = get_s1_explanation_for_missing_info(reason, language)
                next_step = "S1"
        else:
            apology_message = f"מצטער על החזרה! {get_next_step_question(current_step, language, state=state)}" if language == "he" else f"Sorry for repeating! {get_next_step_question(current_step, language, state=state)}"
            step_progression = {
                "S0": "S1", "S1": "S2", "S2": "S3", "S3": "S4",
                "S4": "S5", "S5": "S6", "S6": "S7", "S7": "S8",
                "S8": "S9", "S9": "S10", "S10": "S11", "S11": "S12", "S12": "S13", "S13": "S14", "S14": "S15"
            }
            next_step = step_progression.get(current_step, current_step)

        internal_state = {
            "current_step": next_step,
            "saturation_score": 0.3,
            "reflection": f"User frustrated - moving from {current_step} to {next_step}"
        }
        state = add_message(state, "coach", apology_message, internal_state)
        return apology_message, state

    return None


async def _call_llm_and_parse(
    state: Dict[str, Any], user_message: str, language: str, user_gender: Optional[str]
) -> Tuple[str, List[str], Dict[str, Any]]:
    """Build context, call LLM, parse response. Returns (coach_message, suggestions, internal_state)."""
    t1 = time.time()
    context = build_conversation_context(state, user_message, language)
    turn_hint = _build_v3_paradigm_hint(state, language) if state.get("ux_version", 2) >= 3 else ""
    t2 = time.time()
    logger.info(f"[PERF] Build context: {(t2-t1)*1000:.0f}ms ({len(context)} chars)")

    system_prompt = _get_system_prompt(state=state, user_message=user_message, language=language, user_gender=user_gender)
    logger.info("[PERF] System prompt chars from prompt_manager: %s", len(system_prompt))

    messages = _coach_messages(system_prompt, context, turn_hint)

    t3 = time.time()
    coach_message = ""
    suggestions: List[str] = []
    internal_state: Dict[str, Any] = {}

    llm = get_azure_chat_llm_4o_mini()
    # Route same-stage requests to the same Azure prompt cache (the prompt prefix is stage-specific; gender is last)
    cache_key = (f"{os.getenv('AZURE_OPENAI_PROMPT_CACHE_KEY_PREFIX', 'bsd_v2')}:coach:{language}:"
                 f"v{state.get('ux_version', 2)}:{state.get('current_step', 'S0')}")
    if hasattr(llm, "model_copy"):  # test doubles aren't pydantic models
        llm = llm.model_copy(update={"model_kwargs": {**(getattr(llm, "model_kwargs", None) or {}), "prompt_cache_key": cache_key}})
    structured_llm = llm.with_structured_output(
        CoachResponseSchema,
        method="function_calling",
        include_raw=True,
    )
    response_dict = await invoke_structured_coach_llm(
        structured_llm,
        messages,
        context=context,
        system_prompt=system_prompt,
        language=language,
    )
    raw_message = response_dict.get("raw")
    finish_reason = ((getattr(raw_message, "response_metadata", None) or {}).get("finish_reason")) if raw_message else None
    if not response_dict.get("parsed") and finish_reason == "length":
        # Output cap hit — usually the model echoed all collected_data from earlier stages.
        # Retry once with an explicit instruction to return only this turn's fields.
        logger.warning("[BSD V2] Structured output truncated (finish_reason=length) — retrying with minimal collected_data")
        minimal_note = (
            "\n\n**חשוב:** ב-`collected_data` החזר רק שדות שהשתנו בתור הזה — כל השאר null. "
            "`coach_message` קצר. השאר `shehiya_mission_*` null אם לא התבקשה תחנה."
            if language == "he" else
            "\n\n**Important:** in `collected_data` return only fields that changed this turn — everything else null. "
            "Keep `coach_message` short. Leave `shehiya_mission_*` null unless a station was requested."
        )
        response_dict = await invoke_structured_coach_llm(
            structured_llm,
            _coach_messages(system_prompt + minimal_note, context, turn_hint),
            context=context,
            system_prompt=system_prompt + minimal_note,
            language=language,
        )
        raw_message = response_dict.get("raw")
    raw_text = (raw_message.content if raw_message else "") or ""
    parsed_obj = response_dict.get("parsed")
    parsing_error = response_dict.get("parsing_error")

    tool_call_args: dict | None = None
    if raw_message and hasattr(raw_message, "tool_calls") and raw_message.tool_calls:
        tool_call_args = raw_message.tool_calls[0].get("args") if isinstance(raw_message.tool_calls[0], dict) else getattr(raw_message.tool_calls[0], "args", None)

    effective_raw = raw_text or (json.dumps(tool_call_args, ensure_ascii=False) if tool_call_args else "")
    logger.info(f"[BSD V2] Raw LLM response length: {len(effective_raw)} chars (content={len(raw_text)}, tool_call={'yes' if tool_call_args else 'no'})")
    if parsing_error:
        logger.warning(f"[BSD V2] Parsing error from structured output: {parsing_error}")

    if parsed_obj:
        coach_message = (parsed_obj.coach_message or "").strip()
        suggestions = parsed_obj.suggestions or []
        internal_state = parsed_obj.internal_state.model_dump()
        user_msg_count = sum(1 for m in state.get("messages", []) if m.get("sender") == "user")
        if user_msg_count >= 2 and len(suggestions) > 2:
            suggestions = []
    else:
        logger.error("[BSD V2] Model failed to return matching JSON Schema.")
        logger.error(f"[BSD V2] RAW OUTPUT PREVIEW: {effective_raw[:500]}...")

        fallback_resolved = False
        if tool_call_args and isinstance(tool_call_args, dict):
            logger.info("[BSD V2] Attempting recovery from tool_call args...")
            tc_msg = (tool_call_args.get("coach_message") or "").strip()
            tc_state = tool_call_args.get("internal_state")
            if tc_msg and isinstance(tc_state, dict):
                coach_message = tc_msg
                suggestions = tool_call_args.get("suggestions") or []
                internal_state = tc_state
                if "collected_data" in internal_state and hasattr(internal_state["collected_data"], "model_dump"):
                    internal_state["collected_data"] = internal_state["collected_data"].model_dump()
                fallback_resolved = True
                logger.info("[BSD V2] Recovered coach_message + internal_state from tool_call args.")

        if not fallback_resolved:
            logger.info("[BSD V2] Initiating manual fallback parsing (_parse_json_response)...")
            try:
                coach_message, internal_state = _parse_json_response(effective_raw, state, user_message, language)
                logger.info("[BSD V2] Manual fallback parsing succeeded.")
            except (json.JSONDecodeError, Exception) as parse_err:
                logger.error(f"[BSD V2] Manual fallback parsing also failed: {parse_err}")
                coach_message = get_next_step_question(state.get("current_step", "S1"), language, state=state)
                internal_state = {
                    "current_step": state.get("current_step", "S1"),
                    "saturation_score": state.get("saturation_score", 0.3),
                    "reflection": "Fallback after both structured and manual parse failed",
                }

    # Fallback: ensure collected_data has topic when LLM omits it (S1)
    cd = internal_state.get("collected_data") or {}
    if not cd.get("topic") and state.get("current_step") in ("S0", "S1") and user_message.strip():
        inferred = _extract_topic_from_conversation(state, user_message, language)
        if not inferred and 3 <= len(user_message.strip()) <= 80:
            skip = ("מה שמך", "שלום", "היי", "what's your name", "hello", "hi")
            if not any(s in user_message.lower() for s in skip):
                inferred = user_message.strip()[:80]
        if inferred:
            cd = {**cd, "topic": inferred}
            internal_state["collected_data"] = cd
    _bsd_log("LLM_DECISION", step=internal_state.get("current_step"),
             saturation=internal_state.get("saturation_score"),
             collected_data_keys=list(_safe_collected_dict(internal_state.get("collected_data")).keys()),
             coach_preview=(coach_message or "")[:60])

    t4 = time.time()
    logger.info(f"[PERF] LLM call: {(t4-t3)*1000:.0f}ms")

    coach_message = _fix_addressee(_sanitize_coach_message(coach_message), user_gender, language)
    return coach_message, suggestions, internal_state


async def _apply_safety_nets(
    coach_message: str,
    internal_state: Dict[str, Any],
    state: Dict[str, Any],
    user_message: str,
    language: str,
    llm: Any,
    old_step: str,
) -> Tuple[str, Dict[str, Any], List[str]]:
    """Run all safety nets on the LLM output. Returns (coach_message, internal_state, overrides_applied)."""
    overrides_applied: List[str] = []

    _tool_just_submitted = state.pop("_tool_just_submitted", None)
    state["_turn_from_card"] = bool(_tool_just_submitted)  # read by the V3 gate, cleared after it
    if _tool_just_submitted:
        logger.info(f"[Safety Net] Skipping repetition/re-ask/mismatch checks (tool_just_submitted={_tool_just_submitted})")

    # Repetition check
    t7 = time.time()
    if not _tool_just_submitted:
        history_for_check = get_conversation_history(state, last_n=10)
        repeated_check = check_repeated_question(coach_message, history_for_check, state['current_step'], language, user_message=user_message)
    else:
        repeated_check = None
    t8 = time.time()
    logger.info(f"[PERF] Repeated check: {(t8-t7)*1000:.0f}ms")

    if repeated_check:
        overrides_applied.append("repetition")
        repl_msg = repeated_check[0] if isinstance(repeated_check, tuple) else repeated_check
        step_override = repeated_check[1] if isinstance(repeated_check, tuple) and len(repeated_check) > 1 else None
        _bsd_log("REPETITION_OVERRIDE", original=coach_message[:80], replacement=repl_msg[:80],
                 step=state['current_step'])
        logger.warning(f"[Safety Net] Overriding repeated question")
        coach_message = repl_msg
        internal_state["current_step"] = step_override if step_override else state["current_step"]
        internal_state["saturation_score"] = state.get("saturation_score", 0.3)

    # Re-ask event check
    if not _tool_just_submitted:
        re_ask_check = detect_re_asking_for_event(coach_message, state, language, user_message=user_message)
    else:
        re_ask_check = None
    if re_ask_check:
        overrides_applied.append("re_ask_event")
        coach_message, next_step_for_reask = re_ask_check
        _bsd_log("RE_ASK_OVERRIDE", step=next_step_for_reask, reason="user_already_gave_event")
        internal_state["current_step"] = next_step_for_reask
        internal_state["saturation_score"] = 0.3

    # Stage/question mismatch
    t9 = time.time()
    if not _tool_just_submitted:
        mismatch_stage = detect_stage_question_mismatch(coach_message, state["current_step"], language, state=state)
    else:
        mismatch_stage = None
    t10 = time.time()
    logger.info(f"[PERF] Stage mismatch check: {(t10-t9)*1000:.0f}ms")

    # Never correct backwards: a coach message that quotes earlier content ("what you did")
    # isn't a sign the conversation belongs in that stage — and with SAFETY_NET_DISABLED
    # nothing downstream blocks the backward jump (re-fires earlier cards).
    if mismatch_stage and _safe_stage_index(mismatch_stage, _STAGE_ORDER) < _safe_stage_index(state["current_step"], _STAGE_ORDER):
        logger.info(f"[Safety Net] Ignoring backward stage mismatch {state['current_step']} → {mismatch_stage}")
        mismatch_stage = None

    if mismatch_stage:
        overrides_applied.append("stage_mismatch")
        _bsd_log("STAGE_MISMATCH", llm_step=internal_state.get("current_step"), corrected=mismatch_stage,
                 coach_preview=coach_message[:60])
        logger.warning(f"[Safety Net] Auto-correcting stage mismatch: {state['current_step']} → {mismatch_stage}")
        internal_state["current_step"] = mismatch_stage

    # S2→S3 quality validation
    new_step = internal_state.get("current_step", old_step)
    t11 = time.time()
    if not SAFETY_NET_DISABLED and old_step == "S2" and new_step == "S3":
        logger.info(f"[Safety Net] Validating S2 situation quality before S2→S3...")
        situation_valid, guidance = await validate_situation_quality(state, llm, language)
        logger.info(f"[Safety Net] Validation result: valid={situation_valid}")
        if not situation_valid and guidance:
            overrides_applied.append("s2_quality_block")
            _bsd_log("S2_QUALITY_BLOCK", reason="situation_not_meet_criteria")
            logger.warning(f"[Safety Net] Situation doesn't meet criteria, blocking S2→S3")
            coach_message = guidance
            internal_state["current_step"] = "S2"
    t12 = time.time()
    if old_step == "S2" and new_step == "S3":
        logger.info(f"[PERF] S2 validation: {(t12-t11)*1000:.0f}ms")

    # Stage transition validation
    t13 = time.time()
    is_valid, correction = validate_stage_transition(
        old_step,
        new_step,
        state,
        language,
        coach_message,
        user_message=user_message,
        proposed_collected_data=internal_state.get("collected_data"),
        proposed_reflection=str(internal_state.get("reflection") or ""),
    )
    t14 = time.time()
    logger.info(f"[PERF] Stage transition validation: {(t14-t13)*1000:.0f}ms")
    if old_step != new_step:
        _bsd_log("TRANSITION_ATTEMPT", old_step=old_step, new_step=new_step, allowed=is_valid)

    if not SAFETY_NET_DISABLED and not is_valid and correction:
        overrides_applied.append("transition_block")
        _bsd_log("TRANSITION_BLOCK", old_step=old_step, new_step=new_step, reason=correction[:80])
        logger.warning(f"[Safety Net] Overriding transition {old_step}→{new_step}")
        coach_message = correction
        internal_state["current_step"] = old_step

    # S3 emotional congruence
    if (
        not SAFETY_NET_DISABLED
        and state["current_step"] == "S3"
        and user_message
    ):
        pend = s3_emotional_congruence_emotion_needed(user_message, state, language)
        if pend and not coach_addresses_s3_emotional_congruence(coach_message, pend, language):
            coach_message = s3_emotional_congruence_followup_message(pend, language)
            internal_state["current_step"] = "S3"
            internal_state["saturation_score"] = min(
                float(internal_state.get("saturation_score") or 0.5),
                0.85,
            )
            overrides_applied.append("s3_congruence")
            _bsd_log("S3_CONGRUENCE_OVERRIDE", emotion=pend, user_preview=(user_message or "")[:60])
            logger.warning(
                f"[Safety Net] S3 emotional congruence — overriding coach reply to probe '{pend}'"
            )

    # S6 desired-state validation: reject negative/suppressive "desired" values
    if not SAFETY_NET_DISABLED and state.get("current_step") in ("S6",):
        _s6_cd = internal_state.get("collected_data") or {}
        _neg_emotions = {"פחד", "בושה", "אשמה", "כעס", "עלבון", "חרדה", "ייאוש", "עצב", "תסכול", "שנאה", "גועל", "חוסר אונים",
                         "fear", "shame", "guilt", "anger", "anxiety", "despair", "sadness", "frustration", "hatred", "disgust", "helplessness"}
        _suppress_patterns_he = ["תשתוק", "אל תגיב", "אל תרגיש", "סתום", "לשתוק", "לברוח", "להתעלם", "לא לעשות כלום", "לא לומר כלום"]
        _suppress_patterns_en = ["shut up", "don't respond", "don't feel", "be silent", "run away", "ignore", "do nothing", "say nothing"]

        for field_key, field_label_he in [("emotion_desired", "רגש"), ("thought_desired", "מחשבה"), ("action_desired", "פעולה")]:
            val = _s6_cd.get(field_key, "")
            if not val:
                continue
            val_lower = val.strip().lower() if isinstance(val, str) else ""
            is_negative = False

            if field_key == "emotion_desired" and any(neg in val_lower for neg in _neg_emotions):
                is_negative = True
            if field_key in ("thought_desired", "action_desired"):
                patterns = _suppress_patterns_he if language == "he" else _suppress_patterns_en
                if any(p in val_lower for p in patterns):
                    is_negative = True

            if is_negative:
                logger.warning(f"[Safety Net] S6 desired validation: rejecting {field_key}='{val}' (negative/suppressive)")
                internal_state.get("collected_data", {}).pop(field_key, None)
                overrides_applied.append(f"s6_desired_reject_{field_key}")
                if language == "he":
                    coach_message = (
                        f"רגע — '{val}' זה עדיין מהמקום של המצוי, לא הרצוי. "
                        f"ברצוי אנחנו מחפשים את מה שהיית **באמת רוצה** — לא בריחה או דיכוי, אלא בחירה חופשית. "
                        f"תדמיין שבאותה סיטואציה הכל הולך בדיוק כמו שהיית חולם — "
                        f"{'איזה רגש היית מרגיש?' if field_key == 'emotion_desired' else 'מה היית אומר לעצמך?' if field_key == 'thought_desired' else 'מה היית עושה?'}"
                    )
                else:
                    coach_message = (
                        f"Wait — '{val}' is still from the 'found' place, not the 'desired'. "
                        f"In the desired state, we're looking for what you'd truly WANT — not avoidance or suppression, but a free choice. "
                        f"Imagine that same situation going exactly as you'd dream it — "
                        f"{'what emotion would you feel?' if field_key == 'emotion_desired' else 'what would you tell yourself?' if field_key == 'thought_desired' else 'what would you do?'}"
                    )
                internal_state["current_step"] = "S6"
                break

    # Replace placeholder [נושא] in coach_message
    topic_for_msg = _safe_get_topic_from_collected(internal_state.get("collected_data"))
    if topic_for_msg and ("[" in topic_for_msg or topic_for_msg.strip() in ("[נושא]", "[topic]")):
        topic_for_msg = ""
    if "[נושא]" in coach_message or "[topic]" in coach_message:
        meta_patterns = ("הסביר", "מה חסר", "מה כוונתך", "לא הבנתי", "מה כוונה", "can you explain", "what do you mean")
        skip_for_topic = ("מה שמך", "שלום", "היי", "what's your name", "hello", "hi")
        is_meta = user_message and any(p in (user_message or "").lower() for p in meta_patterns)
        if not topic_for_msg:
            for msg in reversed(state.get("messages", [])):
                if isinstance(msg, dict) and msg.get("sender") == "user":
                    c = (msg.get("content") or "").strip()
                    if c and len(c) >= 10 and not any(p in c.lower() for p in meta_patterns) and not any(s in c.lower() for s in skip_for_topic):
                        topic_for_msg = c[:50] + "..." if len(c) > 50 else c
                        break
        replacement = topic_for_msg or ((user_message[:50] + "..." if len(user_message) > 50 else user_message) if user_message and not is_meta and len((user_message or "").strip()) >= 10 else "הנושא")
        coach_message = coach_message.replace("[נושא]", replacement).replace("[topic]", replacement)

    # Topic refresh
    logger.info(f"[BSD V2] Parsed coach_message: {coach_message[:100]}...")
    logger.info(f"[BSD V2] Parsed internal_state: {json.dumps(internal_state, ensure_ascii=False)[:200]}...")
    _refresh_topic_for_insights_s1_s2(state, internal_state, user_message)

    # Ensure topic populated past S0
    cd = state.get("collected_data") or {}
    if not cd.get("topic") and state.get("current_step") not in ("S0",):
        inferred = _extract_topic_from_conversation(state, user_message, language)
        if inferred:
            cd = {**cd, "topic": inferred}
            state["collected_data"] = cd
            internal_state["collected_data"] = {**internal_state.get("collected_data", {}), "topic": inferred}

    # S7/S8 anti-loop
    current = state.get("current_step", "")
    sat = state.get("saturation_score", 0)
    if current in ("S7", "S8") and sat >= 0.8:
        recent_coach = [
            m for m in state.get("messages", [])[-10:]
            if m.get("sender") == "coach"
            and (m.get("internal_state") or {}).get("saturation_score", 0) >= 0.8
        ]
        if len(recent_coach) >= 3:
            if current == "S7":
                next_step = "S8"
                logger.info("[Safety Net] S7 anti-loop: sat>=0.8 for 3+ turns → forcing advance to S8")
                internal_state["current_step"] = next_step
                state["current_step"] = next_step
            else:
                logger.info("[Safety Net] S8 anti-loop: sat>=0.8 for 3+ turns → forcing stage_ready_to_complete")
                internal_state["stage_ready_to_complete"] = True

    # S15 anti-loop: force completion when commitment exists or stuck too long
    if state.get("current_step") == "S15":
        s15_commitment = (state.get("collected_data") or {}).get("commitment")
        s15_coach_turns = sum(
            1 for m in state.get("messages", [])[-8:]
            if m.get("sender") == "coach"
            and (m.get("internal_state") or {}).get("current_step") == "S15"
        )
        # A vague commitment ("אנסה") gets the one specificity question first (s15_commitment overlay)
        s15_vague = bool(s15_commitment) and any(
            w in str(s15_commitment) for w in ("אנסה", "אשתדל", "אולי", "ננסה", "לנסות", "נשתדל", "להשתדל")
        ) and not state.get("_s15_specificity_asked")
        if s15_vague:
            state["_s15_specificity_asked"] = True
        elif s15_commitment and s15_coach_turns >= 1:
            logger.info("[Safety Net] S15: commitment filled + %d coach turns → forcing stage_ready_to_complete", s15_coach_turns)
            internal_state["stage_ready_to_complete"] = True
        elif s15_coach_turns >= 3 and state.get("saturation_score", 0) >= 0.8:
            logger.info("[Safety Net] S15 anti-loop: sat>=0.8 for 3+ turns without commitment → forcing stage_ready_to_complete")
            internal_state["stage_ready_to_complete"] = True

    # Block stage completion on stage-opening turns
    if state.get("_stage_opening"):
        if internal_state.get("stage_ready_to_complete"):
            logger.warning("[Safety Net] Blocked stage_ready_to_complete on stage-opening turn")
            internal_state["stage_ready_to_complete"] = False
        internal_state["current_step"] = old_step

    # Macro-stage boundary clamp
    from .stage_intro_schema import step_to_macro_stage, MACRO_STAGE_END_STEPS
    final_step = internal_state.get("current_step", old_step)
    old_macro = step_to_macro_stage(old_step)
    new_macro = step_to_macro_stage(final_step)
    if old_macro and new_macro and old_macro != new_macro:
        end_step = MACRO_STAGE_END_STEPS.get(old_macro, old_step)
        logger.warning(
            "[Macro Clamp] Model crossed %s→%s boundary (%s→%s). Clamping to %s + stage_ready_to_complete.",
            old_macro, new_macro, old_step, final_step, end_step,
        )
        internal_state["current_step"] = end_step
        internal_state["stage_ready_to_complete"] = True

    return coach_message, internal_state, overrides_applied


async def handle_conversation(
    user_message: str,
    state: Dict[str, Any],
    language: str = "he",
    user_gender: Optional[str] = None,
    conversation_id: Optional[int] = None,
    user_name: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Handle single conversation turn in V2."""
    if SAFETY_NET_DISABLED:
        logger.warning("[Safety Net] DISABLED (BSD_V2_SAFETY_NET_DISABLED=1)")
    _bsd_log("TURN_START", step=state['current_step'], saturation=state['saturation_score'],
             msg_count=len(state.get('messages', [])), user_preview=user_message[:80])
    logger.info(f"[BSD V2] Handling message: '{user_message[:50]}...'")
    logger.info(f"[BSD V2] Current step: {state['current_step']}, saturation: {state['saturation_score']:.2f}")
    logger.info(f"[BSD V2] Message count in state: {len(state.get('messages', []))}")

    early = _handle_early_returns(user_message, state, language)
    if early:
        return early
    if user_gender:
        state["_user_gender"] = user_gender  # the cards are worded in the client's gender (S12 3+3)
    if user_name is not None:
        stamp_addressee(state, user_gender, user_name)  # the coach uses the name at warm moments (Dec 2026)
    _s12_update_permission(state, user_message)

    try:
        start_time = time.time()

        coach_message, suggestions, internal_state = await _call_llm_and_parse(
            state, user_message, language, user_gender
        )
        state["_llm_ms"] = int((time.time() - start_time) * 1000)  # the API's turn timing pops it

        old_step = state["current_step"]
        llm = get_azure_chat_llm_4o_mini()
        coach_message, internal_state, overrides_applied = await _apply_safety_nets(
            coach_message, internal_state, state, user_message, language, llm, old_step
        )

        if state.get("ux_version", 2) >= 3 and (old_step in ("S8", "S9") or state.get("current_step") == "S9"):
            # in S8 the client formulated once the coach asked the formulation question and he answered it
            prev8 = next((m.get("content") or "" for m in reversed(state.get("messages") or []) if m.get("sender") == "coach"), "")
            formulated8 = old_step != "S8" or _s8_asks_formulation(prev8)
            coach_message = _strip_motive_in_pattern_reflection(coach_message, formulated=formulated8)
        state = add_message(state, "user", user_message)
        state = add_message(state, "coach", coach_message, internal_state)
        consume_session_flow_flags(state)

        # Gate auto-advance: backend is the authority on step advancement.
        # If collected_data satisfies the gate, advance regardless of LLM decision.
        # BUT: skip when stage_ready_to_complete is signaled — the frontend
        # stage-complete screen must show before crossing macro boundaries.
        is_v3 = state.get("ux_version", 2) >= 3
        if is_v3:
            _block_v3_backward_step(state, internal_state, old_step)
            if user_gender == "female":
                _feminize_stances(state.get("collected_data") or {})
            _drop_premature_vision(state, old_step)
            # The LLM may leave S5 on its own (V2 S5 gate) — hold until the matzui summary
            # card ("האם דייקתי?") was shown; the V3 gate below decides when to move on
            if old_step == "S5" and state.get("current_step") == "S6" and not state.get("_matzui_summary_sent"):
                state["current_step"] = "S5"
                internal_state["current_step"] = "S5"
            # Floors one at a time: the LLM may jump S9→S11 or leave S10 before the stance was explored and the
            # trigger asked — hold it; the V3 gate below decides (with its own anti-loop)
            # S14: the coach asked the widening question but also moved to S15 — the card would cover the question
            if old_step == "S14" and state.get("current_step") == "S15" and "?" in coach_message:
                state["current_step"] = "S14"
                internal_state["current_step"] = "S14"
            if (old_step == "S9" and state.get("current_step") == "S10"
                    and (not _asks_root_question(coach_message) or (_s9_fear_only(state) and not _asks_s9_action_rule(coach_message)))
                    and count_turns_in_step(state, "S9") < _S9_MAX_TURNS):
                state["current_step"] = "S9"
                internal_state["current_step"] = "S9"
            stance_now = (state.get("collected_data") or {}).get("stance") or {}
            if (old_step in ("S9", "S10") and state.get("current_step") == "S11"
                    and (not (isinstance(stance_now, dict) and stance_now.get("activation_trigger"))
                         or (old_step == "S10" and not _s10_control_answered(state.get("messages") or [])
                             and count_turns_in_step(state, "S10") < 7))):
                state["current_step"] = "S10"
                internal_state["current_step"] = state["current_step"]
            if _s15_close_now(state):
                closed15 = _drop_trailing_questions(coach_message)
                if closed15 and closed15 != coach_message:
                    logger.info("[BSD V3] S15: process closed — dropped the trailing question")
                    coach_message = closed15
                    if state.get("messages") and state["messages"][-1].get("sender") == "coach":
                        state["messages"][-1]["content"] = closed15
                internal_state["stage_ready_to_complete"] = True
            _apply_v3_stage_complete_guards(state, internal_state)
            if state.get("current_step") == "S15" and internal_state.get("stage_ready_to_complete"):
                state["_s15_closing_given"] = True
        stage_completing = internal_state.get("stage_ready_to_complete", False)
        cur_step = state.get("current_step", "S0")
        cd = state.get("collected_data") or {}
        if is_v3 and isinstance(cd.get("pattern"), str):
            cd["pattern"] = _fix_pattern_infinitive(_strip_pattern_motive(cd["pattern"]))
        gate_next = _check_gate_met_v3(state) if is_v3 else _check_gate_met(cur_step, cd)
        if is_v3:
            _clean_stances(cd)
            if language == "he":
                # silent proofreading of the quotes that reach the coaching-request card (separate call; see proofread.py)
                from .proofread import proofread_request_texts
                if await proofread_request_texts(cd) and (cd.get("coaching_request") or {}).get("floor"):
                    from .coaching_request import compose_coaching_request
                    cd["commitment"] = compose_coaching_request(cd["coaching_request"])
            if user_gender == "female":
                _feminize_stances(cd)
        if gate_next and cur_step != gate_next and not stage_completing:
            from .stage_intro_schema import step_to_macro_stage
            if step_to_macro_stage(gate_next) != step_to_macro_stage(cur_step):
                # Never cross a macro boundary silently — the stage-complete screen comes first
                logger.info(f"[BSD V2] Gate met {cur_step}→{gate_next} at macro end — signaling stage_ready_to_complete")
                internal_state["stage_ready_to_complete"] = True
            else:
                logger.info(f"[BSD V2] Gate auto-advance: {cur_step}→{gate_next}")
                state["current_step"] = gate_next
        elif gate_next and stage_completing:
            logger.info(f"[BSD V2] Gate met {cur_step}→{gate_next} but stage_ready_to_complete — deferring to frontend")
        state.pop("_turn_from_card", None)

        end_time = time.time()
        total_ms = (end_time - start_time) * 1000
        logger.info(f"[BSD V2] Updated to step: {state['current_step']}, saturation: {state['saturation_score']:.2f}")
        logger.info(f"[BSD V2] Total messages now: {len(state['messages'])}")
        logger.info(f"[PERF] ⏱️  TOTAL TIME: {total_ms:.0f}ms ({total_ms/1000:.1f}s)")
        _bsd_log("TURN_END", final_step=state['current_step'], overrides=overrides_applied,
                 collected_data_keys=[k for k, v in _safe_collected_dict(state.get('collected_data')).items() if v])

        cd = state.get("collected_data") or {}
        # Use cur_step (before gate advance) — suggestions are for the CURRENT turn's response
        if cur_step == "S7" and cd.get("gap_name") and not cd.get("gap_score"):
            suggestions = [str(i) for i in range(1, 11)]

        # V2 only: in V3 the emotions came from the card and the coach moves on to the thought question
        if not is_v3 and cur_step == "S3" and cd.get("emotions") and isinstance(cd["emotions"], list):
            suggestions = cd["emotions"]

        state["_suggestions"] = suggestions
        return coach_message, state

    except ContentFilterBlockedError:
        logger.warning("[BSD V2] Content filter blocked coach response after retry")
        return content_filter_user_message(language), state
    except Exception as e:
        logger.error(f"[BSD V2] Error handling conversation: {e}")
        import traceback
        traceback.print_exc()
        try:
            from .error_buffer import capture_error
            capture_error("handle_conversation", e, {"user_msg_preview": (user_message or "")[:80]})
        except Exception:
            pass

        err_text = str(e)
        if "RateLimitReached" in err_text or "Error code: 429" in err_text or "429" in err_text:
            if language == "he":
                return "יש כרגע עומס רגעי במערכת. ננסה שוב בעוד כמה שניות ונמשיך מאותה נקודה.", state
            return "There is temporary load on the model right now. Please retry in a few seconds and we will continue from the same point.", state

        if is_content_filter_error(e):
            return content_filter_user_message(language), state

        if language == "he":
            fallback = "מצטער, היתה בעיה טכנית. האם נוכל לנסות שוב?"
        else:
            fallback = "Sorry, there was a technical issue. Can we try again?"

        return fallback, state

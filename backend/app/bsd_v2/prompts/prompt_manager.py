"""
BSD V2 - Dynamic Prompt Manager
Assembles stage-specific prompts on-the-fly for performance optimization.
"""

from pathlib import Path
from typing import Dict, List
from functools import lru_cache

STAGE_FILES: Dict[str, str] = {
    "S0": "s0_contract.md", "S1": "s1_topic.md", "S2": "s2_event.md",
    "S3": "s3_emotions.md", "S4": "s4_thought.md",
    "S5": "s5_action.md",       # מצוי - מעשה בלבד
    "S6": "s6_desired.md",     # רצוי - רגש, מחשבה, מעשה
    "S7": "s6_gap.md",         # פער
    "S8": "s7_pattern.md",     # דפוס
    "S9": "s7_paradigm.md",    # פרדיגמה (מחשבת המעשה)
    "S10": "s8_stance_trigger.md",  # עמדה + טריגר
    "S11": "s8_stance.md",     # רווחים והפסדים
    "S12": "s9_forces.md", "S13": "s10_choice.md", "S14": "s11_vision.md", "S15": "s12_commitment.md",
}

# V3 stage prompts — shorter, tool-aware versions for hybrid UI.
# When ux_version >= 3 and a V3 prompt exists, it replaces the V2 stage prompt.
# Stages without a V3 prompt (S4, S8, S14) use the V2 prompt as-is.
V3_STAGE_FILES: Dict[str, str] = {
    "S2": "v3/s2_event.md",
    "S3": "v3/s3_emotions.md",
    "S4": "v3/s4_thought.md",
    "S5": "v3/s5_action.md",
    "S6": "v3/s6_desired.md",
    "S7": "v3/s7_gap.md",
    "S9": "v3/s9_paradigm_stance.md",   # paradigm (card)
    "S10": "v3/s9_paradigm_stance.md",  # stance (chat) — membership only; content comes from the overlay
    "S11": "v3/s11_gains_losses.md",
    "S12": "v3/s12_forces.md",
    "S13": "v3/s13_choice.md",
    "S14": "v3/s14_vision.md",
    "S15": "v3/s15_commitment.md",
}

SUPPORTED_LANGUAGES = {"he", "en"}

# Per-stage collected_data instructions — only the relevant fields.
# Keeps the prompt focused so the model doesn't get ideas about other stages.
STAGE_COLLECTED_DATA_HE: Dict[str, str] = {
    "S0": "`collected_data`: אין שדות לעדכן ב-S0.",
    "S1": "`collected_data`: מלא `topic` — נושא האימון במשפט קצר.",
    "S2": "`collected_data`: מלא `event_description` (תיאור האירוע). עדכן גם `topic` אם המתאמן חידד.",
    "S3": "`collected_data`: מלא `emotions` — רשימת רגשות שהמשתמש הביע.",
    "S4": "`collected_data`: מלא `thought` — המשפט הפנימי / מחשבה באותו רגע.",
    "S5": "`collected_data`: מלא `action_actual` — מה עשה בפועל (מצוי).",
    "S6": "`collected_data`: מלא `action_desired`, `emotion_desired`, `thought_desired` — מה היה רוצה לעשות/להרגיש/לחשוב (רצוי).",
    "S7": "`collected_data`: מלא `gap_name` (שם הפער), `gap_score` (ציון 1-10), `gap_booklet_moves` (מערך: belief, opportunity, dwelling, authenticity — עדכן מצטבר).",
    "S8": "`collected_data`: מלא `pattern` — התגובה האוטומטית החוזרת בלבד (בלי ה\"כי…\" / \"כדי ש…\" — אלה שייכים לפרדיגמה).",
    "S9": "`collected_data`: מלא `paradigm` — הפרדיגמה / מחשבת המעשה ('ככה זה אצלי').",
    "S10": "`collected_data`: ב־`stance` מלא `reality_belief` (העמדה = תפיסת המציאות, במילים שלו: 'אני מאמין ש...'), `short` (אותה עמדה מזוקקת, עד 12 מילים) ו-`activation_trigger` (טריגר).",
    "S11": "`collected_data`: ב־`stance` מלא `gains` ו-`losses` (טבלת רווח והפסד).",
    "S12": "`collected_data`: מלא `forces` — `source` (מקור) ו-`nature` (טבע); יעד 6+6, ראשון = מובילה. `offer_trait_picker`: true רק כשיש ריכוז ברור לשני הצדדים.",
    "S13": "`collected_data`: מלא `renewal` — בחירה/עמדה חדשה. תמהיל כמ\"ז באחוזים.",
    "S14": "`collected_data`: מלא `vision` — תמונת עתיד.",
    "S15": "`collected_data`: מלא `commitment` — צעד מחויבות קונקרטי.",
}
STAGE_COLLECTED_DATA_EN: Dict[str, str] = {
    "S0": "`collected_data`: No fields to update in S0.",
    "S1": "`collected_data`: Fill `topic` — short coaching topic sentence.",
    "S2": "`collected_data`: Fill `event_description`. Also update `topic` if the user refined it.",
    "S3": "`collected_data`: Fill `emotions` — list of emotions the user expressed.",
    "S4": "`collected_data`: Fill `thought` — the inner sentence / thought in that moment.",
    "S5": "`collected_data`: Fill `action_actual` — what the user actually did.",
    "S6": "`collected_data`: Fill `action_desired`, `emotion_desired`, `thought_desired`.",
    "S7": "`collected_data`: Fill `gap_name`, `gap_score`, `gap_booklet_moves` (cumulative array).",
    "S8": "`collected_data`: Fill `pattern` — the recurring pattern identified.",
    "S9": "`collected_data`: Fill `paradigm` — 'that's how it is for me'.",
    "S10": "`collected_data`: In `stance`, fill `reality_belief` and `activation_trigger`.",
    "S11": "`collected_data`: In `stance`, fill `gains` and `losses`.",
    "S12": "`collected_data`: Fill `forces` — `source` and `nature`; target 6+6, first = leading trait. `offer_trait_picker`: true only with clear summary for both sides.",
    "S13": "`collected_data`: Fill `renewal` — new choice/stance. KaMaZ mix in percentages.",
    "S14": "`collected_data`: Fill `vision` — future picture.",
    "S15": "`collected_data`: Fill `commitment` — concrete first step.",
}

# Gate per stage only – each stage sees only its transition rule
STAGE_GATES_HE: Dict[str, str] = {
    "S0": "**Gate (S0→S1):** רשות מפורשת להתחיל (כן/בסדר/בוא נתחיל).",
    "S1": "**Gate (S1→S2):** נושא ברור אחרי 2–3 תורות (מספיק להבין על מה להתאמן).",
    "S2": "**Gate (S2→S3):** 5 תנאים: ✓ מתי ✓ מעורבות ✓ רגש ✓ מגע אינטראקטיבי ✓ **פירוט מספיק** (לא רק שם כמו 'מריבה' — צריך תיאור של מה קרה/נאמר). ⛔ **S3 = שלב כרטיס — סיים בהצהרה חמה בלבד ('עכשיו נזהה יחד את הרגשות...'), אסור לשאול 'מה הרגשת?' או כל שאלה — כרטיס בחירת רגשות יופיע מיד.**",
    "S3": "**Gate (S3→S4):** 2 רגשות + תור הכרה רגשית (שהמשתמש הרגיש שנשמע) — עבור ל-S4. ⛔ **S4 = שלב צ'אט — סיים בשאלת המחשבה: 'ומה עבר לך בפנים, בראש — מה האמירה הפנימית?'**",
    "S4": "**Gate (S4→S5):** משפט מחשבה ברור באותו רגע. ⛔ **קודם אשר את המחשבה ('מדויק?'), חכה לתשובה. רק אחרי אישור** → S5 = שלב כרטיס — סיים בהצהרה חמה ('עכשיו נראה מה עשית בפועל'), **אסור לשאול 'מה עשית?' או 'אם כן...'** — כרטיס הפעולה יופיע מיד.",
    "S5": "**Gate (S5→S6):** מעשה בפועל ברור + סיכום מצוי (רגש+מחשבה+מעשה) מאושר בטקסט או בכרטיס. ⛔ **S6 = שלב כרטיס — סיים בהצהרה חמה, אסור לשאול שאלה.**",
    "S6": "**Gate (S6→S7):** יש רצוי (מעשה+רגש+מחשבה) מהכרטיס? → שקף בחום, הגדר `current_step: \"S7\"` **תמיד**, ללא וולידציה חוסמת. כרטיס הפער יופיע מיד.",
    "S7": "**Gate (S7→S8):** בדיוק 3 תורות: (1) שיקוף+אמונה, (2) קבל+הזדמנות, (3) סיכום+שאלת דפוס→S8. תשובה קצרה=מספיקה. אסור יותר מ-3 תורות. אסור 'איך מתבטא?'.",
    "S8": "**Gate (S8→S9):** המתאמן ניסח את הדפוס במילים שלו (הניסוח שלו הוא האישור) — או אישר ניסוח שחובר יחד.",
    "S9": "**Gate (S9→S10):** פרדיגמה מנוסחת — ה'ככה זה' של המתאמן: חוק פנימי / הדרך המובנת מאליה עבורו, במילים שלו (לא חייב לכלול את המילים 'ככה זה אצלי').",
    "S10": "**Gate (S10→S11):** עמדה במילים של המתאמן — שנחקרה בסבלנות (כולל מאיפה היא מגיעה) — ואחריה טריגר.",
    "S11": "**Gate (S11→S12):** 2+ רווחים + 2+ הפסדים של האמונה (לא של ההתנהגות) + הבנת המתח.",
    "S12": "**Gate (S12→S13):** חקר מקור (מאקרו) ואז טבע (מאקרו) — בלי עיגון לאירוע האימון; ב־`forces` **6+6** + **מובילה ראשונה** בכל רשימה; או **הסכמה מפורשת** לקיצור (ב־`reflection`). המערכת חוסמת מעבר בלי זה.",
    "S13": "**Gate (S13→S14):** `renewal` מלא (עמדה חדשה) + המתאמן תיאר לפחות פרדיגמה או דפוס חדשים. תמהיל כמ\"ז רצוי אך לא חוסם.",
    "S14": "**Gate (S14→S15):** תמונת עתיד ברורה.",
    "S15": "**Gate (S15→סיום):** מחויבות קונקרטית.",
}
STAGE_GATES_EN: Dict[str, str] = {
    "S0": "**Gate (S0→S1):** Explicit permission to start (yes/okay/let's go).",
    "S1": "**Gate (S1→S2):** Clear topic after 2–3 turns.",
    "S2": "**Gate (S2→S3):** 5 conditions: ✓ when ✓ involvement ✓ emotion ✓ interactive contact ✓ **sufficient detail**. ⛔ **S3 = card stage — end with warm statement only ('now let's identify the emotions...'), NEVER ask 'what did you feel?' — emotion card appears automatically.**",
    "S3": "**Gate (S3→S4):** 2 emotions + emotional recognition turn — advance to S4. ⛔ **S4 = chat stage — end with the thought question.**",
    "S4": "**Gate (S4→S5):** Clear thought sentence. ⛔ **First confirm the thought ('accurate?'), wait for response. Only after confirmation** → S5 = card stage — warm statement only, NEVER ask 'what did you do?' or 'if so...' — action card appears automatically.",
    "S5": "**Gate (S5→S6):** Clear action + confirmed summary. ⛔ **S6 = card stage — warm statement only, no questions.**",
    "S6": "**Gate (S6→S7):** Desired (action+emotion+thought) collected from card? → Reflect warmly, set `current_step: \"S7\"` **always**, no blocking validation. Gap card appears immediately.",
    "S7": "**Gate (S7→S8):** Exactly 3 turns: (1) reflect+belief, (2) accept+opportunity, (3) summary+pattern question→S8. Short answer=sufficient. Max 3 turns. Never ask 'how does it manifest?'.",
    "S8": "**Gate (S8→S9):** The client formulated the pattern in his own words (his wording is the confirmation) — or confirmed a jointly built wording.",
    "S9": "**Gate (S9→S10):** Paradigm formulated with 'that's how it is for me'.",
    "S10": "**Gate (S10→S11):** Stance in the client's words, explored patiently (incl. where it comes from), then the trigger.",
    "S11": "**Gate (S11→S12):** 2+ gains + 2+ losses of the belief (not behavior) + tension understood.",
    "S12": "**Gate (S12→S13):** Source (macro life), then nature (macro) — not anchored to the coaching-event story; in `forces` **6+6** + **first item** = leading trait each side; or **explicit** consent to a shorter card (in `reflection`). The API blocks the transition without this.",
    "S13": "**Gate (S13→S14):** `renewal` filled (new stance) + user described at least paradigm or pattern. KaMaZ mix encouraged but not blocking.",
    "S14": "**Gate (S14→S15):** Clear vision.",
    "S15": "**Gate (S15→End):** Specific commitment.",
}


def _load_file(file_path: str) -> str:
    with open(file_path, 'r', encoding='utf-8') as f:
        return f.read()


def _normalize_language(language: str) -> str:
    if not language:
        return "he"
    normalized = language.lower().strip()
    if normalized.startswith("he"):
        return "he"
    if normalized.startswith("en"):
        return "en"
    return "he"


def _resolve_prompt_file(base_dir: Path, language: str, filename: str) -> Path:
    """
    Resolve prompt file with backward compatibility.
    Preferred: <base>/<language>/<filename>
    Fallback:  <base>/<filename>
    """
    lang_path = base_dir / language / filename
    if lang_path.exists():
        return lang_path

    legacy_path = base_dir / filename
    if legacy_path.exists():
        return legacy_path

    raise FileNotFoundError(f"Prompt file not found for language={language}: {filename}")


# V2 card overlays — appended to V2 prompt when card data is present.
# V2 provides full coaching depth; overlay adds card-specific instructions.
_V2_CARD_OVERLAY_FILES: Dict[str, str] = {
    "S2": "s2_event.md",
    "S3": "s3_emotions.md",
    "S4": "s4_thought.md",
    "S5": "s5_action.md",
    "S6": "s6_desired.md",
    "S7": "s7_gap.md",
    "S8": "s8_pattern.md",
    "S9": "s9_paradigm.md",
    "S10": "s10_stance.md",
    "S11": "s11_gains_losses.md",
    "S12": "s12_forces.md",
    "S13": "s13_choice.md",
    "S14": "s14_vision.md",
    "S15": "s15_commitment.md",
}

_V3_TOOL_DATA_KEYS: Dict[str, str] = {
    "S2": "event_description",
    "S3": "emotions",
    "S5": "action_actual",
    "S6": "action_desired",
    "S7": "gap_name",
    "S9": "paradigm",
    # Nested keys: stance/forces are initialized as non-empty dicts, so check the card's own field
    "S11": "stance.gains",
    "S12": "forces.source",
    "S13": "renewal",
    "S15": "commitment",
}

# Floors one at a time (expert review vs. the booklet): S9 = paradigm (card), S10 = stance (chat).
# S10 uses only its V3 overlay — the V2 stance file has a mandatory Pre-Check and control/environment
# trigger questions the redesign removed.
_V3_V2_STAGE_FILE_ALIAS: Dict[str, str] = {}
# S13: the V2 choice file walks the full top-down rebuild + the mix exercise; with the overlay's one-turn
# acknowledgment the model fell back to it and looped (30 turns). The mix exercise is deferred by the user.
# S15: the V2 commitment file (asks "אני מתחייב…") conflicts with the booklet's coaching-request card
# S12: the V2 forces file explores in chat and listed fears/avoidance as nature forces (expert: they are not).
_V3_OVERLAY_ONLY_STEPS = {"S2", "S10", "S12", "S13", "S14", "S15"}


def _get_collected_value(cd: dict, data_key: str):
    value = cd
    for part in data_key.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def assemble_system_prompt(current_step: str, language: str = "he", user_gender: str = None, ux_version: int = 2,
                           collected_data: dict = None, s12_phase: str = None) -> str:
    """Assemble focused prompt for current stage and language.
    user_gender: 'male', 'female', or None - from user dashboard. Affects אתה/את etc.
    ux_version: 2 or 3 - when 3, includes v3_hybrid_addon.md.
    collected_data: current collected_data dict — used in V3 to detect pre-tool vs post-tool."""
    lang = _normalize_language(language)
    prompts_dir = Path(__file__).parent
    core_dir = prompts_dir / "core"
    stages_dir = prompts_dir / "stages"

    core_files: List[str] = [
        "persona.md",
        "coach_charter.md",
        "process_map.md",
        "response_format.md",
    ]

    core_sections = []
    for core_file in core_files:
        resolved = _resolve_prompt_file(core_dir, lang, core_file)
        core_sections.append(_load_file(str(resolved)).strip())

    # V3 hybrid addon: include extra instructions for structured UI
    if ux_version >= 3:
        v3_addon_path = core_dir / "v3_hybrid_addon.md"
        if v3_addon_path.exists():
            core_sections.append(_load_file(str(v3_addon_path)).strip())

    # Inject only the gate relevant for THIS stage
    gates_dict = STAGE_GATES_HE if lang == "he" else STAGE_GATES_EN
    gate_content = gates_dict.get(current_step, "")
    if ux_version >= 3 and current_step == "S1":
        gate_content = ""  # V3 S1 is exactly one turn; the server moves to S2 on the next message
    safety_he = "**Safety:** אל תחזור על שאלות. \"אמרתי כבר\" → התנצל ועבור. שאל בלבד."
    safety_en = "**Safety:** No repeated questions. \"I already said\" → Apologize and move on. Questions only."
    gate_section = f"\n\n{gate_content}\n\n---\n\n{safety_he if lang == 'he' else safety_en}"

    # V3: choose between pre-tool prompt (data not yet collected) and post-tool prompt (data collected)
    if ux_version >= 3 and current_step == "S1":
        # V3 opening turn (Dec 2026 volunteer test: 10 of 33 left right after a first reply that demanded an event):
        # one warm reflection + one easy question; the event card comes on the next turn
        stage_content = _load_file(str(stages_dir / "v3" / "s1_opening.md")).strip()
    elif ux_version >= 3 and (current_step in V3_STAGE_FILES or current_step in _V2_CARD_OVERLAY_FILES):
        cd = collected_data or {}
        data_key = _V3_TOOL_DATA_KEYS.get(current_step)

        if data_key is None:
            # Chat-only stage (no card, e.g. S4) — V2 prompt + overlay for card transitions
            stage_file = STAGE_FILES.get(current_step, "s1_topic.md")
            stage_path = _resolve_prompt_file(stages_dir, lang, stage_file)
            v2_content = _load_file(str(stage_path)).strip()

            overlay_file = _V2_CARD_OVERLAY_FILES.get(current_step)
            overlay_dir = stages_dir / "v2_card_overlays"
            if overlay_file and (overlay_dir / overlay_file).exists():
                overlay_content = _load_file(str(overlay_dir / overlay_file)).strip()
                stage_content = (overlay_content if current_step in _V3_OVERLAY_ONLY_STEPS
                                 else f"{overlay_content}\n\n---\n\n{v2_content}")
            else:
                stage_content = v2_content
        else:
            val = _get_collected_value(cd, data_key)
            tool_data_present = bool(val) and val != [] and val != {}

            if tool_data_present:
                # Post-card: prefer card_aware (single file) over overlay+V2 (two files)
                card_aware_dir = stages_dir / "v2_card_aware"
                stage_base = STAGE_FILES.get(current_step, "s1_topic.md")
                # Map stage file to card_aware name
                _card_aware_map = {
                    "S6": "s6_desired.md", "S7": "s7_gap.md",
                }
                ca_file = _card_aware_map.get(current_step)
                if ca_file and (card_aware_dir / ca_file).exists():
                    stage_content = _load_file(str(card_aware_dir / ca_file)).strip()
                else:
                    # Fallback: overlay + V2
                    v2_step = _V3_V2_STAGE_FILE_ALIAS.get(current_step, current_step)
                    stage_file = STAGE_FILES.get(v2_step, "s1_topic.md")
                    stage_path = _resolve_prompt_file(stages_dir, lang, stage_file)
                    v2_content = _load_file(str(stage_path)).strip()

                    overlay_file = _V2_CARD_OVERLAY_FILES.get(current_step)
                    overlay_dir = stages_dir / "v2_card_overlays"
                    if overlay_file and (overlay_dir / overlay_file).exists():
                        overlay_content = _load_file(str(overlay_dir / overlay_file)).strip()
                        stage_content = (overlay_content if current_step in _V3_OVERLAY_ONLY_STEPS
                                         else f"{overlay_content}\n\n---\n\n{v2_content}")
                    else:
                        stage_content = v2_content
            elif current_step == "S12" and s12_phase in ("permission", "to_card"):
                # S12 3+3: the permission turn, then a one-line turn under each card (the explanation before the
                # old card is gone — the permission question replaces it)
                stage_content = _load_file(str(stages_dir / "v3" / f"s12_{s12_phase}.md")).strip()
            else:
                # Pre-card: check for stage-specific pre-tool first, then generic
                stage_pre_tool_path = stages_dir / "v3" / f"pre_tool_{current_step.lower()}.md"
                if stage_pre_tool_path.exists():
                    stage_content = _load_file(str(stage_pre_tool_path)).strip()
                else:
                    pre_tool_path = stages_dir / "v3" / "pre_tool.md"
                    if pre_tool_path.exists():
                        stage_content = _load_file(str(pre_tool_path)).strip()
                    else:
                        stage_file = STAGE_FILES.get(current_step, "s1_topic.md")
                        stage_path = _resolve_prompt_file(stages_dir, lang, stage_file)
                        stage_content = _load_file(str(stage_path)).strip()
    else:
        stage_file = STAGE_FILES.get(current_step, "s1_topic.md")
        stage_path = _resolve_prompt_file(stages_dir, lang, stage_file)
        stage_content = _load_file(str(stage_path)).strip()

    stage_title = f"# שלב נוכחי: {current_step}" if lang == "he" else f"# Current Stage: {current_step}"
    response_format = core_sections[-1]

    # Stage-specific collected_data instruction (appended to the response format below)
    cd_dict = STAGE_COLLECTED_DATA_HE if lang == "he" else STAGE_COLLECTED_DATA_EN
    cd_instruction = cd_dict.get(current_step, "")

    # Gender instruction (from user dashboard) - critical for correct אתה/את
    gender_suffix = ""
    if lang == "he" and user_gender:
        if user_gender == "female":
            gender_suffix = "\n\n**מגדר:** המתאמן/ת היא אישה. פנה אליה ב'את' (לא 'אתה')."
        elif user_gender == "male":
            gender_suffix = "\n\n**מגדר:** המתאמן/ת הוא גבר. פנה אליו ב'אתה' (לא 'את')."
    elif lang == "en" and user_gender:
        if user_gender == "female":
            gender_suffix = "\n\n**Gender:** The coachee is female."
        elif user_gender == "male":
            gender_suffix = "\n\n**Gender:** The coachee is male."

    # Azure prompt caching is a prefix match: the per-user gender line goes LAST so users of either gender share
    # the cached stage prompt. (Moving the V3 addon ahead of the stage parts gave a longer cross-stage prefix but
    # changed behavior — the s2_to_s3_no_question regression failed 3/5 — so the stage order is unchanged.)
    core_text = "\n\n---\n\n".join(core_sections[:-1])
    if cd_instruction:
        response_format = response_format + f"\n\n{cd_instruction}"
    return f"""{core_text}{gate_section}

{stage_title}

{response_format}

---

{stage_content}{gender_suffix}
"""


def get_prompt_stats(current_step: str, language: str = "he") -> Dict[str, int]:
    prompt = assemble_system_prompt(current_step, language=language)
    words = len(prompt.split())
    return {
        "chars": len(prompt),
        "words": words,
        "estimated_tokens": int(words * 1.7)
    }

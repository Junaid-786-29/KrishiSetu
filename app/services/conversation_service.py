from datetime import datetime, timezone
import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ConversationMessage, ConversationSession, Farmer
from app.services.action_plan import generate_application_action_plan
from app.services.application_service import list_farmer_applications
from app.services.document_readiness import calculate_scheme_document_readiness
from app.services.farmer_matching import run_farmer_matching
from app.services.scheme_discovery import list_schemes

SUPPORTED_CONVERSATION_LANGUAGES = frozenset({"en", "kn", "hi"})

ALLOWED_INTENTS = frozenset(
    {
        "greeting",
        "scheme_discovery",
        "eligibility_check",
        "document_readiness",
        "application_assistance",
        "application_tracking",
        "help",
        "change_language",
    }
)

LANGUAGE_SELECT_PROMPT = (
    "Welcome to KrishiSetu! Please choose your language:\n"
    "1. English\n"
    "2. ಕನ್ನಡ (Kannada)\n"
    "3. हिंदी (Hindi)\n\n"
    "ಕೃಷಿಸೇತುಗೆ ಸ್ವಾಗತ! ದಯವಿಟ್ಟು ಭಾಷೆಯನ್ನು ಆಯ್ಕೆಮಾಡಿ (1/2/3).\n"
    "कृषिसेतु में आपका स्वागत है! कृपया अपनी भाषा चुनें (1/2/3)।"
)

LANGUAGE_TOKENS: dict[str, str] = {
    "english": "en",
    "en": "en",
    "1": "en",
    "kannada": "kn",
    "kn": "kn",
    "ಕನ್ನಡ": "kn",
    "2": "kn",
    "hindi": "hi",
    "हिंदी": "hi",
    "हिन्दी": "hi",
    "3": "hi",
}

CHANGE_LANGUAGE_PHRASES = (
    "change language",
    "switch language",
    "language",
    "ಭಾಷೆ ಬದಲಿಸಿ",
    "ಭಾಷೆ",
    "भाषा बदलें",
    "भाषा",
)

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "lang_set": "Language set to English.",
        "menu": (
            "How can I help you today? Reply with a topic or number:\n"
            "1. Show available schemes\n"
            "2. Check my eligibility\n"
            "3. Check missing documents\n"
            "4. How to apply (Action Plan)\n"
            "5. Track my applications\n"
            "Type 'Change language' anytime to switch."
        ),
        "no_schemes": "No active verified government schemes are currently listed for your location.",
        "schemes_header": "Active verified schemes relevant to your profile ({count}):",
        "elig_header": "Preliminary eligibility summary (not official government approval):",
        "docs_header": "Document readiness for {scheme} ({pct}% ready):",
        "docs_missing": "Missing/unknown: {docs}",
        "docs_all_ok": "All listed required documents are marked available.",
        "plan_header": "Application Action Plan for {scheme} (KrishiSetu does not submit applications directly):",
        "apps_empty": "You have no self-reported application tracking records yet.",
        "apps_header": "Your application tracking records (self-reported, not government-confirmed):",
        "fallback": (
            "I could not match that to a specific KrishiSetu action. "
            "Try asking about schemes, eligibility, documents, how to apply, or application status."
        ),
        "unlinked_whatsapp": (
            "Your WhatsApp number is not linked to a verified KrishiSetu farmer profile. "
            "Please register or verify your WhatsApp number on the KrishiSetu portal."
        ),
        "unsupported_media": "Sorry, I currently support text messages only. Please send a text message or type 'Help'.",
    },
    "kn": {
        "lang_set": "ಭಾಷೆಯನ್ನು ಕನ್ನಡಕ್ಕೆ ಹೊಂದಿಸಲಾಗಿದೆ.",
        "menu": (
            "ನಾನು ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ? ವಿಷಯ ಅಥವಾ ಸಂಖ್ಯೆಯನ್ನು ಕಳುಹಿಸಿ:\n"
            "1. ಲಭ್ಯವಿರುವ ಯೋಜನೆಗಳು\n"
            "2. ನನ್ನ ಅರ್ಹತೆ ಪರಿಶೀಲಿಸಿ\n"
            "3. ಬಾಕಿ ಇರುವ ದಾಖಲೆಗಳು\n"
            "4. ಅರ್ಜಿ ಸಲ್ಲಿಸುವ ವಿಧಾನ\n"
            "5. ನನ್ನ ಅರ್ಜಿಗಳ ಸ್ಥಿತಿ\n"
            "ಭಾಷೆ ಬದಲಾಯಿಸಲು 'ಕನ್ನಡ' / 'English' / 'हिंदी' / 'Change language' ಟೈಪ್ ಮಾಡಿ."
        ),
        "no_schemes": "ನಿಮ್ಮ ಪ್ರದೇಶಕ್ಕೆ ಪ್ರಸ್ತುತ ಯಾವುದೇ ಸಕ್ರಿಯ ಪರಿಶೀಲಿತ ಸರ್ಕಾರಿ ಯೋಜನೆಗಳು ಲಭ್ಯವಿಲ್ಲ.",
        "schemes_header": "ನಿಮ್ಮ ಪ್ರೊಫೈಲ್‌ಗೆ ಸೂಕ್ತವಾದ ಪರಿಶೀಲಿತ ಯೋಜನೆಗಳು ({count}):",
        "elig_header": "ಪ್ರಾಥಮಿಕ ಅರ್ಹತಾ ಸಾರಾಂಶ (ಅಧಿಕೃತ ಸರ್ಕಾರಿ ಅನುಮೋದನೆಯಲ್ಲ):",
        "docs_header": "{scheme} ದಾಖಲೆ ಸಿದ್ಧತೆ ({pct}% ಪೂರ್ಣ):",
        "docs_missing": "ಕಾಣೆಯಾದ/ತಿಳಿಯದ ದಾಖಲೆಗಳು: {docs}",
        "docs_all_ok": "ಅಗತ್ಯವಿರುವ ಎಲ್ಲಾ ದಾಖಲೆಗಳು ಲಭ್ಯವಿವೆ ಎಂದು ಗುರುತಿಸಲಾಗಿದೆ.",
        "plan_header": "{scheme} ಅರ್ಜಿ ಕ್ರಿಯಾ ಯೋಜನೆ (ಕೃಷಿಸೇತು ನೇರವಾಗಿ ಅರ್ಜಿ ಸಲ್ಲಿಸುವುದಿಲ್ಲ):",
        "apps_empty": "ನೀವು ಇನ್ನೂ ಯಾವುದೇ ಸ್ವಯಂ-ಘೋಷಿತ ಅರ್ಜಿ ದಾಖಲೆಗಳನ್ನು ಸೇರಿಸಿಲ್ಲ.",
        "apps_header": "ನಿಮ್ಮ ಅರ್ಜಿ ಟ್ರ್ಯಾಕಿಂಗ್ ದಾಖಲೆಗಳು (ಸ್ವಯಂ-ಘೋಷಿತ, ಸರ್ಕಾರಿ ದೃಢೀಕೃತವಲ್ಲ):",
        "fallback": (
            "ನಿಮ್ಮ ಪ್ರಶ್ನೆಯನ್ನು ಗುರುತಿಸಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ. "
            "ದಯವಿಟ್ಟು ಯೋಜನೆಗಳು, ಅರ್ಹತೆ, ದಾಖಲೆಗಳು, ಅರ್ಜಿ ವಿಧಾನ ಅಥವಾ ಅರ್ಜಿ ಸ್ಥಿತಿಯ ಬಗ್ಗೆ ಕೇಳಿ."
        ),
        "unlinked_whatsapp": (
            "ನಿಮ್ಮ ವಾಟ್ಸಾಪ್ ಸಂಖ್ಯೆ ಪರಿಶೀಲಿತ ಕೃಷಿಸೇತು ರೈತ ಪ್ರೊಫೈಲ್‌ಗೆ ಲಿಂಕ್ ಆಗಿಲ್ಲ. "
            "ದಯವಿಟ್ಟು ಕೃಷಿಸೇತು ಪೋರ್ಟಲ್‌ನಲ್ಲಿ ನೋಂದಾಯಿಸಿ ಅಥವಾ ಸಂಖ್ಯೆಯನ್ನು ಪರಿಶೀಲಿಸಿ."
        ),
        "unsupported_media": "ಕ್ಷಮಿಸಿ, ಪ್ರಸ್ತುತ ಪಠ್ಯ ಸಂದೇಶಗಳನ್ನು ಮಾತ್ರ ಬೆಂಬಲಿಸಲಾಗುತ್ತದೆ. ದಯವಿಟ್ಟು ಪಠ್ಯ ಸಂದೇಶ ಕಳುಹಿಸಿ.",
    },
    "hi": {
        "lang_set": "भाषा हिंदी चुनी गई है।",
        "menu": (
            "मैं आपकी कैसे मदद कर सकता हूँ? विषय या नंबर भेजें:\n"
            "1. उपलब्ध योजनाएं देखें\n"
            "2. मेरी पात्रता जांचें\n"
            "3. आवश्यक दस्तावेज़ देखें\n"
            "4. आवेदन कैसे करें\n"
            "5. मेरे आवेदन की स्थिति\n"
            "भाषा बदलने के लिए 'Change language' लिखें।"
        ),
        "no_schemes": "आपके क्षेत्र के लिए वर्तमान में कोई सक्रिय सत्यापित सरकारी योजना उपलब्ध नहीं है।",
        "schemes_header": "आपकी प्रोफ़ाइल के लिए सक्रिय सत्यापित योजनाएं ({count}):",
        "elig_header": "प्रारंभिक पात्रता सारांश (आधिकारिक सरकारी स्वीकृति नहीं):",
        "docs_header": "{scheme} के लिए दस्तावेज़ तैयारी ({pct}% तैयार):",
        "docs_missing": "अनुपलब्ध/अज्ञात दस्तावेज़: {docs}",
        "docs_all_ok": "सभी आवश्यक दस्तावेज़ उपलब्ध चिह्नित हैं।",
        "plan_header": "{scheme} के लिए आवेदन कार्य योजना (कृषिसेतु सीधे आवेदन जमा नहीं करता):",
        "apps_empty": "आपके पास अभी कोई स्व-रिपोर्टेड आवेदन ट्रैकिंग रिकॉर्ड नहीं है।",
        "apps_header": "आपके आवेदन ट्रैकिंग रिकॉर्ड (स्व-रिपोर्टेड, सरकारी पुष्टि नहीं):",
        "fallback": (
            "मैं आपका प्रश्न समझ नहीं सका। "
            "कृपया योजनाओं, पात्रता, दस्तावेज़ों, आवेदन प्रक्रिया या आवेदन स्थिति के बारे में पूछें।"
        ),
        "unlinked_whatsapp": (
            "आपका व्हाट्सएप नंबर किसी सत्यापित कृषिसेतु किसान प्रोफ़ाइल से जुड़ा नहीं है। "
            "कृपया कृषिसेतु पोर्टल पर पंजीकरण या नंबर सत्यापित करें।"
        ),
        "unsupported_media": "क्षमा करें, अभी केवल टेक्स्ट संदेश समर्थित हैं। कृपया टेक्स्ट संदेश भेजें।",
    },
}


def get_localized_text(lang: str, key: str, **params: Any) -> str:
    resolved = lang if lang in SUPPORTED_CONVERSATION_LANGUAGES else "en"
    template = TEXTS[resolved].get(key) or TEXTS["en"][key]
    return template.format(**params) if params else template


def get_or_create_conversation_session(
    db: Session,
    channel: str,
    farmer_id: int | None,
    external_contact: str | None = None,
) -> ConversationSession:
    if farmer_id is not None:
        session = db.scalar(
            select(ConversationSession).where(
                ConversationSession.channel == channel,
                ConversationSession.farmer_id == farmer_id,
            )
        )
    else:
        session = db.scalar(
            select(ConversationSession).where(
                ConversationSession.channel == channel,
                ConversationSession.external_contact == external_contact,
                ConversationSession.farmer_id.is_(None),
            )
        )
    if session is not None:
        return session

    session = ConversationSession(
        channel=channel,
        farmer_id=farmer_id,
        external_contact=external_contact,
        preferred_language="en",
        language_selected=False,
        conversation_state={},
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def set_session_language(
    db: Session,
    session: ConversationSession,
    language_code: str,
) -> ConversationSession:
    lang = language_code.strip().lower()
    if lang not in SUPPORTED_CONVERSATION_LANGUAGES:
        raise ValueError(f"Unsupported language: {language_code!r}. Allowed: en, kn, hi.")
    session.preferred_language = lang
    session.language_selected = True
    session.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(session)
    return session


def _classify_intent_with_ai(message_text: str) -> str | None:
    api_key = os.getenv("KRISHISETU_AI_API_KEY", "").strip()
    if not api_key:
        return None
    base_url = os.getenv("KRISHISETU_AI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
    model_name = os.getenv("KRISHISETU_AI_MODEL", "gpt-4o-mini").strip()
    timeout_s = float(os.getenv("KRISHISETU_AI_TIMEOUT_SECONDS", "10"))

    body = json.dumps(
        {
            "model": model_name,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Classify the farmer's message into exactly one intent from: "
                        "greeting, scheme_discovery, eligibility_check, document_readiness, "
                        "application_assistance, application_tracking, help, change_language, unknown. "
                        'Return JSON: {"intent": "<intent>"}.'
                    ),
                },
                {"role": "user", "content": message_text[:500]},
            ],
        }
    ).encode("utf-8")
    req = Request(
        f"{base_url}/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=timeout_s) as resp:
            envelope = json.loads(resp.read().decode("utf-8", errors="replace"))
        content = envelope["choices"][0]["message"]["content"]
        parsed = json.loads(content) if isinstance(content, str) else content
        intent = str(parsed.get("intent") or "").strip().lower()
        return intent if intent in ALLOWED_INTENTS else None
    except (HTTPError, URLError, OSError, KeyError, IndexError, TypeError, json.JSONDecodeError):
        return None


def detect_intent(message_text: str, language_selected: bool = True) -> str:
    cleaned = message_text.strip().lower()
    if any(phrase in cleaned for phrase in CHANGE_LANGUAGE_PHRASES):
        return "change_language"

    if cleaned in {"help", "commands", "menu", "ಸಹಾಯ", "ಮೆನು", "मदद", "मेनू"}:
        return "help"

    if cleaned in {"hi", "hello", "hey", "namaskara", "namaste", "ನಮಸ್ಕಾರ", "नमस्ते"}:
        return "greeting"

    if language_selected:
        if cleaned == "1":
            return "scheme_discovery"
        if cleaned == "2":
            return "eligibility_check"
        if cleaned == "3":
            return "document_readiness"
        if cleaned == "4":
            return "application_assistance"
        if cleaned == "5":
            return "application_tracking"

    if any(
        kw in cleaned
        for kw in ("track", "status", "approved", "application status", "ಅರ್ಜಿ ಸ್ಥಿತಿ", "स्थिति", "आवेदन की स्थिति")
    ):
        return "application_tracking"

    if any(
        kw in cleaned
        for kw in ("how do i apply", "help me apply", "what should i do next", "action plan", "apply", "ಅರ್ಜಿ ಸಲ್ಲಿಸ", "आवेदन कैसे")
    ):
        return "application_assistance"

    if any(
        kw in cleaned
        for kw in ("document", "documents", "missing doc", "ದಾಖಲೆ", "दस्तावेज़", "दस्तावेज")
    ):
        return "document_readiness"

    if any(
        kw in cleaned
        for kw in ("eligible", "eligibility", "can i apply", "ಅರ್ಹತೆ", "पात्रता", "पात्र")
    ):
        return "eligibility_check"

    if any(
        kw in cleaned
        for kw in ("scheme", "schemes", "yojana", "ಯೋಜನೆ", "योजना")
    ):
        return "scheme_discovery"

    ai_intent = _classify_intent_with_ai(message_text)
    if ai_intent:
        return ai_intent
    return "unknown"


def _select_target_scheme(db: Session, farmer: Farmer, session: ConversationSession):
    schemes = list_schemes(
        db=db,
        state=farmer.state,
        district=farmer.district,
        include_expired=False,
        include_unconfirmed=False,
        include_synthetic=False,
    )
    if not schemes:
        return None, []
    selected_id = (session.conversation_state or {}).get("selected_scheme_id")
    if selected_id:
        for s in schemes:
            if s.id == selected_id:
                return s, schemes
    return schemes[0], schemes


def _build_grounded_reply(
    db: Session,
    farmer: Farmer,
    session: ConversationSession,
    intent: str,
) -> tuple[str, dict[str, Any]]:
    lang = session.preferred_language
    meta: dict[str, Any] = {"grounded": True}

    if intent in {"greeting", "help"}:
        return get_localized_text(lang, "menu"), meta

    if intent == "scheme_discovery":
        matching = run_farmer_matching(db, farmer.id, persist=False)
        results = matching["results"]
        if not results:
            return get_localized_text(lang, "no_schemes"), meta
        lines = [get_localized_text(lang, "schemes_header", count=len(results))]
        for idx, item in enumerate(results[:5], start=1):
            url = item.get("application_url") or item.get("official_source_url") or ""
            lines.append(
                f"{idx}. {item['scheme_name']} ({item['operational_status']}, {item['eligibility_outcome']})"
                + (f" — {url}" if url else "")
            )
        meta["scheme_ids"] = [r["scheme_id"] for r in results[:5]]
        return "\n".join(lines), meta

    if intent == "eligibility_check":
        matching = run_farmer_matching(db, farmer.id, persist=False)
        results = matching["results"]
        if not results:
            return get_localized_text(lang, "no_schemes"), meta
        lines = [get_localized_text(lang, "elig_header")]
        for item in results[:5]:
            missing = [m["field"] for m in item.get("missing_farmer_information", [])]
            line = f"- {item['scheme_name']}: {item['eligibility_outcome']}. {item['explanation']}"
            if missing:
                line += f" Missing info: {', '.join(missing)}."
            lines.append(line)
        meta["outcomes"] = {r["scheme_id"]: r["eligibility_outcome"] for r in results[:5]}
        return "\n".join(lines), meta

    if intent == "document_readiness":
        target_scheme, _ = _select_target_scheme(db, farmer, session)
        if target_scheme is None:
            return get_localized_text(lang, "no_schemes"), meta
        readiness = calculate_scheme_document_readiness(db, farmer.id, target_scheme.id)
        pct = readiness.get("readiness_percentage", 0)
        missing_docs = [
            d.get("category_name") or d.get("document_type")
            for d in (readiness.get("missing_documents", []) + readiness.get("unknown_documents", []))
        ]
        lines = [get_localized_text(lang, "docs_header", scheme=target_scheme.name, pct=pct)]
        if missing_docs:
            lines.append(get_localized_text(lang, "docs_missing", docs=", ".join(missing_docs)))
        else:
            lines.append(get_localized_text(lang, "docs_all_ok"))
        meta["scheme_id"] = target_scheme.id
        return "\n".join(lines), meta

    if intent == "application_assistance":
        target_scheme, _ = _select_target_scheme(db, farmer, session)
        if target_scheme is None:
            return get_localized_text(lang, "no_schemes"), meta
        plan = generate_application_action_plan(db, farmer.id, target_scheme.id)
        lines = [get_localized_text(lang, "plan_header", scheme=target_scheme.name)]
        for step in plan["steps"]:
            lines.append(
                f"{step['step_number']}. [{step['completion_status']}] {step['title']}: {step['description']}"
            )
        meta["scheme_id"] = target_scheme.id
        return "\n".join(lines), meta

    if intent == "application_tracking":
        apps = list_farmer_applications(db, farmer.id)
        if not apps:
            return get_localized_text(lang, "apps_empty"), meta
        lines = [get_localized_text(lang, "apps_header")]
        for app_rec in apps[:5]:
            s_name = app_rec.scheme.name if app_rec.scheme else f"Scheme #{app_rec.scheme_id}"
            lines.append(
                f"- {s_name} ({app_rec.application_number}): {app_rec.status} [source: {app_rec.status_source}]"
            )
        meta["application_ids"] = [a.id for a in apps[:5]]
        return "\n".join(lines), meta

    return get_localized_text(lang, "fallback"), meta


def handle_incoming_message(
    db: Session,
    channel: str,
    farmer: Farmer | None,
    message_text: str,
    external_contact: str | None = None,
    external_message_id: str | None = None,
) -> dict[str, Any]:
    if external_message_id:
        existing_msg = db.scalar(
            select(ConversationMessage).where(
                ConversationMessage.external_message_id == external_message_id
            )
        )
        if existing_msg is not None:
            return {
                "duplicate": True,
                "session_id": existing_msg.session_id,
                "intent": existing_msg.intent,
                "reply_text": "",
            }

    if farmer is None or farmer.is_synthetic:
        reply = get_localized_text("en", "unlinked_whatsapp")
        return {
            "duplicate": False,
            "session_id": None,
            "intent": "unlinked_contact",
            "preferred_language": "en",
            "reply_text": reply,
        }

    session = get_or_create_conversation_session(
        db=db,
        channel=channel,
        farmer_id=farmer.id,
        external_contact=external_contact,
    )

    cleaned = message_text.strip()
    lower_cleaned = cleaned.lower()

    user_msg = ConversationMessage(
        session_id=session.id,
        sender_role="farmer",
        message_text=cleaned,
        external_message_id=external_message_id,
        metadata_json={"channel": channel},
    )
    try:
        with db.begin_nested():
            db.add(user_msg)
            db.flush()
    except IntegrityError:
        return {
            "duplicate": True,
            "session_id": session.id,
            "intent": None,
            "reply_text": "",
        }

    if lower_cleaned in LANGUAGE_TOKENS and (not session.language_selected or lower_cleaned in {"english", "ಕನ್ನಡ", "हिंदी", "हिन्दी"}):
        chosen_lang = LANGUAGE_TOKENS[lower_cleaned]
        set_session_language(db, session, chosen_lang)
        intent = "language_selected"
        reply_text = f"{get_localized_text(chosen_lang, 'lang_set')}\n\n{get_localized_text(chosen_lang, 'menu')}"
        meta: dict[str, Any] = {"language": chosen_lang}
    elif not session.language_selected:
        intent = "language_prompt"
        reply_text = LANGUAGE_SELECT_PROMPT
        meta = {"awaiting_language": True}
    else:
        intent = detect_intent(cleaned, language_selected=True)
        if intent == "change_language":
            session.language_selected = False
            reply_text = LANGUAGE_SELECT_PROMPT
            meta = {"awaiting_language": True}
        else:
            reply_text, meta = _build_grounded_reply(db, farmer, session, intent)

    user_msg.intent = intent
    assistant_msg = ConversationMessage(
        session_id=session.id,
        sender_role="assistant",
        message_text=reply_text,
        intent=intent,
        metadata_json=meta,
    )
    session.updated_at = datetime.now(timezone.utc)
    db.add(assistant_msg)
    db.commit()

    return {
        "duplicate": False,
        "session_id": session.id,
        "intent": intent,
        "preferred_language": session.preferred_language,
        "language_selected": session.language_selected,
        "reply_text": reply_text,
        "metadata": meta,
    }


def get_portal_conversation_history(
    db: Session,
    farmer_id: int,
    limit: int = 50,
) -> dict[str, Any]:
    session = get_or_create_conversation_session(
        db=db, channel="portal", farmer_id=farmer_id
    )
    msgs = list(
        db.scalars(
            select(ConversationMessage)
            .where(ConversationMessage.session_id == session.id)
            .order_by(ConversationMessage.id.asc())
            .limit(limit)
        ).all()
    )
    return {
        "session_id": session.id,
        "channel": session.channel,
        "preferred_language": session.preferred_language,
        "language_selected": session.language_selected,
        "messages": [
            {
                "id": m.id,
                "sender_role": m.sender_role,
                "message_text": m.message_text,
                "intent": m.intent,
                "created_at": m.created_at,
            }
            for m in msgs
        ],
    }


def clear_portal_conversation(
    db: Session,
    farmer_id: int,
) -> dict[str, Any]:
    session = get_or_create_conversation_session(
        db=db, channel="portal", farmer_id=farmer_id
    )
    deleted_result = db.execute(
        delete(ConversationMessage).where(ConversationMessage.session_id == session.id)
    )
    deleted_count = int(getattr(deleted_result, "rowcount", 0) or 0)
    session.conversation_state = {}
    session.last_message_at = _utcnow()
    db.commit()
    db.refresh(session)
    return {
        "session_id": session.id,
        "channel": session.channel,
        "preferred_language": session.preferred_language,
        "language_selected": session.language_selected,
        "deleted_messages": deleted_count,
    }

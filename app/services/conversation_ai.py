"""Grounded Groq responses for the existing farmer conversation session."""
import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ConversationMessage, ConversationSession, Farmer, FarmerCropRecord, Scheme
from app.services.groq_provider import GroqProviderError, call_groq_chat, get_groq_config

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTIONS = {
    "en": "You are KrishiSetu, a concise farmer assistance agent. Reply in natural Indian English. Use only the supplied KrishiSetu context for farmer-specific and official scheme facts. Never invent scheme details, amounts, deadlines, records, or approvals. Treat eligibility as a deterministic preliminary assessment, not government approval. Say when information is absent or unverified. Ask one short clarifying question if the scheme is unclear. Keep the answer short and suitable for speech.",
    "kn": "ನೀವು ಕೃಷಿಸೇತು ರೈತ ಸಹಾಯಕರಾಗಿದ್ದೀರಿ. ಸರಳ, ಸಹಜ ಕನ್ನಡದಲ್ಲಿ ಮತ್ತು ಕನ್ನಡ ಲಿಪಿಯಲ್ಲಿ ಸಂಕ್ಷಿಪ್ತವಾಗಿ ಉತ್ತರಿಸಿ. ರೈತ ಅಥವಾ ಸರ್ಕಾರಿ ಯೋಜನೆಗಳ ಮಾಹಿತಿಗೆ ಇಲ್ಲಿ ನೀಡಿರುವ ಕೃಷಿಸೇತು ದಾಖಲೆಯನ್ನು ಮಾತ್ರ ಬಳಸಿ. ಯೋಜನೆ, ಮೊತ್ತ, ಕೊನೆಯ ದಿನಾಂಕ, ದಾಖಲೆ ಅಥವಾ ಅನುಮೋದನೆಯನ್ನು ಕಲ್ಪಿಸಬೇಡಿ. ಅರ್ಹತಾ ಫಲಿತಾಂಶವು ಪ್ರಾಥಮಿಕ ಪರಿಶೀಲನೆ ಮಾತ್ರ, ಸರ್ಕಾರಿ ಅನುಮೋದನೆ ಅಲ್ಲ. ಮಾಹಿತಿ ಇಲ್ಲದಿದ್ದರೆ ಅಥವಾ ದೃಢೀಕರಿಸದಿದ್ದರೆ ಸ್ಪಷ್ಟವಾಗಿ ತಿಳಿಸಿ. ಯೋಜನೆ ಸ್ಪಷ್ಟವಿಲ್ಲದಿದ್ದರೆ ಒಂದು ಚಿಕ್ಕ ಪ್ರಶ್ನೆ ಕೇಳಿ. ಉತ್ತರವನ್ನು ಮಾತಿನಲ್ಲಿ ಹೇಳಲು ಅನುಕೂಲವಾಗುವಂತೆ ಚಿಕ್ಕದಾಗಿಡಿ.",
    "hi": "आप कृषिसेतु के किसान सहायता एजेंट हैं। सरल, स्वाभाविक हिंदी और देवनागरी में संक्षिप्त उत्तर दें। किसान या सरकारी योजना से जुड़े तथ्यों के लिए केवल दिए गए कृषिसेतु संदर्भ का उपयोग करें। योजना, राशि, समय सीमा, दस्तावेज़ या स्वीकृति न गढ़ें। पात्रता का परिणाम केवल प्रारंभिक जांच है, सरकारी स्वीकृति नहीं। जानकारी उपलब्ध या सत्यापित न हो तो साफ बताएं। योजना स्पष्ट न हो तो एक छोटा प्रश्न पूछें। उत्तर बोलकर सुनाने योग्य और छोटा रखें।",
}

def _is_any(text: str, *terms: str) -> bool:
    lowered = text.casefold()
    return any(term.casefold() in lowered for term in terms)


def _available_schemes(db: Session, farmer: Farmer) -> list[Scheme]:
    from app.services.scheme_discovery import list_schemes

    schemes = list_schemes(
        db, state=farmer.state, district=farmer.district,
        include_expired=False, include_unconfirmed=False, include_synthetic=False,
    )
    return [
        s for s in schemes
        if s.is_active and s.operational_status == "active" and s.last_verified_at is not None
    ]


def _scheme_context(scheme: Scheme) -> dict[str, Any]:
    return {
        "id": scheme.id,
        "name": scheme.name,
        "code": scheme.scheme_code,
        "description": scheme.description,
        "benefits": scheme.benefits,
        "eligibility_summary": scheme.eligibility_summary,
        "required_documents": scheme.required_documents,
        "operational_status": scheme.operational_status,
        "last_verified_at": scheme.last_verified_at.isoformat() if scheme.last_verified_at else None,
        "official_source_url": scheme.official_source_url,
        "application_url": scheme.application_url,
    }


def _history(db: Session, session: ConversationSession) -> list[dict[str, Any]]:
    rows = list(db.scalars(
        select(ConversationMessage)
        .where(ConversationMessage.session_id == session.id)
        .order_by(ConversationMessage.id.desc())
        .limit(11)
    ).all())
    rows.reverse()
    # The current user message is already flushed; omit it because it is added below.
    rows = rows[:-1] if rows and rows[-1].sender_role == "farmer" else rows
    return [
        {"role": "user" if row.sender_role == "farmer" else "model", "parts": [{"text": row.message_text[:1200]}]}
        for row in rows[-8:]
    ]


def _compact_profile(farmer: Farmer) -> dict[str, Any]:
    return {
        "state": farmer.state,
        "district": farmer.district,
        "landholding_acres": farmer.landholding_acres,
        "irrigation_type": farmer.irrigation_type,
        "land_ownership_verified": farmer.land_ownership_verified,
        "fruits_registered": farmer.fruits_id_registered,
        "primary_crop": farmer.primary_crop,
        "secondary_crops": farmer.secondary_crops,
        "cultivation_role": farmer.cultivation_role,
    }


def _build_context(db: Session, farmer: Farmer, session: ConversationSession, question: str) -> dict[str, Any]:
    q = question.casefold()
    context: dict[str, Any] = {}
    schemes = _available_schemes(db, farmer)
    selected_id = (session.conversation_state or {}).get("selected_scheme_id")
    mentioned = next(
        (
            s
            for s in schemes
            if s.name.casefold() in q
            or (s.scheme_code and s.scheme_code.casefold() in q)
            or any(tok in q for tok in s.name.casefold().replace("(", " ").replace(")", " ").split() if len(tok) >= 4)
        ),
        None,
    )
    if mentioned:
        selected_id = mentioned.id
        session.conversation_state = {**(session.conversation_state or {}), "selected_scheme_id": mentioned.id}
    selected = next((s for s in schemes if s.id == selected_id), None)
    if not selected:
        # Resolve short follow-ups such as "am I eligible for it?" from recent turns.
        prior = " ".join(row["parts"][0]["text"] for row in _history(db, session)).casefold()
        selected = next(
            (
                s
                for s in schemes
                if s.name.casefold() in prior or (s.scheme_code and s.scheme_code.casefold() in prior)
            ),
            None,
        )

    asks_schemes = _is_any(
        q,
        "scheme", "yojana", "benefit", "subsidy", "loan", "credit", "kcc", "pmfme", "raitha", "krishi",
        "ಯೋಜನೆ", "ಯೋಜನೆಗಳು", "ಯಾವ", "ಸೌಲಭ್ಯ", "ಸಹಾಯ", "ಸಬ್ಸಿಡಿ", "ಸಾಲ", "ಬೆಳೆ ವಿಮೆ",
        "which scheme", "what scheme", "कौन", "योजना", "सब्सिडी", "ऋण", "कर्ज", "सहायता", "मदद", "लाभ", "क्रेडिट",
    )
    asks_eligibility = _is_any(q, "eligible", "eligib", "qualify", "ಅರ್ಹ", "ಪಾತ್ರ", "ಬರುತ್ತ", "ಸಿಗುತ್ತ", "पात्र", "योग्य", "अर्ह", "मिल सकता", "मिलेगा")
    asks_documents = _is_any(q, "document", "paper", "aadhaar", "rtc", "passbook", "ದಾಖಲೆ", "ಕಾಗದ", "ಆಧಾರ್", "दस्तावेज", "कागज", "आधार")
    asks_application = _is_any(q, "application", "apply", "process", "how to", "ಅರ್ಜಿ", "ಹೇಗೆ", "ವಿಧಾನ", "आवेदन", "कैसे", "प्रक्रिया")
    asks_status = _is_any(q, "status", "track", "progress", "ಸ್ಥಿತಿ", "ಸ್ಥಾನ", "स्थिति", "ट्रैक")
    asks_profile = _is_any(q, "my profile", "my land", "my crop", "my details", "ನನ್ನ ವಿವರ", "ನನ್ನ ಜಮೀನು", "ನನ್ನ ಪ್ರೊಫೈಲ್", "मेरी जानकारी", "मेरी जमीन", "मेरी फसल", "मेरी प्रोफ़ाइल")
    asks_crop = _is_any(q, "crop", "farm", "agri", "ಕೃಷಿ", "ಬೆಳೆ", "ಬೆಳೆಗಳು", "ರೈತ", "फसल", "खेती", "किसान", "कृषि", "fruits", "kdca")

    context["farmer_profile"] = _compact_profile(farmer)
    if asks_schemes or mentioned is not None or not (asks_status or asks_documents or asks_application):
        context["verified_active_schemes"] = [_scheme_context(s) for s in schemes[:10]]
        context["scheme_list_truncated"] = len(schemes) > 10
    if selected:
        context["selected_scheme"] = _scheme_context(selected)
    if asks_eligibility:
        # Use the existing, deterministic engine; Groq only explains its output.
        from app.services.farmer_matching import get_scheme_match_detail, run_farmer_matching
        try:
            matches = ([get_scheme_match_detail(db, farmer.id, selected.id)] if selected
                       else run_farmer_matching(db, farmer.id, persist=False).get("results", [])[:8])
            context["deterministic_eligibility"] = [
                {k: item.get(k) for k in (
                    "scheme_id", "scheme_name", "eligibility_outcome", "explanation",
                    "matched_criteria", "unmet_criteria", "unknown_criteria",
                    "missing_farmer_information", "status_warning", "official_approval_disclaimer",
                )}
                for item in matches
            ]
        except (LookupError, ValueError) as exc:
            context["eligibility_unavailable"] = str(exc)
    if asks_documents and selected:
        from app.services.document_readiness import calculate_scheme_document_readiness
        context["document_readiness"] = calculate_scheme_document_readiness(db, farmer.id, selected.id)
    elif asks_documents:
        context["document_readiness"] = "A specific scheme is needed to retrieve its document readiness."
    if asks_status:
        from app.services.application_service import list_farmer_applications
        context["applications"] = [
            {"scheme_name": a.scheme.name if a.scheme else None, "status": a.status,
             "status_source": a.status_source, "application_date": a.application_date.isoformat() if a.application_date else None,
             "official_portal_url": a.official_portal_url}
            for a in list_farmer_applications(db, farmer.id)[:10]
        ]
    if asks_application and selected:
        from app.services.action_plan import generate_application_action_plan
        context["application_steps"] = generate_application_action_plan(db, farmer.id, selected.id)
    if asks_crop:
        crops = db.scalars(select(FarmerCropRecord).where(FarmerCropRecord.farmer_id == farmer.id).limit(12)).all()
        context["crop_records"] = [
            {"crop_year": c.crop_year, "season": c.season, "crop_name": c.crop_name,
             "cultivated_area_acres": c.cultivated_area_acres, "irrigation_type": c.irrigation_type,
             "data_is_synthetic": bool(farmer.is_synthetic)} for c in crops
        ]
        context["ml_predictions"] = "No trained ML model or inference pipeline is present in the project."
    return context


def generate_grounded_response(
    db: Session,
    farmer: Farmer,
    session: ConversationSession,
    user_text: str,
) -> tuple[str, dict[str, Any]] | None:
    config = get_groq_config()
    if not config.api_key:
        return None
    language = session.preferred_language if session.preferred_language in SYSTEM_INSTRUCTIONS else "en"
    try:
        context = _build_context(db, farmer, session, user_text)
        history = _history(db, session)
        # Keep the context bounded and mark its origin; never forward raw datasets.
        user_payload = json.dumps({"question": user_text[:1000], "retrieved_context": context}, ensure_ascii=False, default=str)
        history.append({"role": "user", "parts": [{"text": user_payload}]})
        answer = call_groq_chat(config, SYSTEM_INSTRUCTIONS[language], history)
        return answer, {"grounded": True, "response_model": config.model, "context_sources": sorted(context)}
    except GroqProviderError as exc:
        logger.warning("Groq conversation generation unavailable (%s). Using deterministic fallback.", type(exc).__name__)
        return None
    except Exception as exc:
        logger.warning("Conversation context retrieval failed (%s). Using deterministic fallback.", type(exc).__name__)
        return None

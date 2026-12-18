"""Context retrieval layer for KrishiSetu conversational agent.
Retrieves relevant information from KrishiSetu services before sending to Gemini.
"""
from typing import Any

from sqlalchemy.orm import Session

from app.models import Farmer, Scheme
from app.services.scheme_discovery import list_schemes, discover_schemes_for_farmer, get_scheme_by_id
from app.services.farmer_matching import run_farmer_matching
from app.services.eligibility_engine import evaluate_eligibility
from app.services.document_readiness import calculate_scheme_document_readiness
from app.services.application_service import list_farmer_applications
from app.rules.scheme_rules import get_scheme_rule_set, InvalidSchemeRuleError


def get_farmer_profile_context(farmer: Farmer) -> dict[str, Any]:
    """Extract relevant farmer profile information for context."""
    return {
        "farmer_id": farmer.id,
        "farmer_code": farmer.farmer_code,
        "full_name": farmer.full_name,
        "age_years": farmer.age_years,
        "gender": farmer.gender,
        "state": farmer.state,
        "district": farmer.district,
        "taluk": farmer.taluk,
        "village": farmer.village,
        "landholding_acres": farmer.landholding_acres,
        "cultivation_role": farmer.cultivation_role,
        "irrigation_type": farmer.irrigation_type,
        "primary_crop": farmer.primary_crop,
        "secondary_crops": farmer.secondary_crops,
        "farming_activity": farmer.farming_activity,
        "social_category": farmer.social_category,
        "annual_income_inr": farmer.annual_income_inr,
        "annual_income_range": farmer.annual_income_range,
        "food_processing_activity": farmer.food_processing_activity,
        "business_intent": farmer.business_intent,
        "plant_machinery_investment_inr": farmer.plant_machinery_investment_inr,
        "annual_turnover_inr": farmer.annual_turnover_inr,
        "odop_aligned": farmer.odop_aligned,
        "fruits_id_registered": farmer.fruits_id_registered,
        "fruits_id_number": farmer.fruits_id_number,
        "kdca_id": farmer.kdca_id,
        "land_ownership_verified": farmer.land_ownership_verified,
        "verification_source": farmer.verification_source,
        "preferred_language": farmer.preferred_language if hasattr(farmer, 'preferred_language') else None,
    }


def get_scheme_discovery_context(db: Session, farmer: Farmer) -> dict[str, Any]:
    """Retrieve relevant active schemes for the farmer's location."""
    try:
        schemes = list_schemes(
            db=db,
            state=farmer.state,
            district=farmer.district,
            include_expired=False,
            include_unconfirmed=True,
            include_synthetic=False,
        )
        return {
            "schemes": [
                {
                    "id": s.id,
                    "scheme_code": s.scheme_code,
                    "name": s.name,
                    "category": s.category,
                    "description": s.description,
                    "benefits": s.benefits,
                    "operational_status": s.operational_status,
                    "application_url": s.application_url,
                    "official_source_url": s.official_source_url,
                    "is_synthetic": s.is_synthetic,
                    "applicable_districts": s.applicable_districts,
                }
                for s in schemes
            ],
            "total_count": len(schemes),
        }
    except Exception as e:
        return {"schemes": [], "total_count": 0, "error": str(e)}


def get_eligibility_context(db: Session, farmer: Farmer) -> dict[str, Any]:
    """Retrieve eligibility assessment results using the deterministic engine."""
    try:
        matching = run_farmer_matching(db, farmer.id, persist=False)
        results = matching.get("results", [])
        
        eligibility_results = []
        for item in results:
            eligibility_results.append({
                "scheme_id": item.get("scheme_id"),
                "scheme_name": item.get("scheme_name"),
                "scheme_code": item.get("scheme_code"),
                "eligibility_outcome": item.get("eligibility_outcome"),
                "match_category": item.get("match_category"),
                "rule_version": item.get("rule_version"),
                "explanation": item.get("explanation"),
                "matched_criteria": item.get("matched_criteria", []),
                "unmet_criteria": item.get("unmet_criteria", []),
                "unknown_criteria": item.get("missing_farmer_information", []),
                "status_warning": item.get("status_warning"),
            })
        
        return {
            "eligibility_results": eligibility_results,
            "total_assessed": len(eligibility_results),
        }
    except Exception as e:
        return {"eligibility_results": [], "total_assessed": 0, "error": str(e)}


def get_document_readiness_context(db: Session, farmer: Farmer, scheme_id: int | None = None) -> dict[str, Any]:
    """Retrieve document readiness for a specific scheme or all relevant schemes."""
    try:
        if scheme_id:
            scheme = get_scheme_by_id(db, scheme_id)
            readiness = calculate_scheme_document_readiness(db, farmer.id, scheme.id)
            return {
                "scheme_id": scheme.id,
                "scheme_name": scheme.name,
                "readiness": readiness,
            }
        
        # If no specific scheme, get readiness for top matched schemes
        matching = run_farmer_matching(db, farmer.id, persist=False)
        results = matching.get("results", [])
        
        readiness_results = []
        for item in results[:3]:  # Top 3 schemes
            scheme_id = item.get("scheme_id")
            if scheme_id:
                scheme = get_scheme_by_id(db, scheme_id)
                readiness = calculate_scheme_document_readiness(db, farmer.id, scheme.id)
                readiness_results.append({
                    "scheme_id": scheme.id,
                    "scheme_name": scheme.name,
                    "readiness_percentage": readiness.get("readiness_percentage"),
                    "missing_documents": readiness.get("missing_documents", []),
                    "unknown_documents": readiness.get("unknown_documents", []),
                    "available_documents": readiness.get("available_documents", []),
                    "has_verified_requirements": readiness.get("has_verified_requirements"),
                    "unverified_warning": readiness.get("unverified_warning"),
                })
        
        return {"document_readiness": readiness_results}
    except Exception as e:
        return {"document_readiness": [], "error": str(e)}


def get_application_tracking_context(db: Session, farmer: Farmer) -> dict[str, Any]:
    """Retrieve farmer's application tracking records."""
    try:
        apps = list_farmer_applications(db, farmer.id)
        return {
            "applications": [
                {
                    "id": app.id,
                    "application_number": app.application_number,
                    "reference_number": app.reference_number,
                    "scheme_id": app.scheme_id,
                    "scheme_name": app.scheme.name if app.scheme else f"Scheme #{app.scheme_id}",
                    "scheme_code": app.scheme.scheme_code if app.scheme else None,
                    "status": app.status,
                    "status_source": app.status_source,
                    "requested_amount_inr": app.requested_amount_inr,
                    "application_date": app.application_date.isoformat() if app.application_date else None,
                    "submitted_at": app.submitted_at.isoformat() if app.submitted_at else None,
                    "official_portal_url": app.official_portal_url,
                    "farmer_notes": app.farmer_notes,
                }
                for app in apps
            ],
            "total_count": len(apps),
        }
    except Exception as e:
        return {"applications": [], "total_count": 0, "error": str(e)}


def get_dataset_ml_context(db: Session, farmer: Farmer, query: str) -> dict[str, Any]:
    """Retrieve relevant dataset/ML information based on farmer's question.
    
    Currently, only synthetic FRUITS/KDCA datasets exist. No trained ML models.
    This function provides access to the farmer's own data from these datasets.
    """
    context = {
        "fruits_data_available": False,
        "kdca_records": [],
        "ml_predictions": [],
        "note": "No trained ML models available. Only synthetic FRUITS/KDCA datasets for reference.",
    }
    
    # Check if farmer has FRUITS ID
    if farmer.fruits_id_number:
        context["fruits_data_available"] = True
        context["fruits_id"] = farmer.fruits_id_number
    
    # Get KDCA crop records for this farmer
    from app.models import FarmerCropRecord
    crops = db.query(FarmerCropRecord).filter(FarmerCropRecord.farmer_id == farmer.id).all()
    if crops:
        context["kdca_records"] = [
            {
                "kdca_record_id": c.kdca_record_id,
                "fruits_id": c.fruits_id,
                "survey_number": c.survey_number,
                "hissa_number": c.hissa_number,
                "crop_year": c.crop_year,
                "season": c.season,
                "crop_name": c.crop_name,
                "cultivated_area_acres": c.cultivated_area_acres,
                "irrigation_type": c.irrigation_type,
                "sowing_month": c.sowing_month,
                "cultivation_status": c.cultivation_status,
                "assessment_date": c.assessment_date.isoformat() if c.assessment_date else None,
            }
            for c in crops
        ]
    
    return context


def build_full_context(
    db: Session,
    farmer: Farmer,
    user_query: str,
    conversation_history: list[dict[str, str]],
    selected_scheme_id: int | None = None,
) -> dict[str, Any]:
    """Build complete context for Gemini from all relevant sources."""
    context = {
        "farmer_profile": get_farmer_profile_context(farmer),
        "scheme_discovery": get_scheme_discovery_context(db, farmer),
        "eligibility": get_eligibility_context(db, farmer),
        "document_readiness": get_document_readiness_context(db, farmer, selected_scheme_id),
        "application_tracking": get_application_tracking_context(db, farmer),
        "dataset_ml": get_dataset_ml_context(db, farmer, user_query),
        "conversation_history": conversation_history[-5:] if conversation_history else [],  # Last 5 turns
        "selected_scheme_id": selected_scheme_id,
        "current_query": user_query,
    }
    
    return context
```
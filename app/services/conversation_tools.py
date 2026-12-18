"""Tool definitions for Gemini function calling in KrishiSetu conversational agent.
These tools map to existing KrishiSetu backend services.
"""
from typing import Any

# Tool declarations for Gemini function calling
CONVERSATION_TOOLS = [
    {
        "name": "search_schemes",
        "description": "Search for active government schemes relevant to the farmer's location and profile. Returns verified schemes with eligibility status.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Optional scheme category filter (e.g., 'irrigation', 'insurance', 'credit', 'machinery')"
                },
                "include_unconfirmed": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include schemes with unconfirmed operational status"
                }
            },
            "required": []
        }
    },
    {
        "name": "get_farmer_profile",
        "description": "Get the authenticated farmer's complete profile information.",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "check_eligibility",
        "description": "Check the farmer's eligibility for specific schemes using the deterministic eligibility engine. Returns official eligibility outcomes with explanations.",
        "parameters": {
            "type": "object",
            "properties": {
                "scheme_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Optional list of specific scheme IDs to check. If omitted, checks all relevant schemes."
                }
            },
            "required": []
        }
    },
    {
        "name": "get_required_documents",
        "description": "Get document requirements and readiness status for a specific scheme.",
        "parameters": {
            "type": "object",
            "properties": {
                "scheme_id": {
                    "type": "integer",
                    "description": "The scheme ID to check document requirements for"
                }
            },
            "required": ["scheme_id"]
        }
    },
    {
        "name": "get_application_status",
        "description": "Get the farmer's application tracking records and current status.",
        "parameters": {
            "type": "object",
            "properties": {
                "scheme_id": {
                    "type": "integer",
                    "description": "Optional scheme ID to filter applications"
                }
            },
            "required": []
        }
    },
    {
        "name": "get_dataset_info",
        "description": "Retrieve relevant information from FRUITS/KDCA datasets or ML predictions for the farmer.",
        "parameters": {
            "type": "object",
            "properties": {
                "query_type": {
                    "type": "string",
                    "enum": ["fruits_profile", "kdca_crops", "crop_history", "land_details"],
                    "description": "Type of dataset information to retrieve"
                }
            },
            "required": ["query_type"]
        }
    },
    {
        "name": "select_scheme",
        "description": "Set the currently selected scheme for follow-up questions about eligibility, documents, or application.",
        "parameters": {
            "type": "object",
            "properties": {
                "scheme_id": {
                    "type": "integer",
                    "description": "The scheme ID to select for context"
                }
            },
            "required": ["scheme_id"]
        }
    }
]

TOOL_CONFIG = {
    "functionCallingConfig": {
        "mode": "AUTO",
        "allowedFunctionNames": [t["name"] for t in CONVERSATION_TOOLS]
    }
}


# Tool execution functions that map to actual backend services
class ToolExecutor:
    """Executes tool calls by invoking the appropriate backend services."""
    
    def __init__(self, db: Session, farmer: Farmer, session_state: dict[str, Any]):
        self.db = db
        self.farmer = farmer
        self.session_state = session_state
    
    def execute(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Execute a tool call and return the result."""
        try:
            if tool_name == "search_schemes":
                return self._search_schemes(args)
            elif tool_name == "get_farmer_profile":
                return self._get_farmer_profile(args)
            elif tool_name == "check_eligibility":
                return self._check_eligibility(args)
            elif tool_name == "get_required_documents":
                return self._get_required_documents(args)
            elif tool_name == "get_application_status":
                return self._get_application_status(args)
            elif tool_name == "get_dataset_info":
                return self._get_dataset_info(args)
            elif tool_name == "select_scheme":
                return self._select_scheme(args)
            else:
                return {"error": f"Unknown tool: {tool_name}"}
        except Exception as e:
            return {"error": f"Tool execution failed: {str(e)}"}
    
    def _search_schemes(self, args: dict[str, Any]) -> dict[str, Any]:
        from app.services.scheme_discovery import list_schemes
        category = args.get("category")
        include_unconfirmed = args.get("include_unconfirmed", True)
        
        schemes = list_schemes(
            db=self.db,
            state=self.farmer.state,
            district=self.farmer.district,
            category=category,
            include_expired=False,
            include_unconfirmed=include_unconfirmed,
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
                }
                for s in schemes
            ],
            "total_count": len(schemes),
        }
    
    def _get_farmer_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        from app.services.context_retrieval import get_farmer_profile_context
        return get_farmer_profile_context(self.farmer)
    
    def _check_eligibility(self, args: dict[str, Any]) -> dict[str, Any]:
        from app.services.farmer_matching import run_farmer_matching
        scheme_ids = args.get("scheme_ids")
        
        matching = run_farmer_matching(self.db, self.farmer.id, persist=False)
        results = matching.get("results", [])
        
        if scheme_ids:
            results = [r for r in results if r.get("scheme_id") in scheme_ids]
        
        return {
            "eligibility_results": [
                {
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
                }
                for item in results
            ],
            "total_assessed": len(results),
        }
    
    def _get_required_documents(self, args: dict[str, Any]) -> dict[str, Any]:
        from app.services.document_readiness import calculate_scheme_document_readiness
        from app.services.scheme_discovery import get_scheme_by_id
        
        scheme_id = args.get("scheme_id")
        if not scheme_id:
            return {"error": "scheme_id is required"}
        
        scheme = get_scheme_by_id(self.db, scheme_id)
        readiness = calculate_scheme_document_readiness(self.db, self.farmer.id, scheme.id)
        
        return {
            "scheme_id": scheme.id,
            "scheme_name": scheme.name,
            "readiness_percentage": readiness.get("readiness_percentage"),
            "required_documents": readiness.get("required_documents", []),
            "available_documents": readiness.get("available_documents", []),
            "missing_documents": readiness.get("missing_documents", []),
            "unknown_documents": readiness.get("unknown_documents", []),
            "not_applicable_documents": readiness.get("not_applicable_documents", []),
            "has_verified_requirements": readiness.get("has_verified_requirements"),
            "unverified_warning": readiness.get("unverified_warning"),
            "explanation": readiness.get("explanation"),
        }
    
    def _get_application_status(self, args: dict[str, Any]) -> dict[str, Any]:
        from app.services.application_service import list_farmer_applications
        scheme_id = args.get("scheme_id")
        
        apps = list_farmer_applications(self.db, self.farmer.id)
        if scheme_id:
            apps = [a for a in apps if a.scheme_id == scheme_id]
        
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
    
    def _get_dataset_info(self, args: dict[str, Any]) -> dict[str, Any]:
        from app.models import FarmerCropRecord
        query_type = args.get("query_type")
        
        result = {
            "query_type": query_type,
            "note": "Data from synthetic FRUITS/KDCA datasets. No trained ML models available.",
        }
        
        if query_type == "fruits_profile":
            result["fruits_id"] = self.farmer.fruits_id_number
            result["fruits_registered"] = self.farmer.fruits_id_registered
            result["profile_synced_at"] = self.farmer.last_dataset_sync_at.isoformat() if self.farmer.last_dataset_sync_at else None
        
        elif query_type in ["kdca_crops", "crop_history", "land_details"]:
            crops = self.db.query(FarmerCropRecord).filter(FarmerCropRecord.farmer_id == self.farmer.id).all()
            result["records"] = [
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
            result["total_records"] = len(crops)
        
        return result
    
    def _select_scheme(self, args: dict[str, Any]) -> dict[str, Any]:
        scheme_id = args.get("scheme_id")
        if not scheme_id:
            return {"error": "scheme_id is required"}
        
        from app.services.scheme_discovery import get_scheme_by_id
        scheme = get_scheme_by_id(self.db, scheme_id)
        
        self.session_state["selected_scheme_id"] = scheme_id
        
        return {
            "selected": True,
            "scheme_id": scheme.id,
            "scheme_name": scheme.name,
            "scheme_code": scheme.scheme_code,
        }


def get_tool_executor(db: Session, farmer: Farmer, session_state: dict[str, Any]) -> ToolExecutor:
    """Factory function to create a ToolExecutor instance."""
    return ToolExecutor(db, farmer, session_state)
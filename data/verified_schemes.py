from datetime import datetime, timezone

VERIFIED_AT = datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc)

VERIFIED_SCHEMES: list[dict] = [
    {
        "scheme_code": "PMFME",
        "name": "PM Formalisation of Micro Food Processing Enterprises (PMFME)",
        "department": "Ministry of Food Processing Industries (MoFPI)",
        "category": "Food Processing & Value Addition",
        "benefit_type": "Credit-Linked Capital Subsidy",
        "max_benefit_inr": 1000000,
        "benefits": {
            "individual_micro_unit_subsidy": "35% of eligible project cost up to INR 10,00,000 (minimum 10% beneficiary contribution)",
            "shg_seed_capital": "INR 40,000 per SHG member for working capital and small tools",
            "group_common_infrastructure": "35% credit-linked grant up to INR 3,00,00,000 for FPOs/SHGs/Cooperatives",
        },
        "description": (
            "Centrally Sponsored Scheme supporting formalisation and upgradation of micro food "
            "processing enterprises, FPOs, SHGs, and producer cooperatives with focus on One "
            "District One Product (ODOP). Initial implementation period was 2020-21 to 2025-26; "
            "extension beyond FY 2025-26 is currently unconfirmed."
        ),
        "eligibility_summary": (
            "Micro-enterprises with plant & machinery investment <= INR 1 crore and annual turnover "
            "<= INR 5 crore; individual applicants aged 18+ (one person per family); FPOs, SHGs, "
            "and producer cooperatives."
        ),
        "required_documents": [
            "Identity and address proof (Aadhaar, Voter ID, PAN, or Passport)",
            "Business registration proof (FSSAI, Udyam Registration, GSTIN if applicable, or local trade license)",
            "Detailed Project Report (DPR)",
            "Bank passbook copy, cancelled cheque, and bank statements (if operational)",
            "Land or premises ownership/lease proof",
            "Category certificate (SC/ST, if applicable)",
            "Group registration, bye-laws, and resolution (for FPO/SHG/Cooperative)",
        ],
        "application_url": "https://pmfme.mofpi.gov.in/pmfme/#/Home-Page",
        "official_source_url": "https://www.mofpi.gov.in",
        "operational_status": "unconfirmed",
        "state": "All India",
        "applicable_districts": [],
        "last_verified_at": VERIFIED_AT,
        "is_active": False,
        "is_synthetic": False,
    },
    {
        "scheme_code": "KCC",
        "name": "Kisan Credit Card (KCC)",
        "department": "Department of Agriculture & Farmers Welfare / Reserve Bank of India (RBI)",
        "category": "Agricultural Credit",
        "benefit_type": "Working Capital & Term Credit",
        "max_benefit_inr": 500000,
        "benefits": {
            "credit_limit": "Enhanced KCC crop and allied activity credit limit up to INR 5,00,000",
            "collateral_free_limit": "Collateral-free agricultural loan threshold up to INR 2,00,000",
            "interest_subvention": "Concessional 7% p.a. up to INR 3,00,000 under MISS, with 3% Prompt Repayment Incentive (effective 4% p.a.)",
        },
        "description": (
            "Institutional credit facility providing timely short-term crop loans, post-harvest "
            "working capital, and allied agriculture (animal husbandry, dairy, fisheries) credit "
            "through banks and digital portals."
        ),
        "eligibility_summary": (
            "Individual/joint owner cultivators, tenant farmers, oral lessees, sharecroppers, "
            "allied sector farmers (dairy, animal husbandry, fisheries), and SHGs/JLGs of farmers."
        ),
        "required_documents": [
            "Duly filled and signed KCC application form",
            "Identity proof (Aadhaar, Voter ID, PAN, Driving Licence, or Passport)",
            "Address proof (Aadhaar, utility bill, or Voter ID)",
            "Land holding / revenue records (RTC / Pahani / Khasra-Khatauni) certified by revenue authorities",
            "Recent passport-size photographs",
            "Hypothecation/security documents as per lender guidelines",
        ],
        "application_url": "https://www.jansamarth.in/",
        "official_source_url": "https://www.myscheme.gov.in/schemes/kcc",
        "operational_status": "active",
        "state": "All India",
        "applicable_districts": [],
        "last_verified_at": VERIFIED_AT,
        "is_active": True,
        "is_synthetic": False,
    },
    {
        "scheme_code": "KA-KRISHI-BHAGYA",
        "name": "Krishi Bhagya Scheme (Karnataka)",
        "department": "Department of Agriculture, Government of Karnataka",
        "category": "Irrigation & Water Conservation",
        "benefit_type": "Infrastructure Subsidy",
        "max_benefit_inr": 80000,
        "benefits": {
            "farm_pond_subsidy": "80% subsidy for General category (approx. INR 70,000) and 90% for SC/ST farmers (approx. INR 80,000) for Krishi Honda",
            "supporting_components": "Assistance for polythene lining, diesel/solar pump sets, micro-irrigation (drip/sprinkler), and protective fencing",
            "protected_cultivation": "Up to 50% subsidy for polyhouses and shade nets",
        },
        "description": (
            "Karnataka state rainwater harvesting and dryland farming resilience scheme supporting "
            "farm ponds (Krishi Honda), micro-irrigation, and protected cultivation through local "
            "Raitha Samparka Kendras (RSKs)."
        ),
        "eligibility_summary": (
            "Permanent resident farmers in Karnataka cultivating rain-fed agricultural land with "
            "legally owned land and mandatory FRUITS ID registration."
        ),
        "required_documents": [
            "Application form submitted via local Raitha Samparka Kendra (RSK)",
            "FRUITS ID / Farmer Identification Number (FID)",
            "Land ownership records (RTC / Pahani)",
            "Aadhaar card",
            "Caste certificate (for SC/ST higher subsidy tier, if applicable)",
            "Income certificate",
            "Aadhaar-linked bank account passbook",
            "Passport-size photographs",
        ],
        "application_url": "https://raitamitra.karnataka.gov.in",
        "official_source_url": "https://raitamitra.karnataka.gov.in",
        "operational_status": "active",
        "state": "Karnataka",
        "applicable_districts": [],
        "last_verified_at": VERIFIED_AT,
        "is_active": True,
        "is_synthetic": False,
    },
]

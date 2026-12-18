import base64
from datetime import datetime, timezone
import json
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    EligibilityAssessment,
    Farmer,
    NotificationEvent,
    Scheme,
    User,
    WhatsAppDelivery,
)
from app.routers.dataset_import_admin import (
    DatasetUploadPayload,
    import_fruits_dataset_endpoint,
    import_kdca_dataset_endpoint,
)
from app.routers.matching_admin import (
    BatchImportedMatchingRequest,
    get_imported_farmer_matching_results_endpoint,
    list_imported_farmers_endpoint,
    run_imported_farmers_batch_matching_endpoint,
    run_single_imported_farmer_matching_endpoint,
    router as matching_admin_router,
)
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account


def _create_in_memory_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class TestImportedFarmerMatching(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def test_imported_farmer_lineage_matching_kdca_and_safety(self) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "imp_match_admin", "AdminPass123!", role="admin", full_name="Match Admin"
            )
            # Active verified scheme
            kcc = Scheme(
                scheme_code="KCC",
                name="Kisan Credit Card (KCC)",
                department="DA&FW",
                category="Credit",
                benefit_type="Credit",
                max_benefit_inr=300000,
                benefits={},
                description="Verified scheme",
                eligibility_summary="Cultivable landholding",
                required_documents=[],
                operational_status="active",
                state="All India",
                applicable_districts=[],
                last_verified_at=now,
                is_active=True,
                is_synthetic=False,
            )
            # Unverified / inactive scheme must be excluded
            unverified = Scheme(
                scheme_code="PMFME",
                name="PMFME Unconfirmed",
                department="MoFPI",
                category="Food",
                benefit_type="Subsidy",
                max_benefit_inr=100000,
                benefits={},
                description="Unconfirmed",
                eligibility_summary="Test",
                required_documents=[],
                operational_status="unconfirmed",
                state="All India",
                applicable_districts=[],
                last_verified_at=None,
                is_active=False,
                is_synthetic=False,
            )
            db.add_all([kcc, unverified])
            db.commit()

            # Manually registered farmer with a FRUITS ID must NOT be treated as an imported farmer
            manual_user = register_farmer_account(
                db, "manual_f", "FarmerPass123!", "Manual Farmer", "Karnataka", "Mandya"
            )
            manual_farmer = db.get(Farmer, manual_user.farmer_id)
            manual_farmer.fruits_id_number = "FRUITS-MANUAL-999"
            db.commit()

            # Import two FRUITS farmers without User accounts
            fruits_csv = (
                "fruits_id,farmer_name,mobile_contact,mobile_contactable,state,district,landholding_acres,cultivation_role,fruits_registration_status,is_synthetic\n"
                "FRUITS-SYN-501,Imported Farmer One,SYNTH-MOB-501,False,Karnataka,Mandya,2.5,Owner,Active,True\n"
                "FRUITS-SYN-502,Imported Farmer Two,,False,Karnataka,Ballari,,Tenant,Inactive,True\n"
            )
            imp_res = import_fruits_dataset_endpoint(
                DatasetUploadPayload(filename="fruits_m.csv", content_base64=_b64(fruits_csv)),
                admin_user=admin,
                db=db,
            )
            self.assertEqual(db.scalar(select(func.count(User.id))), 2)

            # Attach 2 KDCA crop records to FRUITS-SYN-501
            kdca_csv = (
                "kdca_record_id,fruits_id,crop_year,season,crop_name,cultivated_area_acres,irrigation_type,cultivation_status,is_synthetic\n"
                "KDCA-M-1,FRUITS-SYN-501,2025-26,Kharif,Paddy,1.5,Rainfed,Cultivated,True\n"
                "KDCA-M-2,FRUITS-SYN-501,2025-26,Rabi,Ragi,1.0,Borewell,Planned,True\n"
            )
            import_kdca_dataset_endpoint(
                DatasetUploadPayload(filename="kdca_m.csv", content_base64=_b64(kdca_csv)),
                admin_user=admin,
                db=db,
            )

            # List imported farmers -> excludes manual_farmer, includes only imported farmers, no phone PII
            listed = list_imported_farmers_endpoint(
                district=None,
                import_run_id=imp_res.run.id,
                fruits_registration_status=None,
                limit=50,
                offset=0,
                _admin=admin,
                db=db,
            )
            self.assertEqual(listed["total"], 2)
            self.assertNotIn("phone", json.dumps(listed, default=str))

            # Individual matching without User account (FRUITS-SYN-502 has missing landholding -> insufficient_information)
            f502 = db.scalar(select(Farmer).where(Farmer.fruits_id_number == "FRUITS-SYN-502"))
            single_502 = run_single_imported_farmer_matching_endpoint(
                farmer_id=f502.id, _admin=admin, db=db
            )
            self.assertEqual(single_502["results"][0]["eligibility_outcome"], "insufficient_information")
            self.assertEqual(len(single_502["results"]), 1)

            # Manual farmer cannot be matched via imported-farmer endpoint
            with self.assertRaises(HTTPException) as manual_ctx:
                get_imported_farmer_matching_results_endpoint(
                    farmer_id=manual_farmer.id, _admin=admin, db=db
                )
            self.assertEqual(manual_ctx.exception.status_code, 400)

            # Batch match filtered by district=Mandya & fruits_registration_status=active
            batch = run_imported_farmers_batch_matching_endpoint(
                BatchImportedMatchingRequest(
                    district="Mandya",
                    import_run_id=imp_res.run.id,
                    fruits_registration_status="active",
                    limit=10,
                    offset=0,
                    persist=True,
                ),
                _admin=admin,
                db=db,
            )
            self.assertEqual(batch["total_candidates"], 1)
            self.assertEqual(batch["processed_count"], 1)
            self.assertEqual(batch["skipped_count"], 0)
            self.assertEqual(batch["failed_count"], 0)

            f_res = batch["farmer_results"][0]
            self.assertEqual(f_res["fruits_id_number"], "FRUITS-SYN-501")
            self.assertTrue(f_res["is_synthetic"])
            self.assertEqual(f_res["kdca_crop_context"]["record_count"], 2)
            self.assertEqual(f_res["kdca_crop_context"]["crops"], ["Paddy", "Ragi"])
            self.assertEqual(f_res["kdca_crop_context"]["cultivation_statuses"], ["Cultivated", "Planned"])

            # 1 assessment for 502 + 1 assessment for 501 (not 2 despite 2 KDCA rows)
            self.assertEqual(db.scalar(select(func.count(EligibilityAssessment.id))), 2)
            # Zero WhatsApp deliveries sent
            self.assertEqual(db.scalar(select(func.count(WhatsAppDelivery.id))), 0)

            notif_count = db.scalar(select(func.count(NotificationEvent.id)))
            self.assertGreaterEqual(notif_count, 1)

            # Repeat batch run is idempotent for assessments and notification events
            batch_2 = run_imported_farmers_batch_matching_endpoint(
                BatchImportedMatchingRequest(district="Mandya", limit=10, offset=0, persist=True),
                _admin=admin,
                db=db,
            )
            self.assertEqual(batch_2["notifications_created_count"], 0)
            self.assertEqual(db.scalar(select(func.count(EligibilityAssessment.id))), 2)
            self.assertEqual(db.scalar(select(func.count(NotificationEvent.id))), notif_count)

            # Unresolved conflict excludes FRUITS-SYN-501 from batch & single matching
            conflict_csv = (
                "fruits_id,farmer_name,state,district,landholding_acres,cultivation_role,fruits_registration_status,is_synthetic\n"
                "FRUITS-SYN-501,Imported Farmer One,Karnataka,Mandya,9.0,Owner,Active,True\n"
            )
            import_fruits_dataset_endpoint(
                DatasetUploadPayload(filename="fruits_c2.csv", content_base64=_b64(conflict_csv)),
                admin_user=admin,
                db=db,
            )
            batch_conflict = run_imported_farmers_batch_matching_endpoint(
                BatchImportedMatchingRequest(district="Mandya", limit=10, offset=0, persist=True),
                _admin=admin,
                db=db,
            )
            self.assertEqual(batch_conflict["skipped_count"], 1)
            self.assertEqual(batch_conflict["processed_count"], 0)

    def test_admin_only_rbac_on_matching_admin_endpoints(self) -> None:
        with self.session_factory() as db:
            officer = create_staff_or_admin_user(
                db, "imp_m_officer", "OfficerPass123!", role="department_officer", full_name="Officer"
            )
            farmer_user = register_farmer_account(
                db, "imp_m_farmer", "FarmerPass123!", "Farmer", "Karnataka", "Mandya"
            )
            for route in matching_admin_router.routes:
                dep = route.dependant.dependencies[0].call
                for denied in (officer, farmer_user):
                    with self.assertRaises(HTTPException) as ctx:
                        dep(current_user=denied)
                    self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()

import base64
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    DatasetImportRecord,
    DatasetImportRun,
    EligibilityAssessment,
    Farmer,
    FarmerCropRecord,
    Scheme,
)
from app.routers.dataset_import_admin import (
    ConflictResolveRequest,
    DatasetUploadPayload,
    get_import_run_details_endpoint,
    import_fruits_dataset_endpoint,
    import_kdca_dataset_endpoint,
    list_import_runs_endpoint,
    list_unresolved_conflicts_and_errors_endpoint,
    preview_fruits_dataset_endpoint,
    resolve_import_conflict_endpoint,
    router as dataset_import_router,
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


class TestDatasetImportExecution(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def test_admin_only_rbac_and_file_validation(self) -> None:
        with self.session_factory() as db:
            officer = create_staff_or_admin_user(
                db, "imp_officer", "OfficerPass123!", role="department_officer", full_name="Officer"
            )
            farmer_user = register_farmer_account(
                db, "imp_farmer", "FarmerPass123!", "Farmer", "Karnataka", "Mandya"
            )
            admin = create_staff_or_admin_user(
                db, "imp_admin", "AdminPass123!", role="admin", full_name="Admin"
            )

            for route in dataset_import_router.routes:
                dep = route.dependant.dependencies[0].call
                for denied in (officer, farmer_user):
                    with self.assertRaises(HTTPException) as ctx:
                        dep(current_user=denied)
                    self.assertEqual(ctx.exception.status_code, 403)

            # Reject bad extension
            with self.assertRaises(HTTPException) as ext_ctx:
                preview_fruits_dataset_endpoint(
                    DatasetUploadPayload(filename="bad.json", content_base64=_b64("{}")),
                    _admin=admin,
                    db=db,
                )
            self.assertEqual(ext_ctx.exception.status_code, 400)

            # Reject spoofed XLSX (not PK signature)
            with self.assertRaises(HTTPException) as sig_ctx:
                preview_fruits_dataset_endpoint(
                    DatasetUploadPayload(filename="spoof.xlsx", content_base64=_b64("not-a-zip")),
                    _admin=admin,
                    db=db,
                )
            self.assertEqual(sig_ctx.exception.status_code, 400)

    def test_preview_fruits_import_idempotency_and_conflict_resolution(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "imp_admin2", "AdminPass123!", role="admin", full_name="Admin 2"
            )

            csv_v1 = (
                "fruits_id,farmer_name,age_years,gender,social_category,mobile_contact,mobile_contactable,"
                "state,district,landholding_acres,cultivation_role,land_ownership_status,fruits_registration_status,is_synthetic\n"
                "FRUITS-SYN-1001,Synthetic Farmer A,34,Female,SC,SYNTH-MOB-1001,False,Karnataka,Ballari,3.5,Owner,Owned,Active,True\n"
                "FRUITS-SYN-1002,Synthetic Farmer B,42,Male,OBC,,False,Karnataka,Mandya,2.0,Tenant,Leased,Active,True\n"
            )

            # Preview must not commit farmers
            preview = preview_fruits_dataset_endpoint(
                DatasetUploadPayload(filename="fruits_v1.csv", content_base64=_b64(csv_v1)),
                _admin=admin,
                db=db,
            )
            self.assertEqual(preview["would_insert_count"], 2)
            self.assertEqual(db.scalar(select(func.count(Farmer.id))), 0)

            # Execute FRUITS import
            res1 = import_fruits_dataset_endpoint(
                DatasetUploadPayload(filename="fruits_v1.csv", content_base64=_b64(csv_v1)),
                admin_user=admin,
                db=db,
            )
            self.assertFalse(res1.already_imported)
            self.assertEqual(res1.run.inserted_count, 2)
            self.assertEqual(db.scalar(select(func.count(Farmer.id))), 2)

            farmer_a = db.scalar(select(Farmer).where(Farmer.fruits_id_number == "FRUITS-SYN-1001"))
            self.assertIsNotNone(farmer_a)
            self.assertTrue(farmer_a.is_synthetic)
            self.assertIsNone(farmer_a.phone)

            # Attach an active EligibilityAssessment to verify conflict resolution invalidates it
            scheme = Scheme(
                scheme_code="TEST-SCH",
                name="Test Scheme",
                department="Agri",
                category="Subsidy",
                benefit_type="Grant",
                max_benefit_inr=10000,
                benefits={},
                description="Desc",
                eligibility_summary="Summary",
                required_documents=[],
                operational_status="active",
                state="Karnataka",
                applicable_districts=[],
                is_active=True,
                is_synthetic=False,
            )
            db.add(scheme)
            db.flush()
            assessment = EligibilityAssessment(
                farmer_id=farmer_a.id,
                scheme_id=scheme.id,
                rule_version="1.0.0",
                is_eligible=True,
                match_score=1.0,
                assessment_status="likely_eligible",
                is_current=True,
            )
            db.add(assessment)
            db.commit()

            # Re-uploading identical file returns already_imported=True idempotently
            res_dup = import_fruits_dataset_endpoint(
                DatasetUploadPayload(filename="fruits_v1.csv", content_base64=_b64(csv_v1)),
                admin_user=admin,
                db=db,
            )
            self.assertTrue(res_dup.already_imported)
            self.assertEqual(res_dup.run.id, res1.run.id)

            # Uploading v2: FRUITS-SYN-1001 has changed landholding (conflict), FRUITS-SYN-1002 unchanged (skipped)
            csv_v2 = (
                "fruits_id,farmer_name,age_years,gender,social_category,mobile_contact,mobile_contactable,"
                "state,district,landholding_acres,cultivation_role,land_ownership_status,fruits_registration_status,is_synthetic\n"
                "FRUITS-SYN-1001,Synthetic Farmer A,34,Female,SC,SYNTH-MOB-1001,False,Karnataka,Ballari,5.0,Owner,Owned,Active,True\n"
                "FRUITS-SYN-1002,Synthetic Farmer B,42,Male,OBC,,False,Karnataka,Mandya,2.0,Tenant,Leased,Active,True\n"
            )
            res2 = import_fruits_dataset_endpoint(
                DatasetUploadPayload(filename="fruits_v2.csv", content_base64=_b64(csv_v2)),
                admin_user=admin,
                db=db,
            )
            self.assertFalse(res2.already_imported)
            self.assertEqual(res2.run.conflict_count, 1)
            self.assertEqual(res2.run.skipped_count, 1)

            # Existing farmer must NOT be overwritten yet
            db.refresh(farmer_a)
            self.assertEqual(farmer_a.landholding_acres, 3.5)

            issues = list_unresolved_conflicts_and_errors_endpoint(
                outcome="conflict", limit=20, _admin=admin, db=db
            )
            self.assertEqual(len(issues), 1)

            # Admin resolves conflict by applying imported value -> updates farmer and invalidates assessment
            resolved = resolve_import_conflict_endpoint(
                record_id=issues[0].id,
                payload=ConflictResolveRequest(decision="apply_imported", review_notes="Verified"),
                admin_user=admin,
                db=db,
            )
            self.assertEqual(resolved.conflict_details["resolution_status"], "resolved_applied")
            db.refresh(farmer_a)
            db.refresh(assessment)
            self.assertEqual(farmer_a.landholding_acres, 5.0)
            self.assertFalse(assessment.is_current)

    def test_kdca_import_one_to_many_linking_and_unmatched_conflicts(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "imp_admin3", "AdminPass123!", role="admin", full_name="Admin 3"
            )
            fruits_csv = (
                "fruits_id,farmer_name,state,district,is_synthetic\n"
                "FRUITS-SYN-2001,Synthetic Farmer K,Karnataka,Kolar,True\n"
            )
            import_fruits_dataset_endpoint(
                DatasetUploadPayload(filename="f_k.csv", content_base64=_b64(fruits_csv)),
                admin_user=admin,
                db=db,
            )

            kdca_csv = (
                "kdca_record_id,fruits_id,crop_year,season,crop_name,cultivated_area_acres,irrigation_type,is_synthetic\n"
                "KDCA-SYN-1,FRUITS-SYN-2001,2025-26,Kharif,Paddy,2.0,Rainfed,True\n"
                "KDCA-SYN-2,FRUITS-SYN-2001,2025-26,Rabi,Ragi,1.5,Borewell,True\n"
                "KDCA-SYN-3,FRUITS-UNMATCHED,2025-26,Summer,Maize,1.0,Canal,True\n"
            )
            kdca_res = import_kdca_dataset_endpoint(
                DatasetUploadPayload(filename="kdca_1.csv", content_base64=_b64(kdca_csv)),
                admin_user=admin,
                db=db,
            )
            self.assertEqual(kdca_res.run.inserted_count, 2)
            self.assertEqual(kdca_res.run.conflict_count, 1)

            farmer_k = db.scalar(select(Farmer).where(Farmer.fruits_id_number == "FRUITS-SYN-2001"))
            self.assertIsNone(farmer_k.kdca_id)
            self.assertEqual(db.scalar(select(func.count(Farmer.id))), 1)
            crops = list(
                db.scalars(select(FarmerCropRecord).where(FarmerCropRecord.farmer_id == farmer_k.id)).all()
            )
            self.assertEqual(len(crops), 2)

            runs = list_import_runs_endpoint(dataset_type="kdca", limit=10, _admin=admin, db=db)
            self.assertEqual(len(runs), 1)
            details = get_import_run_details_endpoint(
                run_id=kdca_res.run.id, outcome=None, limit=50, _admin=admin, db=db
            )
            self.assertEqual(len(details["records"]), 3)


if __name__ == "__main__":
    unittest.main()

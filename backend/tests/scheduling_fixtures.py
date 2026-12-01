from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.database import Base
from app.models import Stage3Examiner, Stage3Facility, Stage3TimeSlot
from app.services.scheduling import STAGE3_SEED_VERSION
from app.services.workspace_store import empty_workspace

VISIT_DATE = "2035-01-10"


@contextmanager
def scheduling_workspace() -> Iterator[tuple[Session, dict, str]]:
    """Provide a bookable three-exam visit and a separate long-distance option."""
    engine = create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            state = empty_workspace()
            esr_id = "fixture-esr"
            veteran_id = "fixture-veteran"
            state["esrsById"][esr_id] = {
                "id": esr_id,
                "veteranId": veteran_id,
                "contentionIds": [],
                "status": "in-progress",
                "priority": "routine",
            }
            state["veteransById"][veteran_id] = {
                "id": veteran_id,
                "displayName": "Fictional Veteran",
                "city": "Columbus",
                "stateCode": "OH",
                "postalCode": "43215",
                "latitude": 39.9612,
                "longitude": -82.9988,
            }

            facility_ids = ["fixture-near", "fixture-far"]
            for facility_id, city, postal, latitude, longitude in (
                (facility_ids[0], "Columbus", "43215", 39.9612, -82.9988),
                (facility_ids[1], "Dayton", "45402", 39.7589, -84.1916),
            ):
                db.add(
                    Stage3Facility(
                        facility_id=facility_id,
                        facility_name=f"{city} test clinic",
                        city=city,
                        postal_code=postal,
                        state_code="OH",
                        latitude=latitude,
                        longitude=longitude,
                        supported_pathways=["in-person"],
                        data_json={"seedVersion": STAGE3_SEED_VERSION},
                    )
                )

            exams = (
                (
                    "Knee and Lower Leg",
                    "Orthopedics / Musculoskeletal",
                    "Orthopedics",
                    "MD",
                    ["Knee and Lower Leg Conditions DBQ", "Back (Thoracolumbar Spine) DBQ"],
                ),
                (
                    "Hearing Loss and Tinnitus",
                    "Audiology",
                    "Audiology",
                    "AuD",
                    ["Hearing Loss and Tinnitus DBQ"],
                ),
                (
                    "General Medical",
                    "General Medicine",
                    "Family Medicine",
                    "MD",
                    ["General Medical DBQ"],
                ),
            )
            for index, (title, specialty, examiner_specialty, degree, authorized_dbqs) in enumerate(
                exams
            ):
                requirement_id = f"fixture-requirement-{index}"
                state["examinationRequirementsById"][requirement_id] = {
                    "id": requirement_id,
                    "esrId": esr_id,
                    "title": title,
                    "examinationType": title,
                    "requiredSpecialties": [specialty],
                    "requiredCredentials": [degree],
                    "requestedDbqTypes": authorized_dbqs[:1],
                    "requestedDiagnostics": [],
                    "selectedModality": "in-person",
                    "status": "approved",
                }
                examiner_id = f"fixture-examiner-{index}"
                assignments = facility_ids if index == 0 else facility_ids[:1]
                db.add(
                    Stage3Examiner(
                        examiner_id=examiner_id,
                        doctor_name=f"Fixture examiner {index}",
                        primary_specialty=examiner_specialty,
                        credentials=[degree],
                        license_state="OH",
                        license_expiry_date="2036-01-01",
                        authorized_dbq_types=authorized_dbqs,
                        facility_ids=assignments,
                        primary_facility_id=assignments[0],
                        supported_pathways=["in-person"],
                    )
                )
                for facility_id in assignments:
                    hour = 14 + index
                    db.add(
                        Stage3TimeSlot(
                            slot_id=f"{facility_id}-slot-{index}",
                            examiner_id=examiner_id,
                            facility_id=facility_id,
                            starts_at=f"{VISIT_DATE}T{hour}:00:00Z",
                            ends_at=f"{VISIT_DATE}T{hour + 1}:00:00Z",
                            modality="in-person",
                        )
                    )

            db.commit()
            yield db, state, esr_id
    finally:
        engine.dispose()

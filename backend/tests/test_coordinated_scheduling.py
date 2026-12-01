import unittest

from fastapi import HTTPException
from scheduling_fixtures import scheduling_workspace

from app.models import Stage3TimeSlot
from app.services.scheduling import apply_scheduling_command, find_coordinated_scheduling_matches


class CoordinatedSchedulingTests(unittest.TestCase):
    def test_coordinated_matching_and_atomic_hold(self):
        db, state, esr_id = self.enterContext(scheduling_workspace())
        result = find_coordinated_scheduling_matches(db, state, esr_id)
        package = result["packages"][0]
        self.assertEqual(package["packageId"], result["bestPackageId"])
        self.assertEqual(package["coverageType"], "full")
        self.assertEqual(len(package["items"]), 3)

        payload = [
            {
                "requirementId": item["requirementId"],
                "examinerId": item["examinerId"],
                "slot": {
                    "slotId": item["slotId"],
                    "startsAt": item["startsAt"],
                    "endsAt": item["endsAt"],
                    "facilityId": package["facilityId"],
                    "modality": item["modality"],
                },
            }
            for item in package["items"]
        ]
        slots = [db.get(Stage3TimeSlot, item["slotId"]) for item in package["items"]]
        slots[-1].slot_status = "booked"
        db.flush()
        with self.assertRaises(HTTPException) as unavailable:
            apply_scheduling_command(db, state, "holdCoordinatedAppointments", [payload], "tester")
        self.assertEqual(unavailable.exception.status_code, 409)
        self.assertEqual([slot.slot_status for slot in slots], ["available", "available", "booked"])
        self.assertEqual(state["appointmentsById"], {})
        self.assertTrue(
            all(
                req["status"] == "approved" for req in state["examinationRequirementsById"].values()
            )
        )

        slots[-1].slot_status = "available"
        db.flush()
        outcome = apply_scheduling_command(
            db,
            state,
            "holdCoordinatedAppointments",
            [payload],
            "tester",
        )
        appointments = outcome["value"]["entityIds"]
        self.assertEqual(len(appointments), 3)
        self.assertEqual([slot.slot_status for slot in slots], ["held"] * 3)
        self.assertTrue(
            all(
                req["status"] == "appointment-held"
                for req in state["examinationRequirementsById"].values()
            )
        )

        apply_scheduling_command(
            db,
            state,
            "cancelAppointment",
            [appointments[0], "Requested alternate date"],
            "tester",
        )
        self.assertEqual([slot.slot_status for slot in slots], ["available", "held", "held"])


if __name__ == "__main__":
    unittest.main()

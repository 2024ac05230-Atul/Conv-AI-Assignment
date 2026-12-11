import unittest
from servicemate.models import Action,Intent
from grounded_planner import grounded_actions
class GroundedTests(unittest.TestCase):
    def test_fabricated_facility_and_date_removed(self):
        plan=(Action(Intent.BOOK,{"facility":"Hall","date":"2026-12-22","time":"10:00"}),)
        self.assertEqual(grounded_actions(plan,"Book a facility at 10:00")[0].slots,{"time":"10:00"})
    def test_explicit_booking_fields_preserved(self):
        plan=(Action(Intent.BOOK,{"facility":"Hall","date":"2026-12-22","time":"10:00"}),)
        self.assertEqual(grounded_actions(plan,"Book Hall on 2026-12-22 at 10:00"),plan)
    def test_other_intent_keeps_validated_slots(self):
        plan=(Action(Intent.MEMORY_SAVE,{"fact_key":"preference","fact_value":"quiet hall"}),)
        self.assertEqual(grounded_actions(plan,"Remember that I prefer quiet hall"),plan)
if __name__=="__main__":unittest.main()

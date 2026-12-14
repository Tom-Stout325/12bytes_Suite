from datetime import date

from django.test import TestCase

from core.models import Business
from flightlogs.models import FlightLog
from flightlogs.services.map_states import map_state, map_states


class MapStateTests(TestCase):
    def test_normalization(self):
        for state, address, expected in [
            (" ok ", "Tulsa, TX", "OK"),
            ("Louisiana", "", "LA"),
            ("", "Vicksburg, Warren County, Mississippi, 39180, United States", "MS"),
            ("", "Bossier City, Louisiana, 71101, USA", "LA"),
            ("", "Tulsa, Oklahoma, 74114, United States", "OK"),
            ("XX", "Fishers, in 46037-1234", "IN"),
            ("", "Raleigh, North Carolina 27601", "NC"),
            ("", "Washington, DC 20001", None),
            ("", "Unknown, XX", None),
            (None, None, None),
        ]:
            with self.subTest(address=address):
                self.assertEqual(map_state(state, address), expected)
        self.assertIsNone(map_state("CA", "Toronto, Ontario", "Canada"))

    def test_scoped_coverage(self):
        business = Business.objects.create(name="Map test")
        other = Business.objects.create(name="Other map test")
        for owner, state, coords in [
            (business, "MS", "32.3, -90.9"),
            (business, "Mississippi", "32.3, -90.9"),
            (business, "HI", ""),
            (other, "AK", "61.2, -149.9"),
        ]:
            FlightLog.objects.create(
                business=owner, flight_date=date(2026, 1, 1),
                takeoff_state=state, takeoff_latlong=coords,
            )
        self.assertEqual(map_states(FlightLog.objects.filter(business=business)), {"MS"})

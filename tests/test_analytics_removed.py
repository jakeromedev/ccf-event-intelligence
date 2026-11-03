"""Removed Analytics endpoints must not leave links or break dashboard reporting."""
import unittest

from tests import test_phase1 as fixtures


class AnalyticsRemovalTests(unittest.TestCase):
    def test_removed_pages_and_apis_with_dashboard_and_satellites_intact(self):
        fixture = fixtures.EventIntegrationTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        client = fixture.app.test_client()
        event = fixture.event_a
        for path in (
            f'/events/{event}/analytics',
            f'/api/events/{event}/analytics',
            f'/api/events/{event}/analytics/trends',
            '/analytics/compare',
            '/api/analytics/compare',
        ):
            with self.subTest(path=path):
                self.assertEqual(404, client.get(path).status_code)
        for path in (f'/events/{event}', f'/events/{event}/satellites'):
            page = client.get(path)
            self.assertEqual(200, page.status_code)
            self.assertNotIn(b'>Analytics</span>', page.data)
            self.assertNotIn(f'/events/{event}/analytics'.encode(), page.data)
        self.assertEqual(200, client.get(f'/events/{event}/dashboard').status_code)
        self.assertFalse(any('analytics' in rule.endpoint for rule in fixture.app.url_map.iter_rules()))

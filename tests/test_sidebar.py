"""Navigation contracts: destinations, active state and capability visibility."""
from html.parser import HTMLParser
import unittest

from flask import render_template
from tests import test_phase1 as fixtures


class NavigationParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.buttons = []
        self.panels = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and 'workspace-link' in attrs.get('class', ''):
            self.links.append(attrs)
        if tag == 'button' and 'data-nav-group-toggle' in attrs:
            self.buttons.append(attrs)
        if 'workspace-submenu' in attrs.get('class', ''):
            self.panels[attrs['id']] = attrs


class SidebarTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EventIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.app = self.fixture.app
        self.event = self.fixture.event_a

    def render(self, path, event=True, **overrides):
        flags = dict.fromkeys(('dashboard_allowed', 'registrations_allowed',
                              'satellites_allowed', 'failed_payments_allowed', 'data_quality_allowed',
                              'imports_allowed', 'admin_tables_allowed', 'user_management_allowed', 'transportation_allowed'), True)
        flags.update(overrides)
        with self.app.test_request_context(path):
            return NavigationParser(render_template('_sidebar.html',
                event={'id': self.event} if event else None, **flags))

    def test_each_destination_has_only_one_current_link(self):
        prefix = f'/events/{self.event}'
        for suffix, label in (('', 'Dashboard'),
                              ('/registrations', 'Registrations'), ('/satellites', 'Satellites'),
                              ('/failed-payments', 'Failed Payments'),
                              ('/pre-event', 'Pre-Event'),
                              ('/pre-event/people', 'Pre-Event'),
                              ('/pre-event/volunteers', 'Pre-Event'),
                              ('/pre-event/volunteers/people', 'Pre-Event'),
                              ('/transportation', 'Transportation'),
                              ('/transportation/1', 'Transportation'),
                              ('/transportation/1/history', 'Transportation'),
                              ('/satellites/registrants', 'Satellites'),
                              ('/data-quality', 'Data Quality'), ('/imports', 'Imports'),
                              ('/data-quality/issues', 'Data Quality'),
                              ('/admin-tables/registrants', 'Registrants'),
                              ('/admin-tables/registrants/curated/1/sources', 'Registrants'),
                              ('/admin-tables/tickets', 'Generated Tickets'),
                              ('/admin-tables/buyers', 'Buyers')):
            with self.subTest(path=suffix):
                nav = self.render(prefix + suffix)
                selected = [a for a in nav.links if a.get('aria-current') == 'page']
                self.assertEqual([label], [a['aria-label'] for a in selected])
                self.assertTrue(all('is-current' not in b['class'] for b in nav.buttons))
                if suffix.startswith('/admin-tables'):
                    expanded = [b['aria-label'] for b in nav.buttons if b['aria-expanded'] == 'true']
                    self.assertEqual(['Admin Tables'], expanded)
                for button in nav.buttons:
                    self.assertEqual(button['aria-expanded'] == 'false', 'hidden' in nav.panels[button['aria-controls']])

    def test_restricted_destinations_not_rendered(self):
        nav = self.render(f'/events/{self.event}', imports_allowed=False,
                          data_quality_allowed=False, admin_tables_allowed=False, user_management_allowed=False,
                          transportation_allowed=False)
        self.assertEqual({'Dashboard', 'Registrations', 'Satellites', 'Failed Payments', 'Back to Events'},
                         {a['aria-label'] for a in nav.links})
        self.assertEqual([], nav.buttons)
        nav = self.render(f'/events/{self.event}', admin_tables_allowed=False)
        self.assertIn('Users', [a['aria-label'] for a in nav.links])
        self.assertNotIn('Buyers', [a['aria-label'] for a in nav.links])
        self.assertEqual(['Settings', 'Admin Tables'], [b['aria-label'] for b in nav.buttons])

    def test_transportation_keeps_existing_event_route_and_compact_label(self):
        nav = self.render(f'/events/{self.event}/transportation')
        link = next(a for a in nav.links if a['aria-label'] == 'Transportation')
        self.assertEqual(f'/events/{self.event}/transportation', link['href'])
        self.assertEqual('Transportation', link['data-tooltip'])
        self.assertEqual('page', link['aria-current'])

    def test_application_users_and_events_remain_accessible(self):
        for path, selected in (('/admin/users', 'Users'), ('/events', 'Events')):
            nav = self.render(path, event=False)
            self.assertEqual({'Events', 'Users'}, {a['aria-label'] for a in nav.links})
            self.assertEqual([selected], [a['aria-label'] for a in nav.links if a.get('aria-current') == 'page'])

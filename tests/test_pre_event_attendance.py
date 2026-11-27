import unittest

from app.pre_event_attendance import color_attendance, name_key, registrant_attendance


class ColorAttendanceTests(unittest.TestCase):
    def test_registrants_set_the_base_and_extra_tickets_do_not_add_attendance(self):
        registrants = [dict(ticket_code=code, first_name='Person', last_name=code)
                       for code in ('A', 'B', 'C')]
        tickets = [dict(code='a', checked_in=True), dict(code='b', checked_in=False),
                   dict(code='extra', checked_in=True)]
        report = registrant_attendance(registrants, tickets)
        self.assertEqual((3, 1, 2), (report['total'], report['checked_in'], report['not_checked_in']))
        self.assertEqual(3, len(report['people']))
        self.assertIn('No matching ticket', report['people'][2]['note'])
        self.assertFalse(registrant_attendance(registrants)['available'])
        self.assertEqual(0, registrant_attendance([], tickets)['total'])

    def test_name_normalization_preserves_identity_boundaries(self):
        self.assertEqual(name_key('  Ana  Maria ', 'SANTOS'), name_key('ana maria', ' Santos '))
        self.assertEqual(name_key('Ａｎａ', 'Santos'), name_key('Ana', 'Santos'))
        self.assertNotEqual(name_key('Ana Maria', 'Santos'), name_key('Ana', 'Maria Santos'))
        self.assertIsNone(name_key('', 'Santos'))

    def test_ambiguous_names_and_missing_links_never_inflate_attendance(self):
        roster = dict(total=2, colors=[dict(label='Green', count=2)], participants=[
            dict(identity=name_key('Ana', 'Santos'), color='green'),
            dict(identity=name_key('Bea', 'Cruz'), color='green'),
        ])
        registrants = [dict(ticket_code='A', first_name='Ana', last_name='Santos'),
                       dict(ticket_code='B', first_name='Ana', last_name='Santos'),
                       dict(ticket_code='C', first_name='Bea', last_name='Cruz')]
        tickets = [dict(code='a', checked_in=True), dict(code='b', checked_in=False),
                   dict(code='c', checked_in=True), dict(code='unknown', checked_in=True)]
        result = color_attendance(roster, tickets, registrants)
        self.assertEqual((1, 0, 1), (result['checked_in'], result['not_checked_in'], result['unmatched']))
        self.assertEqual(3, result['unmatched_tickets'])
        self.assertEqual(2, result['unmatched_checked_in'])
        self.assertEqual(2, result['ambiguous_tickets'])
        self.assertEqual(sum(ticket['checked_in'] for ticket in tickets),
                         result['checked_in'] + result['unmatched_checked_in'])

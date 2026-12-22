"""Placings the yearbook National pages list must all reach the loader.

Run from the repository root: python -m unittest tests.test_national_loader
"""
import contextlib
import io
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import populate_trialresults_fixed as loader  # noqa: E402

PLACING_RE = re.compile(r'\bowned\s+(?:by|be)?\s*\S', re.IGNORECASE)


def parse_file(rel_path, year):
    with contextlib.redirect_stdout(io.StringIO()):
        _info, rows, error = loader.parse_trial_source_file(
            str(ROOT / rel_path), year, quiet=True,
        )
    assert error is None, error
    return rows


def parse_text(text):
    with contextlib.redirect_stdout(io.StringIO()):
        return loader.parse_placements(text.strip().split('\n'), None)


class NationalPages(unittest.TestCase):
    def check_year(self, year, total, jumpers, nose_work_finals):
        path = f'{year}/{year} JRTCA National Trial.html'
        rows = parse_file(path, year)
        self.assertEqual(len(rows), total)
        self.assertEqual(
            sum(r.class_name.startswith('Agility Jumpers') for r in rows), jumpers)
        finals = [r.placement for r in rows
                  if r.class_name.startswith('NOSE WORK') and 'HIGH SCORE' in r.class_name]
        self.assertEqual(finals, ['Champion', 'Reserve'] * nose_work_finals)
        # Every "Dog, owned by Owner" line on the page is a loaded row.
        text = loader.strip_html_tags((ROOT / path).read_text(encoding='utf-8', errors='ignore'))
        on_page = [line for line in loader.expand_glued_placement_lines(text.split('\n'))
                   if PLACING_RE.search(line)]
        self.assertEqual(sum(bool(r.owner_name) for r in rows), len(on_page))

    def test_2024(self):
        self.check_year(2024, 626, 18, 2)

    def test_2025(self):
        self.check_year(2025, 586, 14, 3)

    def test_2026(self):
        self.check_year(2026, 556, 11, 3)


class Headers(unittest.TestCase):
    def test_section_labels_without_entries_stay_labels(self):
        for label in ('Agility Jumpers A', 'Agility Standard', 'JUMPERS DIVISION'):
            self.assertTrue(loader.is_agility_subdivision_header(label), label)
        self.assertFalse(loader.is_agility_subdivision_header(
            'Agility Jumpers, Adult, 10 up to 12½” - Entries: 3'))

    def test_high_score_final_is_a_class(self):
        rows = parse_text("""
YOUTH
High Score Youth Handler & Reserve
High Score:\xa0Kodie Oswald
Reserve:\xa0Kasey Eslinger
""")
        self.assertEqual(
            [(r.class_name, r.placement, r.dog_name) for r in rows],
            [('High Score Youth Handler & Reserve', 'Champion', 'Kodie Oswald'),
             ('High Score Youth Handler & Reserve', 'Reserve', 'Kasey Eslinger')])


if __name__ == '__main__':
    unittest.main()

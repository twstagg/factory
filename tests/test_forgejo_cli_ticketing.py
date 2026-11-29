"""Forgejo CLI work tracking against recorded fj 0.7.0 output.

The fixture text is the real minimal rendering captured from `fj` 0.7.0
against a local fake instance, including its ANSI label background and the
leading '> ' body prefix.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.ticketing.adapters.forgejo_cli import ForgejoCliBackend
from forgetful_factory.ticketing.model import Label, TicketSource
from forgetful_factory.ticketing.services.tracking import TrackingService

SHEBANG = f'#!{sys.executable}\n'
SOURCE = TicketSource('forgejo', 'team/app')
VIEW = ('First issue #1"\n'
        'By alice — Open\n'
        'factory\n'
        '\n'
        '> Line one\n'
        '> > quoted line\n'
        '> \n'
        '> - item\n'
        '\n'
        '\n'
        '1 comments')
ASSIGNEES = 'Assigned to (1 user):\n• Alice (alice)'
COMMENTS = 'Bob (bob) said:\n> A comment\n\n'
SEARCH = '1 issue\n#1: First issue (by alice)'

FJ = SHEBANG + '''import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
fixtures = json.loads(Path(os.environ['FJ_FIXTURES']).read_text())
state_path = Path(os.environ['FJ_STATE'])
state = json.loads(state_path.read_text())
if args[:2] == ['issue', '--help']:
    print('Commands:\\n  search\\n  view')
elif args[:2] == ['repo', '--help']:
    print('Commands:\\n  view\\n  labels')
elif args[:3] == ['repo', 'view', 'team/app']:
    print('team/app')
elif args[:3] == ['repo', 'labels', 'team/app'] and args[3] == 'view':
    for name in state['labels']:
        print('\\x1b[48;2;237;237;237m ' + name + '  7\\x1b[0m')
        print('  Factory work')
        print()
elif args[:3] == ['repo', 'labels', 'team/app'] and args[3] == 'create':
    if not fixtures.get('ignore_create'):
        state['labels'].append(args[4])
        state_path.write_text(json.dumps(state))
    print('Successfully created label ' + args[4])
elif args[:2] == ['issue', 'search']:
    print(fixtures['search'])
elif args[:2] == ['issue', 'view']:
    if fixtures.get('bad_view'):
        print(fixtures['view'])
    elif args[3] == 'assignees':
        print(fixtures['assignees'])
    elif args[3] == 'comments':
        print(fixtures['comments'])
    else:
        print(fixtures['view'])
else:
    sys.exit('unexpected fj arguments: ' + repr(args))
'''


class ForgejoCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'fj').write_text(FJ)
        (self.root / 'fj').chmod(0o755)
        self.state = self.root / 'state.json'
        self.state.write_text('{"labels": ["factory"]}')
        self.fixtures = {'search': SEARCH, 'view': VIEW, 'assignees': ASSIGNEES,
                         'comments': COMMENTS}
        self.write_fixtures()

    def write_fixtures(self):
        self.fixtures_path = self.root / 'fixtures.json'
        self.fixtures_path.write_text(json.dumps(self.fixtures))

    def environment(self):
        return {'PATH': f'{self.root}:{os.environ["PATH"]}',
                'FJ_FIXTURES': str(self.fixtures_path), 'FJ_STATE': str(self.state)}

    def adapter(self, host='https://git.example.com'):
        return ForgejoCliBackend(host)

    def test_issue_body_labels_and_assignees_are_recovered(self):
        with patch.dict(os.environ, self.environment()):
            item, = self.adapter().list_items('team/app')
        self.assertEqual(item.number, 1)
        self.assertEqual(item.title, 'First issue')
        self.assertEqual(item.state, 'open')
        self.assertEqual(item.labels, ('factory',))
        self.assertEqual(item.assignees, ('alice',))
        # The '> ' prefix is removed exactly once, including on quoted lines.
        self.assertEqual(item.body, 'Line one\n> quoted line\n\n- item')
        self.assertEqual(item.url, 'https://git.example.com/team/app/issues/1')

    def test_labels_are_read_and_creation_is_verified(self):
        with patch.dict(os.environ, self.environment()):
            adapter = self.adapter()
            self.assertEqual(adapter.list_labels('team/app'), (Label('factory'),))
            adapter.create_label('team/app', Label('epic'))
            self.assertEqual([label.name for label in adapter.list_labels('team/app')],
                             ['factory', 'epic'])
        # A create that does not appear in the listing is a failure, not a guess.
        self.fixtures['ignore_create'] = True
        self.write_fixtures()
        with patch.dict(os.environ, self.environment()):
            with self.assertRaises(FactoryError) as caught:
                self.adapter().create_label('team/app', Label('review'))
        self.assertIn('created label is not listed', str(caught.exception))

    def test_comments_feed_a_stable_revision(self):
        with patch.dict(os.environ, self.environment()):
            service = TrackingService(self.adapter())
            first, = service.list_open(SOURCE, ('factory',))
            unchanged, = service.list_open(SOURCE, ('factory',))
            self.fixtures['comments'] = 'Bob (bob) said:\n> Edited comment\n\n'
            self.write_fixtures()
            edited, = service.list_open(SOURCE, ('factory',))
        self.assertEqual(first.revision, unchanged.revision)
        self.assertNotEqual(first.revision, edited.revision)
        self.assertEqual(first.body, 'Line one\n> quoted line\n\n- item')

    def test_readiness_requires_search_and_view(self):
        (self.root / 'fj').write_text(SHEBANG + '''import sys
args = sys.argv[1:]
if args[:2] == ['issue', '--help']:
    print('Commands:\\n  view')
elif args[:2] == ['repo', '--help']:
    print('Commands:\\n  labels')
''')
        (self.root / 'fj').chmod(0o755)
        with patch.dict(os.environ, self.environment()):
            with self.assertRaises(FactoryError) as caught:
                self.adapter().check_readiness()
        self.assertIn('search', str(caught.exception))

    def test_unrecognised_view_output_fails_closed(self):
        self.fixtures['bad_view'] = True
        self.fixtures['view'] = 'something else entirely'
        self.write_fixtures()
        with patch.dict(os.environ, self.environment()):
            with self.assertRaises(FactoryError) as caught:
                self.adapter().list_items('team/app')
        self.assertIn('unrecognised issue view', str(caught.exception))


if __name__ == '__main__':
    unittest.main()

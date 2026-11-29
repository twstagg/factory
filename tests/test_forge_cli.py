"""The forge command: dry-run default, explicit apply, and transport refusals."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHEBANG = f'#!{sys.executable}\n'
INSTANCE = 'https://git.example.com'

FJ = SHEBANG + r"""import json, os, sys
from pathlib import Path
args = sys.argv[1:]
body = None
if '--body-file' in args:
    body = Path(args[args.index('--body-file') + 1]).read_text()
with Path(os.environ['FJ_CALLS']).open('a') as log:
    log.write(json.dumps({'args': args, 'body': body}) + '\n')
if args == ['--help']:
    print('Commands:\n  issue\n  pr\n  repo')
elif args[:2] == ['issue', '--help']:
    print('Commands:\n  search\n  view')
elif args[:2] == ['repo', '--help']:
    print('Commands:\n  view\n  labels')
elif args[:2] == ['issue', 'create']:
    print('created issue #5: Created', file=sys.stderr)
elif args[:2] == ['pr', 'create']:
    print('created pull request #7: Feature')
"""


GH = SHEBANG + """import json, sys
args = sys.argv[1:]
if args == ['--version']:
    print('gh version 2.0.0')
elif args[:2] == ['issue', 'view']:
    print(json.dumps({'number': 5, 'title': 'Title', 'body': 'Body', 'state': 'OPEN',
                      'url': 'https://github.com/team/app/issues/5',
                      'labels': [{'name': 'factory'}], 'assignees': [],
                      'milestone': None, 'comments': []}))
else:
    sys.exit('unexpected gh args ' + repr(args))
"""


class ForgeCommandTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        (self.workspace / '.factory').mkdir()
        (self.workspace / '.factory/factory.toml').write_text(self.config())
        self.bin = self.workspace / 'bin'
        self.bin.mkdir()
        (self.bin / 'fj').write_text(FJ)
        (self.bin / 'fj').chmod(0o755)
        (self.bin / 'gh').write_text(GH)
        (self.bin / 'gh').chmod(0o755)
        self.calls = self.workspace / 'calls'
        self.body = self.workspace / 'body.md'
        self.body.write_text('Body from a file')

    def config(self, transport='cli', writes='dry-run'):
        return f'''watcher_label = ["factory"]
foreman_agent_file = "agents/foreman/agent.json"
execution_enabled = false
[[repository]]
local_dir = "{self.workspace}/app"
remote = "ssh://git@git.example.com/team/app.git"
provider = "forgejo"
source = "team/app"
[work_tracking]
github = "cli"
forgejo = "{transport}"
writes = "{writes}"
'''

    def run_cli(self, *arguments, transport='cli', writes='dry-run'):
        (self.workspace / '.factory/factory.toml').write_text(
            self.config(transport, writes))
        env = dict(os.environ, PYTHONPATH=str(ROOT / 'src'),
                   PATH=f'{self.bin}:{os.environ["PATH"]}',
                   FORGEJO_URL=INSTANCE, FJ_CALLS=str(self.calls))
        env.pop('FORGEJO_TOKEN', None)
        return subprocess.run(
            [sys.executable, '-m', 'forgetful_factory', 'forge',
             '--workspace', str(self.workspace), '--repo', 'team/app', *arguments],
            text=True, capture_output=True, env=env, timeout=60)

    def run_github(self, *arguments):
        (self.workspace / '.factory/factory.toml').write_text(f'''watcher_label = ["factory"]
foreman_agent_file = "agents/foreman/agent.json"
execution_enabled = false
[[repository]]
local_dir = "{self.workspace}/app"
remote = "git@github.com:team/app.git"
provider = "github"
source = "team/app"
[work_tracking]
github = "cli"
forgejo = "api"
writes = "dry-run"
''')
        env = dict(os.environ, PYTHONPATH=str(ROOT / 'src'),
                   PATH=f'{self.bin}:{os.environ["PATH"]}')
        env.pop('FORGEJO_URL', None)
        return subprocess.run(
            [sys.executable, '-m', 'forgetful_factory', 'forge',
             '--workspace', str(self.workspace), '--repo', 'team/app', *arguments],
            text=True, capture_output=True, env=env, timeout=60)

    def recorded(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_dry_run_is_the_default_and_makes_no_request(self):
        result = self.run_cli('issue', 'create', '--title', 'Created',
                          '--body-file', str(self.body), '--label', 'factory')
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload['dry_run'])
        self.assertEqual(payload['provider'], 'forgejo')
        self.assertEqual(payload['transport'], 'cli')
        self.assertEqual(payload['request']['title'], 'Created')
        self.assertEqual(self.recorded(), [])

    def test_apply_with_dry_run_configuration_is_refused(self):
        result = self.run_cli('issue', 'create', '--title', 'Created', '--apply')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('work_tracking.writes', result.stderr)
        self.assertEqual(self.recorded(), [])

    def test_apply_with_apply_configuration_writes_and_reports_json(self):
        result = self.run_cli('issue', 'create', '--title', 'Created',
                          '--body-file', str(self.body), '--label', 'factory',
                          '--assignee', 'alice', '--apply', writes='apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload['dry_run'])
        self.assertEqual(payload['result'], {'number': 5,
                                             'url': f'{INSTANCE}/team/app/issues/5'})
        calls = self.recorded()
        create = next(item for item in calls if item['args'][:2] == ['issue', 'create'])
        self.assertEqual(create['body'], 'Body from a file')
        self.assertTrue(any(item['args'][:4] == ['issue', 'edit', '5', 'labels']
                            for item in calls))
        self.assertTrue(any(item['args'][:3] == ['issue', 'assign', '5']
                            for item in calls))

    def test_review_over_the_cli_transport_fails_and_names_the_api(self):
        result = self.run_cli('pr', 'review', '7', '--commit', 'a' * 40,
                          '--event', 'APPROVE', '--body', 'Looks good',
                          '--apply', writes='apply')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('api', result.stderr)
        self.assertIn('forgejo-cli', result.stderr)

    def test_issue_view_over_the_cli_transport_refuses_and_names_the_api(self):
        result = self.run_cli('issue', 'view', '5')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('api', result.stderr)
        self.assertIn('rendered human text', result.stderr)

    def test_api_dry_run_needs_no_token_or_network(self):
        result = self.run_cli('issue', 'create', '--title', 'Created', transport='api')
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload['transport'], 'api')
        self.assertTrue(payload['dry_run'])

    def test_issue_read_reports_json_without_being_a_dry_run(self):
        result = self.run_github('issue', 'view', '5')
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload['dry_run'])
        self.assertEqual(payload['transport'], 'cli')
        self.assertEqual(payload['result']['number'], 5)
        self.assertEqual(payload['result']['title'], 'Title')

    def test_unknown_repository_is_reported_without_a_request(self):
        result = self.run_cli('issue', 'create', '--title', 'Created', '--repo', 'other/repo')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--repo', result.stderr)


if __name__ == '__main__':
    unittest.main()

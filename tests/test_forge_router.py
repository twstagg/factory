"""Remote recognition: every forge, plus the reported plain-Git fallback."""
import unittest

from forgetful_factory.forge.adapters.forgejo import ForgejoForge
from forgetful_factory.forge.adapters.git import PlainGitForge
from forgetful_factory.forge.adapters.github import GitHubForge
from forgetful_factory.forge.model import RepositoryRef
from forgetful_factory.forge.services.router import ForgeRouter

ROUTER = ForgeRouter((GitHubForge(), ForgejoForge('git.example.com')),
                     PlainGitForge())


class ForgeRouterTests(unittest.TestCase):
    def test_known_hosts_keep_their_forge(self):
        cases = (
            ('git@github.com:team/app.git', RepositoryRef('github', 'team/app')),
            ('https://github.com/team/app', RepositoryRef('github', 'team/app')),
            ('git@git.example.com:team/app.git', RepositoryRef('forgejo', 'team/app')),
            ('ssh://git@git.example.com/team/app.git', RepositoryRef('forgejo', 'team/app')),
        )
        for remote, expected in cases:
            with self.subTest(remote=remote):
                self.assertEqual(ROUTER.repository(remote), expected)

    def test_unknown_or_hostile_remotes_degrade_to_plain_git_and_say_why(self):
        hosted = ('https://gitlab.example.com/team/app.git',
                  'https://github.com/team/../app.git', 'git@github.com:team/.git',
                  'https://github.com/team/app.git?token=value')
        local = ('/srv/git/app.git', 'nonsense')
        for remote in hosted:
            with self.subTest(remote=remote):
                repository = ROUTER.repository(remote)
                self.assertEqual(repository.forge, 'git')
                self.assertTrue(repository.reference)
                self.assertIn('FORGEJO_URL', ROUTER.explain(remote))
        for remote in local:
            with self.subTest(remote=remote):
                self.assertEqual(ROUTER.repository(remote).forge, 'git')
                self.assertIn('local path', ROUTER.explain(remote))

    def test_local_path_plain_git_reference_is_stable(self):
        self.assertEqual(PlainGitForge().repository('/srv/git/Team/App.git'),
                         RepositoryRef('git', 'team/app'))

    def test_change_request_checks_dispatch_by_forge_and_shape(self):
        github = RepositoryRef('github', 'team/app')
        forgejo = RepositoryRef('forgejo', 'team/app')
        self.assertTrue(ROUTER.is_change_request(github, 'https://github.com/Team/App/pull/7'))
        self.assertTrue(ROUTER.is_change_request(
            forgejo, 'https://git.example.com/Team/App/pulls/7'))
        self.assertFalse(ROUTER.is_change_request(
            forgejo, 'https://git.example.com/team/app/pull/7'))
        self.assertFalse(ROUTER.is_change_request(github, 'https://github.com/team/app/pulls/7'))
        self.assertFalse(ROUTER.is_change_request(
            RepositoryRef('git', 'team/app'), 'https://git.example.com/team/app/pulls/7'))


if __name__ == '__main__':
    unittest.main()

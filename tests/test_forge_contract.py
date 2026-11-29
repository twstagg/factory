"""Run the Forge contract against the non-GitHub fake and the GitHub adapter."""
import unittest

from contracts.forge import FakeForge, ForgeContract

from forgetful_factory.forge.adapters.forgejo import ForgejoForge
from forgetful_factory.forge.adapters.github import GitHubForge


class FakeForgeContractTests(ForgeContract, unittest.TestCase):
    remotes = ('git@forge.example:team/app.git', 'https://forge.example/Team/App')
    reference = 'team/app'
    invalid_remotes = ('git@github.com:team/app.git', 'https://forge.example/team', '')

    def adapter(self):
        return FakeForge()

    def change_request(self, reference, number):
        return f'https://forge.example/{reference}/changes/{number}'


class GitHubForgeContractTests(ForgeContract, unittest.TestCase):
    remotes = ('git@github.com:team/app.git', 'https://github.com/Team/App.git',
               'https://github.com/team/app')
    reference = 'team/app'
    invalid_remotes = ('git@gitlab.com:team/app.git', 'https://github.com/team',
                       'https://github.com/team/..', 'ssh://github.com/team/app', '')

    def adapter(self):
        return GitHubForge()

    def change_request(self, reference, number):
        return f'https://github.com/{reference}/pull/{number}'


class ForgejoForgeContractTests(ForgeContract, unittest.TestCase):
    remotes = ('git@git.example.com:team/app.git', 'https://git.example.com/team/app',
               'ssh://git@git.example.com/team/app.git')
    reference = 'team/app'
    invalid_remotes = ('git@github.com:team/app.git', 'https://gitlab.example.com/team/app',
                       'https://git.example.com/team', 'https://git.example.com/team/app/x',
                       'https://git.example.com/team/app?token=1', '')

    def adapter(self):
        return ForgejoForge('git.example.com')

    def change_request(self, reference, number):
        return f'https://git.example.com/{reference}/pulls/{number}'

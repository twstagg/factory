"""First setup with no terminal and no piped input, driven by flags alone."""
import json
import subprocess
import sys
import tomllib
import unittest

from test_init import InitFixture


class NonInteractiveSetupTests(InitFixture):
    def run_without_input(self, cwd, *arguments, timeout=60):
        return subprocess.run(
            [sys.executable, '-m', 'forgetful_factory', 'init', *arguments],
            cwd=cwd, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout)

    def flags(self, *, model='provider/model', project='12', create=None,
              dod='after-merge'):
        arguments = [
            '--repo', '.', '--label', 'factory',
            '--foreman-model', model, '--foreman-effort', 'high',
            '--planning-only', '--forgetful-instance', 'local',
            '--share-pi-profile',
            '--pi-agent-dir', str(self.workspace / 'native pi'),
            '--grill-me-skill', str(self.grill_skill),
            '--install-missing', '--definition-of-done', dod,
        ]
        if create is not None:
            arguments.extend(('--create-forgetful-project', create))
        else:
            arguments.extend(('--forgetful-project', project))
        return tuple(arguments)

    def test_planning_only_setup_completes_without_a_tty_or_piped_input(self):
        # Arrange
        repo = self.repo()
        # Act
        result = self.run_without_input(repo, *self.flags())
        # Assert: a prompt would have raised EOF against DEVNULL.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((repo / '.factory/factory.toml').is_file())
        self.assertTrue((repo / '.factory/definition_of_done.md').is_file())
        self.assertIn('Factory setup complete.', result.stdout)
        self.assertNotIn('[y/N]', result.stdout)
        # The exact selector was accepted without printing the numbered catalog.
        self.assertNotIn('Foreman model choices:', result.stdout)

    def test_unmatched_model_fails_with_the_value_and_the_listing_remedy(self):
        # Arrange
        repo = self.repo()
        # Act
        result = self.run_without_input(repo, *self.flags(model='missing/model'))
        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing/model', result.stderr)
        self.assertIn('--list-models', result.stderr)
        self.assertFalse((repo / '.factory/factory.toml').exists())

    def test_list_models_prints_the_catalog_without_prompting(self):
        # Act
        result = self.run_without_input(
            self.workspace, '--list-models', '--forgetful-instance', 'local',
            '--forgetful-project', '12', '--share-pi-profile',
            '--pi-agent-dir', str(self.workspace / 'native pi'))
        # Assert
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('provider/model', result.stdout)

    def test_create_project_flag_creates_without_prompting(self):
        # Arrange: no existing projects and no project ID flag.
        repo = self.repo()
        projects = self.workspace / 'projects.json'
        projects.write_text('[]')
        self.env['PROFILE_PROJECTS_FILE'] = str(projects)
        # Act
        result = self.run_without_input(
            repo, *self.flags(create='factory-rc'))
        # Assert
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        saved = tomllib.loads((repo / '.factory/factory.toml').read_text())
        self.assertEqual(saved['forgetful']['project_id'],
                         json.loads(projects.read_text())[0]['id'])
        self.assertEqual(json.loads(projects.read_text())[0]['name'], 'factory-rc')

    def test_deployment_preset_without_its_flags_fails_instead_of_prompting(self):
        # Arrange
        repo = self.repo()
        # Act
        result = self.run_without_input(
            repo, *self.flags(dod='after-merge-deployment'))
        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--deployment-environment', result.stderr)
        self.assertIn('--deployment-workflow', result.stderr)
        self.assertFalse((repo / '.factory/definition_of_done.md').exists())

    def test_missing_forgejo_host_names_the_variable(self):
        # Arrange
        repo = self.repo(remote='ssh://git@git.example.com/team/app.git')
        self.env.pop('FORGEJO_URL', None)
        self.env.pop('FORGEJO_TOKEN', None)
        # Act
        result = self.run_without_input(repo, *self.flags())
        # Assert: still a plain-Git setup, but the missing variable is named.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('FORGEJO_URL', result.stdout + result.stderr)

    def test_missing_forgejo_token_names_the_variable_without_a_request(self):
        # Arrange: a matching remote and instance, but no token. The client fails
        # before any HTTP request, so no live instance is contacted.
        repo = self.repo(remote='ssh://git@git.example.com/team/app.git')
        self.env['FORGEJO_URL'] = 'https://git.example.com'
        self.env.pop('FORGEJO_TOKEN', None)
        # Act
        result = self.run_without_input(repo, *self.flags())
        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FORGEJO_TOKEN', result.stderr)
        self.assertFalse((repo / '.factory/factory.toml').exists())


if __name__ == '__main__':
    unittest.main()

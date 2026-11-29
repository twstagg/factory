import os
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

from forgetful_factory.agents.adapters.agentshell.foreman_runtime import factory_launcher
from forgetful_factory.agents.adapters.agentshell.owner_client import AgentShellOwner
from forgetful_factory.agents.adapters.agentshell.runtime_install import AgentShellRuntimeInstall
from forgetful_factory.agents.adapters.agentshell.terminal import AgentShellTerminal
from forgetful_factory.agents.adapters.pi.agent_team import PiAgentTeam
from forgetful_factory.agents.adapters.pi.runtime_install import PiInstall
from forgetful_factory.channels.adapters.discord.link import DiscordLink
from forgetful_factory.channels.adapters.terminal import TerminalChannel
from forgetful_factory.channels.model import secret_names
from forgetful_factory.cli.deadlines import DeadlinePolicy
from forgetful_factory.configuration import load_configuration
from forgetful_factory.factory.adapters.cleanup_receipts import FileCleanupReceipts
from forgetful_factory.factory.adapters.toml_configuration import TomlConfigurationStore
from forgetful_factory.factory.adapters.watch_status import ObservedTerminal, plain_watch_status
from forgetful_factory.factory.model.configuration import FactoryConfiguration, WorkTrackingSettings
from forgetful_factory.factory.services.chat_relay import CHAT_INTERVAL
from forgetful_factory.factory.services.cleanup_completed import CleanupCompleted
from forgetful_factory.factory.services.initialise_factory import InitialiseFactory, missing_tools
from forgetful_factory.factory.services.scaffold_issue import ScaffoldIssue
from forgetful_factory.factory.services.start_foreman import StartForeman
from forgetful_factory.factory.services.watch_factory import WatchFactory
from forgetful_factory.factory.services.watch_status import WatchStatus
from forgetful_factory.forge.adapters.forgejo import ForgejoForge
from forgetful_factory.forge.adapters.forgejo_delivery import (
    ForgejoApiDelivery,
    ForgejoCliDelivery,
)
from forgetful_factory.forge.adapters.git import PlainGitForge
from forgetful_factory.forge.adapters.github import GitHubForge
from forgetful_factory.forge.adapters.github_delivery import (
    GitHubApiDelivery,
    GitHubCliDelivery,
)
from forgetful_factory.forge.ports import CodeHostingService
from forgetful_factory.forge.services.router import ForgeRouter
from forgetful_factory.planning.adapters.forgetful.connection import role_environment
from forgetful_factory.planning.adapters.forgetful.install import ForgetfulInstall
from forgetful_factory.planning.adapters.forgetful.plan_store import ForgetfulPlanStore
from forgetful_factory.planning.adapters.forgetful.setup import ForgetfulSetup
from forgetful_factory.planning.model import ForgetfulConnection
from forgetful_factory.runtime.adapters.tmux import TmuxHost, TmuxInstall
from forgetful_factory.shared.env_file import DEFAULT_ENV_FILE
from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.http import FORGEJO_PAGE_LIMIT, HttpClient, base_url
from forgetful_factory.ticketing.adapters.forgejo_api import ForgejoApiBackend
from forgetful_factory.ticketing.adapters.forgejo_cli import ForgejoCliBackend
from forgetful_factory.ticketing.adapters.github import GitHubTicketing
from forgetful_factory.ticketing.adapters.github_api import GitHubApiBackend, github_api_client
from forgetful_factory.ticketing.ports import Ticketing
from forgetful_factory.ticketing.services.git import PlainGitTicketing
from forgetful_factory.ticketing.services.router import TicketingRouter
from forgetful_factory.ticketing.services.tracking import TrackingService
from forgetful_factory.workspace.adapters.git.repositories import GitRepositories
from forgetful_factory.workspace.adapters.git.worktrees import GitWorktrees

# Ticketing adapters by the provider name saved in factory.toml.
TICKETING = {'github': GitHubTicketing}


def build_host() -> TmuxHost:
    """AgentShell supports interactive sessions on tmux only."""
    return TmuxHost()


def build_channel() -> TerminalChannel:
    """People reach the Foreman in their own terminal, through the session host."""
    return TerminalChannel(build_host())


def build_owner(workspace: Path, python: str,
                deadlines: DeadlinePolicy = DeadlinePolicy()) -> AgentShellOwner:
    """The persistent owner that keeps the Foreman open between commands."""
    return AgentShellOwner(workspace, python, deadlines.agentshell, host=build_host())


def build_tools(workspace: Path, connection: ForgetfulConnection, term_grace: float = 3):
    """The tools Factory installs. Init offers them in this order within each group."""
    return (PiInstall(workspace, term_grace), TmuxInstall(workspace, term_grace),
            ForgetfulInstall(workspace, connection, term_grace),
            AgentShellRuntimeInstall(workspace, term_grace))


def build_team(workspace: Path, term_grace: float = 3) -> PiAgentTeam:
    return PiAgentTeam(workspace, term_grace,
                       role_environment=partial(role_environment, workspace,
                                                hidden=secret_names(None)),
                       missing_tools=lambda connection: missing_tools(
                           build_tools(workspace, connection, term_grace)))


def _forgejo_url() -> str:
    return os.environ.get('FORGEJO_URL', '').strip()


def _forgejo_client(deadlines: DeadlinePolicy, http_transport=None) -> HttpClient:
    url = _forgejo_url()
    if not url:
        raise FactoryError('Forgejo sources are configured but FORGEJO_URL is not set; '
                           'set it to the instance URL, then retry.')
    return HttpClient('Forgejo', url, os.environ.get('FORGEJO_TOKEN'),
                      url_env='FORGEJO_URL', token_env='FORGEJO_TOKEN', prefix='/api/v1',
                      page_limit=FORGEJO_PAGE_LIMIT, transport=http_transport,
                      timeout=deadlines.external_command)


def _transports(choice: WorkTrackingSettings) -> dict[str, str]:
    configured = dict(choice.transports)
    configured.setdefault('github', 'cli')
    configured.setdefault('forgejo', 'api')
    return configured


def build_forge(choice: WorkTrackingSettings = WorkTrackingSettings()) -> ForgeRouter:
    forges = [GitHubForge()]
    if _forgejo_url():
        host = (base_url(_forgejo_url(), label='Forgejo',
                         url_env='FORGEJO_URL').split('//', 1)[-1].split('/', 1)[0]
                .split(':', 1)[0].casefold())
        forges.append(ForgejoForge(host))
    return ForgeRouter(tuple(forges), PlainGitForge())


def _ticketing_adapter(provider: str, choice: WorkTrackingSettings,
                       deadlines: DeadlinePolicy, http_transport, report) -> Ticketing:
    transports = _transports(choice)
    if provider == 'git':
        return PlainGitTicketing()
    if provider == 'forgejo':
        if transports['forgejo'] == 'api':
            return TrackingService(ForgejoApiBackend(
                _forgejo_client(deadlines, http_transport), report))
        if transports['forgejo'] == 'cli':
            return TrackingService(ForgejoCliBackend(_forgejo_url(), deadlines.external_command))
        raise FactoryError('work_tracking.forgejo must be "cli" or "api".')
    if provider == 'github':
        if transports['github'] == 'api':
            return TrackingService(GitHubApiBackend(
                github_api_client(deadlines, transport=http_transport)))
        if transports['github'] == 'cli':
            return TICKETING['github'](deadlines.external_command)
        raise FactoryError('work_tracking.github must be "cli" or "api".')
    if provider in TICKETING:
        return TICKETING[provider](deadlines.external_command)
    supported = ', '.join(sorted({*TICKETING, 'git', 'forgejo'}))
    raise FactoryError(f'Unsupported work-tracking provider {provider!r}; '
                       f'this integration supports {supported}.')


def build_ticketing(config: FactoryConfiguration | None,
                    choice: WorkTrackingSettings = WorkTrackingSettings(),
                    deadlines: DeadlinePolicy = DeadlinePolicy(), *,
                    http_transport=None, report=None) -> TicketingRouter:
    providers = ({repository.work_source.provider for repository in config.repository}
                 if config is not None else {'github'})
    if config is None:
        providers.add('git')
        if _forgejo_url():
            providers.add('forgejo')
    elif any(repository.work_source.provider == 'git' for repository in config.repository):
        providers.add('git')
    adapters: dict[str, Ticketing] = {}
    for provider in sorted(providers):
        adapters[provider] = _ticketing_adapter(provider, choice, deadlines,
                                                http_transport, report or _warn)
    return TicketingRouter(adapters)


def build_code_hosting(config: FactoryConfiguration,
                       deadlines: DeadlinePolicy = DeadlinePolicy(), *,
                       http_transport=None) -> dict[str, CodeHostingService]:
    """One delivery service per forge a configured repository names."""
    transports = _transports(config.work_tracking)
    providers = {repository.work_source.provider for repository in config.repository}
    services: dict[str, CodeHostingService] = {}
    if 'github' in providers:
        if transports['github'] == 'cli':
            services['github'] = GitHubCliDelivery(deadlines.external_command)
        elif transports['github'] == 'api':
            services['github'] = GitHubApiDelivery(
                github_api_client(deadlines, transport=http_transport))
        else:
            raise FactoryError('work_tracking.github must be "cli" or "api".')
    if 'forgejo' in providers:
        if transports['forgejo'] == 'api':
            services['forgejo'] = ForgejoApiDelivery(_forgejo_client(deadlines, http_transport))
        elif transports['forgejo'] == 'cli':
            services['forgejo'] = ForgejoCliDelivery(_forgejo_url(), deadlines.external_command)
        else:
            raise FactoryError('work_tracking.forgejo must be "cli" or "api".')
    return services

def build_initialiser(workspace: Path, deadlines: DeadlinePolicy = DeadlinePolicy(), *,
                      ticketing: Ticketing | None = None,
                      forge=None) -> InitialiseFactory:
    term_grace = deadlines.owned_process_term_grace
    return InitialiseFactory(ticketing or build_ticketing(None, WorkTrackingSettings(), deadlines),
                             TomlConfigurationStore(workspace),
                             GitRepositories(deadlines.external_command),
                             forge or build_forge(),
                             build_team(workspace, term_grace),
                             ForgetfulSetup(workspace, term_grace),
                             partial(build_tools, workspace, term_grace=term_grace))


def select_ticketing(config: FactoryConfiguration, command_timeout: float,
                     choice: WorkTrackingSettings | None = None) -> Ticketing:
    """Build one adapter per configured provider, validating sources in order."""
    choice = choice or getattr(config, 'work_tracking', WorkTrackingSettings())
    deadlines = DeadlinePolicy(external_command=command_timeout)
    adapters: dict[str, Ticketing] = {}
    for repository in config.repository:
        provider = repository.work_source.provider
        if provider not in adapters:
            adapters[provider] = _ticketing_adapter(provider, choice, deadlines, None, _warn)
        adapters[provider].validate_source(repository.work_source)
    if len(adapters) == 1:
        return next(iter(adapters.values()))
    return TicketingRouter(adapters)


def _warn(message: str) -> None:
    print(f'Warning: {message}', file=sys.stderr, flush=True)


def build_chat(config: FactoryConfiguration,
               warn: Callable[[str], None] = _warn) -> DiscordLink | None:
    """The chat room linked to the Foreman, when the settings name one."""
    if config.discord is None:
        return None
    explicit = config.env_file is not None
    env_file = Path(config.env_file) if explicit else DEFAULT_ENV_FILE.expanduser()
    return DiscordLink(config.discord, env_file, explicit_env_file=explicit, warn=warn)


def build_watcher(python: str, config: FactoryConfiguration, workspace: Path,
                  terminal=None, deadlines: DeadlinePolicy = DeadlinePolicy(),
                  observation=None, warn: Callable[[str], None] = _warn,
                  chat_interval: float = CHAT_INTERVAL) -> WatchFactory:
    ticketing = select_ticketing(config, deadlines.external_command, config.work_tracking)
    forge = build_forge(config.work_tracking)
    if config.forgetful is None:
        raise FactoryError('Shared Forgetful settings are missing; run init in a fresh factory. '
                           'Migration of old testing factories is not supported.')
    ticketing.check_ready()
    profile, environment, launch = prepare_foreman_launch(
        config, workspace, term_grace=deadlines.owned_process_term_grace)
    notice = profile.managed_memory_notice()
    if notice is not None:
        print(notice, flush=True)
    chat = None
    if terminal is None:
        chat = build_chat(config, warn)
    elif config.discord is not None:
        warn('Discord works with plain watch only; this managed watcher does not use [discord].')
    terminal = terminal or AgentShellTerminal(
        python, environment, **launch, deadlines=deadlines.agentshell, host=build_host(),
        channel=build_channel(), replies=chat is not None)
    if observation is not None:
        terminal = ObservedTerminal(terminal, observation)
    planning = ForgetfulPlanStore(workspace, config.forgetful,
                                 execution_enabled=config.execution_enabled,
                                 term_grace=deadlines.owned_process_term_grace)
    worktrees = GitWorktrees(deadlines.external_command)
    scaffold = ScaffoldIssue(planning, worktrees, workspace, config,
                             GitRepositories(deadlines.external_command), forge,
                             ticketing)
    return WatchFactory(ticketing, terminal, scaffold,
                        CleanupCompleted(scaffold.records, scaffold.worktrees,
                                         FileCleanupReceipts(workspace), ticketing), chat,
                        chat_interval)


def prepare_foreman_launch(config: FactoryConfiguration, workspace: Path, *, complete=True,
                           term_grace: float = 3):
    profile = build_team(workspace, term_grace)
    if config.forgetful is None:
        raise FactoryError('Shared Forgetful settings are missing; complete first setup.')
    if complete:
        profile.validate_completion()
    launch = profile.selected_launch(config.foreman_agent_file, config.forgetful)
    # Pi and its agents never receive a chat token.
    environment = role_environment(workspace, config.forgetful, profile.pi_home(),
                                   hidden=secret_names(config.discord))
    # One path, so the Foreman can quote it; it runs this Factory on any machine.
    environment['FACTORY_COMMAND'] = str(factory_launcher(workspace, sys.executable))
    environment['FACTORY_WORKSPACE'] = str(workspace)
    environment['PI_AGENTSHELL_ROSTER_FILE'] = config.foreman_agent_file
    environment['FACTORY_FOREMAN_AGENT_FILE'] = str(
        Path(config.foreman_agent_file).absolute())
    return profile, environment, launch


def build_watch_status(workspace: Path, python: str,
                       deadlines: DeadlinePolicy = DeadlinePolicy()) -> WatchStatus:
    return WatchStatus(partial(plain_watch_status, workspace),
                       build_owner(workspace, python, deadlines),
                       TomlConfigurationStore(workspace), build_team(workspace))


def build_start_foreman(workspace: Path, python: str,
                        deadlines: DeadlinePolicy = DeadlinePolicy()) -> StartForeman:
    def prepare():
        config = load_configuration(workspace)
        team, environment, launch = prepare_foreman_launch(
            config, workspace, term_grace=deadlines.owned_process_term_grace)
        return team.managed_memory_notice(), environment, launch

    # The lease needs fcntl; import it only for the commands that take it.
    from forgetful_factory.factory.adapters.watch_lease import WorkspaceWatchLease

    return StartForeman(WorkspaceWatchLease(workspace), build_owner(workspace, python, deadlines),
                        build_channel(), prepare)

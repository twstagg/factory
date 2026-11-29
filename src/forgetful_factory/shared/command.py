import subprocess
from dataclasses import dataclass

from forgetful_factory.shared.errors import FactoryError
from forgetful_factory.shared.watch_stop import check_watch_stop


@dataclass(frozen=True)
class CommandOutput:
    stdout: str
    stderr: str


def run_command_output(arguments: list[str], *, timeout: float = 30,
                env: dict[str, str] | None = None, stdin: int | None = None) -> str:
    check_watch_stop()
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=timeout,
                                env=env, stdin=stdin)
    except FileNotFoundError as error:
        raise FactoryError(f'{arguments[0]} is missing; install it and add it to PATH.') from error
    except OSError as error:
        raise FactoryError(f'Cannot run {arguments[0]}: {error}; check executable permissions '
                           'and installation.') from error
    except subprocess.TimeoutExpired as error:
        raise FactoryError(f'{arguments[0]} timed out after {timeout:g} seconds; '
                           'check access and retry.') from error
    check_watch_stop()
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or 'command failed'
        raise FactoryError(f'{arguments[0]} failed: {detail}')
    return CommandOutput(result.stdout.removesuffix('\n'), result.stderr.removesuffix('\n'))


def run_command(arguments: list[str], *, timeout: float = 30,
                env: dict[str, str] | None = None, stdin: int | None = None) -> str:
    return run_command_output(arguments, timeout=timeout, env=env, stdin=stdin).stdout

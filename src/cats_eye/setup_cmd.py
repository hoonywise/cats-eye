"""The one Task Scheduler registration block that `setup` prints."""

import re
import shlex
from collections.abc import Mapping
from pathlib import Path

TASK_NAME = "cats-eye keep-alive"


_SINGLE_QUOTES = re.compile("['\u2018\u2019\u201a\u201b]")


def _q(value: str) -> str:
    """For use inside a PowerShell single-quoted string: it takes the curly single quotes
    as quotes too, and a doubled one is a literal one."""
    return _SINGLE_QUOTES.sub(lambda match: match.group() * 2, value)


def _windows_quoted(path: str) -> str:
    """One command-line argument in double quotes, for Windows' own splitting: backslashes
    just before the closing quote are doubled, so E:\\ does not turn the quote into a literal."""
    trailing = len(path) - len(path.rstrip("\\"))
    return f'"{path}{"\\" * trailing}"'


def text(python: str, home: Path, account: str) -> str:
    py, folder, user = _q(python), _q(str(home)), _q(account)
    return (
        "# cats-eye keep-alive. "
        'Paste into a PowerShell window opened with "Run as administrator".\n'
        f"$action = New-ScheduledTaskAction -Execute '{py}' "
        f"-Argument '-m cats_eye --home {_q(_windows_quoted(str(home)))} keeper' "
        f"-WorkingDirectory '{folder}'\n"
        "$boot = New-ScheduledTaskTrigger -AtStartup\n"
        "$every = New-ScheduledTaskTrigger -Once -At '00:00' "
        "-RepetitionInterval (New-TimeSpan -Minutes 5)\n"
        "$every.StartBoundary = (Get-Date '00:00').ToString('s')\n"
        "$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) "
        "-MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries\n"
        f"$cred = Get-Credential -UserName '{user}' "
        "-Message 'Password of the account that runs the jobs'\n"
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $action "
        "-Trigger $boot, $every -Settings $settings -User $cred.UserName "
        "-Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force\n"
        f"(Get-ScheduledTask -TaskName '{TASK_NAME}').Triggers "
        "| ForEach-Object { $_.StartBoundary }\n"
    )


def command(platform: str, env: Mapping[str, str], python: str, home: Path) -> tuple[int, str]:
    """What `setup` prints and its exit code, for the given platform and environment."""
    if platform != "win32":
        return 0, (
            "The keep-alive is set up on Windows only for now. "
            f"Here, start the scheduler yourself: {shlex.quote(python)} "
            f"-m cats_eye --home {shlex.quote(str(home))} scheduler"
        )
    for name in ("USERDOMAIN", "USERNAME"):
        if not env.get(name):
            return 1, f"Cannot tell which account runs the jobs: {name} is not set."
    return 0, text(python, home, f"{env['USERDOMAIN']}\\{env['USERNAME']}")

"""Start one Ishiban command, and let Ctrl+C end it without a stack trace.

The ``ishiban`` script and ``python -m ishiban`` both start here. Importing the
commands takes about a second. Python would print a stack trace for an interrupt
in that time, so this module imports nothing slow and gives the signal its
default action first. ``ishiban.command_diagnostics`` then owns every signal.
"""

import importlib
import signal


def main() -> None:
    """Load the commands, then run the one that the arguments name.

    For example, Ctrl+C during the import ends the process by SIGINT, which a
    shell reports as status 130. An ignored signal, as under ``nohup``, stays
    ignored.
    """
    action = signal.getsignal(signal.SIGINT)
    if action is signal.default_int_handler:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    commands = importlib.import_module("ishiban.cli")
    owner = importlib.import_module("ishiban.command_diagnostics")
    owner.run_command(commands.app, action)


if __name__ == "__main__":
    main()

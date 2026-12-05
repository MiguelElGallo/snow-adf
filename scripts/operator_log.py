"""Display credential-free Azure and Azure DevOps commands before execution."""

import shlex
import sys


def format_command(command: list[str]) -> str:
    """Keep SQL-like filters readable while preserving each POSIX shell argument."""
    formatted = []
    for argument in command:
        if "'" in argument and not any(c in argument for c in '$`"\\!\n\r'):
            formatted.append(f'"{argument}"')
        else:
            formatted.append(shlex.quote(argument))
    return " ".join(formatted)


def announce(command: list[str], purpose: str, *, write: bool = False) -> None:
    """Callers supply the exact non-secret arguments they will execute."""
    for argument in command:
        header = argument.lower().strip().replace(" ", "")
        if header.startswith(
            ("authorization:", "authorization=", "proxy-authorization:")
        ):
            raise ValueError(
                "An authorization header cannot be included in operator logs."
            )
    action = "CHANGE" if write else "READ ONLY"
    print(
        f"[{action}] {purpose}\n  $ {format_command(command)}",
        file=sys.stderr,
        flush=True,
    )

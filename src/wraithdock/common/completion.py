"""Fish completions made from the commands' own argparse parsers, so they cannot drift.

`python -m wraithdock.common.completion <directory> <command>…` writes `<command>.fish` for each
named command (wraithdock, wraithdock-stick, wraithdock-node) into the directory; the packages
put them in fish's vendor_completions.d.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path


def _quote(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _help(action: argparse.Action) -> str:
    text = " ".join(str(action.help or "").split())
    return "" if text == argparse.SUPPRESS else text


def _options(prog: str, condition: str, parser: argparse.ArgumentParser) -> list[str]:
    out = []
    for action in parser._actions:
        if not action.option_strings or action.help == argparse.SUPPRESS:
            continue
        parts = [f"complete -c {prog}"]
        if condition:
            parts.append(f"-n {_quote(condition)}")
        for flag in action.option_strings:
            if flag.startswith("--"):
                parts.append(f"-l {flag[2:]}")
            elif len(flag) == 2:
                parts.append(f"-s {flag[1]}")
        if action.nargs != 0:
            parts.append("-r")
        if action.choices:
            parts.append(f"-a {_quote(' '.join(str(c) for c in action.choices))}")
        if _help(action):
            parts.append(f"-d {_quote(_help(action))}")
        out.append(" ".join(parts))
    return out


def fish(parser: argparse.ArgumentParser) -> str:
    """Subcommands with their help, then each subcommand's options; hidden ones stay hidden."""
    prog = parser.prog
    lines = [f"# {prog}: made from its argparse parser", *_options(prog, "", parser)]
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        shown = {a.dest: _help(a) for a in action._choices_actions}
        for name, sub in action.choices.items():
            if name not in shown:
                continue
            describe = f" -d {_quote(shown[name])}" if shown[name] else ""
            lines.append(f"complete -c {prog} -f -n __fish_use_subcommand -a {name}{describe}")
            lines += _options(prog, f"__fish_seen_subcommand_from {name}", sub)
    return "\n".join(lines) + "\n"


def _parsers() -> dict[str, Callable[[], argparse.ArgumentParser]]:
    from wraithdock.client import cli as client
    from wraithdock.node import cli as node
    from wraithdock.stick import cli as stick

    return {"wraithdock": client.parser, "wraithdock-node": node.parser,
            "wraithdock-stick": stick.parser}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2:
        print("usage: python -m wraithdock.common.completion <directory> <command>…")
        return 2
    folder, names = Path(args[0]), args[1:]
    parsers = _parsers()
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / f"{name}.fish").write_text(fish(parsers[name]()), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Static bash, zsh and fish completion scripts generated from the CLI's argparse parsers."""

from __future__ import annotations

import argparse

SHELLS = ("bash", "zsh", "fish")
_PROGRAMS = ("ai-council", "ai-council-cli")

Parsers = dict[str, argparse.ArgumentParser]


def _options(parser: argparse.ArgumentParser) -> list[argparse.Action]:
    return [action for action in parser._actions if action.option_strings]


def _flags(parser: argparse.ArgumentParser) -> str:
    return " ".join(flag for action in _options(parser) for flag in action.option_strings)


def _positionals(parser: argparse.ArgumentParser) -> str:
    return " ".join(
        str(choice)
        for action in parser._actions
        if not action.option_strings
        for choice in action.choices or ()
    )


def _value_cases(parser: argparse.ArgumentParser, reply: str) -> list[str]:
    """``case`` arms for flags that take a value. No choices means the shell completes files."""
    arms = []
    for action in _options(parser):
        if action.nargs == 0:
            continue
        pattern = "|".join(action.option_strings)
        if action.choices:
            words = " ".join(str(choice) for choice in action.choices)
            arms.append(f"        {pattern}) {reply.format(words=words)}; return ;;")
        else:
            arms.append(f"        {pattern}) {reply.format(words='')}; return ;;")
    return arms


def _bash(parsers: Parsers) -> str:
    subcommands = " ".join(name for name in parsers if name)
    lines = [
        "_ai_council() {",
        '    local cur="${COMP_WORDS[COMP_CWORD]}" prev="${COMP_WORDS[COMP_CWORD-1]}" sub="" words=""',
        "    COMPREPLY=()",
        '    if (( COMP_CWORD > 1 )); then sub="${COMP_WORDS[1]}"; fi',
        '    case "$sub" in',
    ]
    for name in [*(n for n in parsers if n and n != "run"), ""]:
        parser = parsers[name]
        lines.append(f"    {name or '*'})")
        cases = _value_cases(parser, 'COMPREPLY=($(compgen -W "{words}" -- "$cur"))')
        if cases:
            lines += ['        case "$prev" in', *cases, "        esac"]
        words = f"{_flags(parser)} {_positionals(parser)}".strip()
        lines.append(f'        words="{words}" ;;')
    lines += [
        "    esac",
        f'    if (( COMP_CWORD == 1 )); then words="{subcommands} $words"; fi',
        '    COMPREPLY=($(compgen -W "$words" -- "$cur"))',
        "}",
        f"complete -o default -F _ai_council {' '.join(_PROGRAMS)}",
    ]
    return "\n".join(lines) + "\n"


def _zsh(parsers: Parsers) -> str:
    subcommands = " ".join(name for name in parsers if name)
    lines = [
        f"#compdef {' '.join(_PROGRAMS)}",
        "_ai-council() {",
        '    local sub="" prev="${words[CURRENT-1]}"',
        "    local -a candidates",
        '    if (( CURRENT > 2 )); then sub="${words[2]}"; fi',
        '    case "$sub" in',
    ]
    for name in [*(n for n in parsers if n and n != "run"), ""]:
        parser = parsers[name]
        lines.append(f"    {name or '*'})")
        cases = []
        for action in _options(parser):
            if action.nargs == 0:
                continue
            words = " ".join(str(choice) for choice in action.choices or ())
            reply = f"compadd -- {words}" if words else "_files"
            cases.append(f"        {'|'.join(action.option_strings)}) {reply}; return ;;")
        if cases:
            lines += ['        case "$prev" in', *cases, "        esac"]
        words = f"{_flags(parser)} {_positionals(parser)}".strip()
        lines.append(f"        candidates=({words}) ;;")
    lines += [
        "    esac",
        f"    if (( CURRENT == 2 )); then candidates+=({subcommands}); fi",
        "    compadd -- $candidates",
        "}",
        # Works both when autoloaded from $fpath and when sourced.
        'if [[ "${funcstack[1]}" == "_ai-council" ]]; then',
        '    _ai-council "$@"',
        "else",
        f"    compdef _ai-council {' '.join(_PROGRAMS)}",
        "fi",
    ]
    return "\n".join(lines) + "\n"


def _quote_fish(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _fish(parsers: Parsers) -> str:
    subcommands = [name for name in parsers if name]
    separate = " ".join(name for name in subcommands if name != "run")
    lines = []
    for program in _PROGRAMS:
        start = f"complete -c {program}"
        lines += [
            f"{start} -n '__fish_is_first_arg' -a {_quote_fish(name)}" for name in subcommands
        ]
        for name, parser in parsers.items():
            if name == "run":
                continue  # the top-level flags already cover ``run``
            condition = (
                f"__fish_seen_subcommand_from {name}"
                if name
                else f"not __fish_seen_subcommand_from {separate}"
            )
            where = f"{start} -n {_quote_fish(condition)}"
            for action in parser._actions:
                if not action.option_strings:
                    words = " ".join(str(choice) for choice in action.choices or ())
                    if words:
                        lines.append(f"{where} -f -a {_quote_fish(words)}")
                    continue
                line = where
                for flag in action.option_strings:
                    line += f" -l {flag[2:]}" if flag.startswith("--") else f" -s {flag[1:]}"
                if action.choices:
                    words = " ".join(str(choice) for choice in action.choices)
                    line += f" -x -a {_quote_fish(words)}"
                elif action.nargs != 0:
                    line += " -r"
                if action.help:
                    line += f" -d {_quote_fish(action.help.replace('%%', '%'))}"
                lines.append(line)
    return "\n".join(lines) + "\n"


def render(shell: str, parsers: Parsers) -> str:
    """Return the script for ``shell``. ``parsers`` maps subcommand (``""`` = top level) to parser."""
    return {"bash": _bash, "zsh": _zsh, "fish": _fish}[shell](parsers)

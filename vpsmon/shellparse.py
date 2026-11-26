"""Parse a shell command line into simple commands, so code (not an LLM) can see what it does.

Anything we cannot read with certainty is reported as a problem: command or process substitution,
variable expansion, subshells, loops, functions, background jobs, env assignments, odd sudo use.
Callers treat any problem as "unreadable" and refuse the command.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import bashlex


@dataclass
class Redirect:
    type: str              # '>', '>>', '<', '<<', '>&', ...
    target: str | None     # file path, fd, or heredoc delimiter
    fd: int | None = None  # source fd, e.g. 2 in 2>/dev/null
    heredoc: str | None = None


@dataclass
class SimpleCommand:
    argv: list[str]
    sudo: bool = False
    redirects: list[Redirect] = field(default_factory=list)
    piped_in: bool = False
    piped_out: bool = False

    @property
    def name(self) -> str:
        return self.argv[0].rsplit("/", 1)[-1] if self.argv else ""

    def text(self) -> str:
        return " ".join((["sudo"] if self.sudo else []) + self.argv)


@dataclass
class Parsed:
    commands: list[SimpleCommand]
    problems: list[str]

    @property
    def ok(self) -> bool:
        return not self.problems and bool(self.commands)


HEREDOC_RE = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
HD_MARK = "/__vpsmon_heredoc_"


def _extract_heredocs(line: str) -> tuple[str, dict[str, tuple[str, bool]], list[str]]:
    """Replace each heredoc with an input redirect from a marker path; return bodies separately.
    bashlex mishandles quoted delimiters, so we do this part ourselves."""
    problems: list[str] = []
    bodies: dict[str, tuple[str, bool]] = {}
    lines = line.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        cur = lines[i]
        pending = []

        def repl(m: re.Match) -> str:
            key = f"{HD_MARK}{len(bodies) + len(pending)}"
            pending.append((key, m.group(1) == "-", bool(m.group(2)), m.group(3)))
            return f"< {key}"

        cur = HEREDOC_RE.sub(repl, cur)
        out.append(cur)
        i += 1
        for key, dash, quoted, delim in pending:
            body = []
            while i < len(lines):
                ln = lines[i].lstrip("\t") if dash else lines[i]
                i += 1
                if ln == delim:
                    break
                body.append(ln)
            else:
                problems.append(f"heredoc {delim} is not closed")
            bodies[key] = ("\n".join(body) + "\n", quoted)
    return "\n".join(out), bodies, problems


def parse(line: str) -> Parsed:
    problems: list[str] = []
    cmds: list[SimpleCommand] = []
    if "\x00" in line:
        return Parsed([], ["contains NUL byte"])
    line, bodies, hd_problems = _extract_heredocs(line)
    problems += hd_problems
    try:
        trees = bashlex.parse(line.strip("\n")) if line.strip() else []
    except Exception as e:  # bashlex raises its own error types
        return Parsed([], [f"cannot parse: {e}"])
    for t in trees:
        _visit(t, cmds, problems)
    for c in cmds:
        for r in c.redirects:
            if r.type == "<" and r.target in bodies:
                body, quoted = bodies[r.target]
                r.type, r.heredoc = "<<", body
                r.target = None
                if not quoted and ("$" in body or "`" in body):
                    problems.append("unquoted heredoc containing $ or ` (expansion); quote the delimiter: <<'EOF'")
    if not cmds and not problems:
        problems.append("empty command")
    return Parsed(cmds, problems)


def _visit(node, out: list[SimpleCommand], problems: list[str]) -> None:
    k = node.kind
    if k == "list":
        for p in node.parts:
            if p.kind == "operator":
                if p.op == "&":
                    problems.append("background job (&)")
                continue
            _visit(p, out, problems)
    elif k == "pipeline":
        group = []
        for p in node.parts:
            if p.kind == "pipe":
                if p.pipe != "|":
                    problems.append(f"pipe type {p.pipe}")
                continue
            before = len(out)
            _visit(p, out, problems)
            group.extend(out[before:])
        for i, c in enumerate(group):
            c.piped_in = i > 0
            c.piped_out = i < len(group) - 1
    elif k == "command":
        out.append(_command(node, problems))
    elif k == "compound":
        problems.append("subshell, group or loop")
    elif k == "function":
        problems.append("function definition")
    else:
        problems.append(f"unsupported shell construct: {k}")


def _check_word(w, problems: list[str]) -> None:
    for p in getattr(w, "parts", None) or []:
        if p.kind == "commandsubstitution":
            problems.append(f"command substitution in {w.word!r}")
        elif p.kind == "processsubstitution":
            problems.append(f"process substitution in {w.word!r}")
        elif p.kind == "parameter":
            problems.append(f"variable expansion in {w.word!r}")
        elif p.kind == "tilde":
            problems.append(f"tilde expansion in {w.word!r} (use a full path)")


def _command(node, problems: list[str]) -> SimpleCommand:
    argv: list[str] = []
    redirects: list[Redirect] = []
    for p in node.parts:
        if p.kind == "word":
            _check_word(p, problems)
            argv.append(p.word)
        elif p.kind == "assignment":
            problems.append(f"environment assignment {p.word.split('=')[0]}=...")
        elif p.kind == "redirect":
            target = None
            heredoc = None
            out = getattr(p, "output", None)
            if out is not None:
                if isinstance(out, int):
                    target = str(out)
                else:
                    _check_word(out, problems)
                    target = out.word
            hd = getattr(p, "heredoc", None)
            if hd is not None:
                lines = hd.value.split("\n")
                # bashlex includes the closing delimiter line
                if lines and target is not None and lines[-1].strip() == target.strip("'\""):
                    lines = lines[:-1]
                heredoc = "\n".join(lines) + "\n"
                if target and not (target.startswith("'") or target.startswith('"')) and "$" in heredoc:
                    problems.append("unquoted heredoc containing $ (expansion)")
            fd = getattr(p, "input", None)
            redirects.append(Redirect(type=p.type, target=target, fd=fd if isinstance(fd, int) else None, heredoc=heredoc))
        else:
            problems.append(f"unsupported part: {p.kind}")
    sudo = False
    if argv and argv[0] == "sudo":
        sudo = True
        argv = argv[1:]
        while argv and argv[0].startswith("-"):
            if argv[0] in ("-n", "--non-interactive"):
                argv = argv[1:]
                continue
            problems.append(f"sudo option {argv[0]} not allowed")
            argv = argv[1:]
        if not argv:
            problems.append("sudo with no command")
    return SimpleCommand(argv=argv, sudo=sudo, redirects=redirects)

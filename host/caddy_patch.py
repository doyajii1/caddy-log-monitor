#!/usr/bin/env python3
"""Wire the blocklist into chosen Caddyfile site blocks. Never edits the input file.

For each SELECTED site block:
  1. `import blocklist` is added as the first directive.
  2. If the site has no logging of its own (no `log` directive, and no imported
     snippet that contains one), a `log` block writing JSON to
     /var/log/caddy/<name>.log (mode 0640, rolled files uncompressed) is added.
Plus `import /etc/caddy/blocklist/blocked.caddy` at the top, once, if any site is selected.

For each site that is NOT selected, whatever this tool added is removed again.
Every line the tool inserts ends with the marker `# clm-managed`, so removal is exact
and never touches your own lines. (`import blocklist` and the top-level import are
also recognised without the marker, for files patched by older versions.)

Anything the tool does not understand stops it with exit code 2.

Usage:
  caddy_patch.py list  INPUT                 # TSV: host, selected(0/1), own_logging(0/1)
  caddy_patch.py apply INPUT OUTPUT [HOST..] # HOST.. = the sites that should be monitored
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass

BLOCK_IMPORT = "import /etc/caddy/blocklist/blocked.caddy"
SNIPPET_IMPORT = "import blocklist"
MARKER = "# clm-managed"
MARKED = re.compile(r"\s" + re.escape(MARKER) + r"\s*$")
LOG_DIR = "/var/log/caddy"


class PatchError(Exception):
    pass


def _strip_comment(line: str) -> str:
    out, quoted = [], False
    for ch in line:
        if ch == '"':
            quoted = not quoted
        if ch == "#" and not quoted:
            break
        out.append(ch)
    return "".join(out)


def _brace_delta(text: str) -> int:
    quoted, delta = False, 0
    for ch in text:
        if ch == '"':
            quoted = not quoted
        elif not quoted:
            if ch == "{":
                delta += 1
            elif ch == "}":
                delta -= 1
    return delta


def _mark(line: str) -> str:
    return f"{line} {MARKER}"


def _is_marked(line: str) -> bool:
    return bool(MARKED.search(line))


@dataclass
class Block:
    header: int    # index of the header line
    close: int     # index of the closing brace line
    hosts: list[str]
    snippet: str | None = None   # name, when this is a (snippet) block


def _header_tokens(header: str) -> list[str]:
    text = _strip_comment(header).rstrip()
    text = text[:-1].rstrip() if text.endswith("{") else text
    return text.replace(",", " ").split()


def _normalise_host(part: str) -> str:
    host = part.split("://", 1)[-1].split("/", 1)[0]
    host = host[:-4] if host.endswith(":443") else host
    return host.lower()


def find_blocks(lines: list[str]) -> list[Block]:
    """Top-level blocks: site blocks (with hosts) and snippet blocks."""
    blocks: list[Block] = []
    depth = 0
    open_at: int | None = None
    for i, raw in enumerate(lines):
        code = _strip_comment(raw)
        if depth == 0 and open_at is None and code.rstrip().endswith("{"):
            open_at = i
        depth += _brace_delta(code)
        if depth < 0:
            raise PatchError(f"line {i + 1}: unbalanced '}}'")
        if depth == 0 and open_at is not None:
            tokens = _header_tokens(lines[open_at])
            if len(tokens) == 1 and tokens[0].startswith("(") and tokens[0].endswith(")"):
                blocks.append(Block(open_at, i, [], snippet=tokens[0][1:-1]))
            elif tokens:   # an empty header is the global options block
                hosts = [_normalise_host(t) for t in tokens]
                blocks.append(Block(open_at, i, hosts))
            open_at = None
    if depth != 0:
        raise PatchError("unbalanced braces in Caddyfile")
    return blocks


def _children(lines: list[str], block: Block) -> list[tuple[int, str]]:
    """Directive lines directly inside a block (depth 1), as (index, code)."""
    result, depth = [], 1
    for i in range(block.header + 1, block.close):
        code = _strip_comment(lines[i])
        if depth == 1 and code.strip():
            result.append((i, code))
        depth += _brace_delta(code)
    return result


def _first_word(code: str) -> str:
    parts = code.split()
    return parts[0] if parts else ""


def _logging_snippets(lines: list[str], blocks: list[Block]) -> dict[str, bool]:
    """snippet name -> whether that snippet contains a `log` directive."""
    names: dict[str, bool] = {}
    for b in blocks:
        if b.snippet:
            names[b.snippet] = any(_first_word(c) == "log" for _, c in _children(lines, b))
    return names


def _imports_logging(name: str, snippets: dict[str, bool]) -> bool:
    """Does `import <name>` bring in logging? Unknown snippets (defined in another
    file) are assumed to log, so this tool never adds a second log block to them."""
    if name == "blocklist":
        return False
    if name not in snippets:
        return True
    return snippets[name]


def _own_logging(lines: list[str], site: Block, snippets: dict[str, bool]) -> bool:
    """True if the site logs by something other than lines this tool added."""
    for i, code in _children(lines, site):
        if _is_marked(lines[i]):
            continue
        words = code.split()
        if words[0] == "log":
            return True
        if words[0] == "import" and len(words) > 1 and _imports_logging(words[1], snippets):
            return True
    return False


def _sites(blocks: list[Block]) -> list[Block]:
    return [b for b in blocks if b.snippet is None]


def _log_names(selected: list[Block]) -> dict[str, str]:
    """host -> log file name: first label, or the full host if two labels collide."""
    def clean(s: str) -> str:
        return re.sub(r"[^a-z0-9_-]+", "-", s.lower()).strip("-") or "site"

    labels = {b.hosts[0]: clean(b.hosts[0].split(".")[0]) for b in selected}
    counts: dict[str, int] = {}
    for v in labels.values():
        counts[v] = counts.get(v, 0) + 1
    return {h: (v if counts[v] == 1 else clean(h)) + ".log" for h, v in labels.items()}


def list_sites(text: str) -> list[tuple[str, bool, bool]]:
    lines = text.splitlines()
    blocks = find_blocks(lines)
    snippets = _logging_snippets(lines, blocks)
    out = []
    for site in _sites(blocks):
        managed = any(c.strip() == SNIPPET_IMPORT for _, c in _children(lines, site))
        out.append((site.hosts[0], managed, _own_logging(lines, site, snippets)))
    return out


def patch(text: str, selected: set[str]) -> str:
    lines = text.splitlines()
    blocks = find_blocks(lines)
    sites = _sites(blocks)
    snippets = _logging_snippets(lines, blocks)

    wanted = {h.lower() for h in selected}
    known = {s.hosts[0] for s in sites}
    unknown = wanted - known
    if unknown:
        raise PatchError(f"site block not found for: {', '.join(sorted(unknown))}")

    log_names = _log_names([s for s in sites if s.hosts[0] in wanted])

    # Work from the bottom up so earlier indexes stay valid.
    for site in sorted(sites, key=lambda s: s.header, reverse=True):
        host = site.hosts[0]
        children = _children(lines, site)

        if host not in wanted:
            drop = {i for i in range(site.header + 1, site.close) if _is_marked(lines[i])}
            drop |= {i for i, c in children if c.strip() == SNIPPET_IMPORT}
            for i in sorted(drop, reverse=True):
                del lines[i]
            continue

        indent = "\t"
        for _, code in children:
            indent = code[: len(code) - len(code.lstrip())] or "\t"
            break
        directives = [c.strip() for _, c in children]

        additions: list[str] = []
        if SNIPPET_IMPORT not in directives:
            additions.append(_mark(f"{indent}{SNIPPET_IMPORT}"))
        has_log = any(_first_word(d) == "log" for d in directives) or any(
            _first_word(d) == "import" and len(d.split()) > 1
            and _imports_logging(d.split()[1], snippets)
            for d in directives
        )
        if not has_log:
            name = log_names[host]
            additions += [_mark(l) for l in (
                f"{indent}log {{",
                f"{indent}\toutput file {LOG_DIR}/{name} {{",
                f"{indent}\t\tmode 0640",
                f"{indent}\t\troll_uncompressed",
                f"{indent}\t}}",
                f"{indent}\tformat json",
                f"{indent}}}",
            )]
        if additions:
            lines[site.header + 1:site.header + 1] = additions

    return _fix_top_import("\n".join(lines) + "\n", bool(wanted))


def _fix_top_import(text: str, want: bool) -> str:
    lines = text.splitlines()
    idx = [i for i, l in enumerate(lines) if _strip_comment(l).strip() == BLOCK_IMPORT]
    if want and not idx:
        lines[0:0] = [_mark(BLOCK_IMPORT), ""]
    elif not want and idx:
        for i in reversed(idx):
            del lines[i]
            if i < len(lines) and not lines[i].strip() and (i == 0 or not lines[i - 1].strip()):
                del lines[i]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 3 and argv[1] == "list":
            with open(argv[2], encoding="utf-8") as f:
                for host, managed, own in list_sites(f.read()):
                    print(f"{host}\t{int(managed)}\t{int(own)}")
            return 0
        if len(argv) >= 4 and argv[1] == "apply":
            with open(argv[2], encoding="utf-8") as f:
                out = patch(f.read(), set(argv[4:]))
            with open(argv[3], "w", encoding="utf-8") as f:
                f.write(out)
            return 0
    except (OSError, PatchError) as exc:
        print(f"caddy_patch: {exc}", file=sys.stderr)
        return 2
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

#!/usr/bin/env python3
"""render_currently — regenerate the homepage "Currently" panel from the radar board.

The panel (#currently in index.html) shows `systemctl status currently`
output: two or three systemd-style work lines plus the final
location.service city line. Until now those work lines were hand-written
by whoever refreshed the page, so the panel and the radar board said the
same thing in two places and drifted. This tool makes the board the one
source: it renders the work lines from the board's In progress and
Proposed rows and rewrites them into the page.

Mapping (AGENTS.md's panel shape, mechanical):
  In progress row  ->  <repo>.service   active (running)
  Proposed row     ->  <repo>.timer     active (waiting)
Rows carrying a SHIPPED / SKIPPED / RECORDED DONE stamp and rows whose
title has no "repo — " prefix are skipped (noted on stderr). One line
per repo — a unit never repeats — and at most --max-lines (default 3)
work lines, In-progress rows first, then Proposed rows in board order.

The owner's 2026-09-12 panel caps are enforced here rather than by
whoever is editing: every open row's term-desc (its title's idea phrase)
must fit --max-desc-chars (default 160) or the render fails naming the
row — a row that can never appear on the panel within the cap is a
board problem, not an editing problem.

The location.service line is preserved byte-for-byte (this tool
preserves it, it does not invent it), and the command line, closing
prompt and window chrome are never touched. Deterministic: running it
twice produces a byte-identical file, and a page already up to date is
not rewritten.

Dev-time tool: run `python3 tools/render_currently.py` from the repo
after changing the board (the default board is the sibling radar
checkout, ../radar/IDEAS.md; pass --board to point elsewhere). The daily
devlog job runs it as part of the portfolio refresh.

Exit codes: 0 rendered (or already up to date); 1 a named fault —
over-cap row, empty board, missing location line, a page shape this
tool does not model, unreadable input — and nothing is written.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_BOARD = REPO.parent / "radar" / "IDEAS.md"
DEFAULT_PAGE = REPO / "index.html"

DEFAULT_MAX_DESC_CHARS = 160  # owner directive 2026-09-12
DEFAULT_MAX_LINES = 3         # AGENTS.md: "two or three work units"

# board repo prefixes -> the unit-name half of the panel line
REPO_ALIASES = {
    "cluster": "cluster-prototype",
    "pkia.github.io": "personal-website",
}

# a ledger stamp inside a row's text: the row is history, not open work
STAMP_RE = re.compile(r"\*\*\s*(?:shipped|skipped|recorded\s+done)\b", re.I)
TITLE_RE = re.compile(r"\*\*(.+?)\*\*")
SECTION_RE = re.compile(r"^##\s+(.+?)\s*$")
BULLET_RE = re.compile(r"^-\s+")

UL_RE = re.compile(
    r"(?P<indent>[ \t]*)<ul class=\"term-out\">\n(?P<body>.*?)\n(?P=indent)</ul>",
    re.S,
)
ITEM_RE = re.compile(r"<li>.*?</li>", re.S)


class Fault(Exception):
    """A named fault: exit 1, nothing written."""


class Row:
    def __init__(self, section, title):
        self.section = "in-progress" if section == "In progress" else "proposed"
        self.title = title
        repo, desc = title.split(" — ", 1)
        self.repo = self._slug(repo.strip())
        self.desc = desc.strip()

    @staticmethod
    def _slug(prefix):
        slug = REPO_ALIASES.get(prefix.lower(), prefix.lower())
        return re.sub(r"[^a-z0-9]+", "-", slug).strip("-")

    @property
    def unit(self):
        return self.repo + (".service" if self.section == "in-progress" else ".timer")

    @property
    def state(self):
        return "running" if self.section == "in-progress" else "waiting"


def parse_board(text):
    """-> (in_progress_rows, proposed_rows, stamped, prefixless) with stamps
    counted and prefixless titles noted on stderr."""
    sections = {}
    current = None
    block = []

    def flush():
        if current in ("In progress", "Proposed") and block:
            sections.setdefault(current, []).append(list(block))
        block.clear()

    for line in text.split("\n"):
        m = SECTION_RE.match(line)
        if m:
            flush()
            current = m.group(1)
            continue
        if not line.strip():
            flush()
            continue
        if BULLET_RE.match(line):
            flush()  # a bullet always starts a new row block
        block.append(line)
    flush()

    rows, stamped, prefixless = {"In progress": [], "Proposed": []}, 0, 0
    for section, blocks in sections.items():
        for blk in blocks:
            if not BULLET_RE.match(blk[0]):
                continue  # prose (e.g. the "(none …)" placeholder), not a row
            joined = " ".join(part.strip() for part in blk if part.strip())
            title = TITLE_RE.search(joined)
            if not title:
                continue
            if STAMP_RE.search(joined):
                stamped += 1
                continue
            if " — " not in title.group(1):
                prefixless += 1
                print(f"note: skipping row without a repo prefix: {title.group(1)}",
                      file=sys.stderr)
                continue
            rows[section].append(Row(section, title.group(1)))
    return rows["In progress"], rows["Proposed"], stamped, prefixless


def check_desc_caps(rows, cap):
    for row in rows:
        if len(row.desc) > cap:
            raise Fault(
                f'board row "{row.title}" needs a {len(row.desc)}-character '
                f"term-desc, over the {cap}-character cap — shorten the row's "
                "title on the board or pass --max-desc-chars"
            )


def select_lines(in_progress, proposed, max_lines):
    lines, seen = [], set()
    for row in in_progress + proposed:
        if row.repo in seen or not row.repo:
            continue
        seen.add(row.repo)
        lines.append(row)
        if len(lines) >= max_lines:
            break
    return lines


def render_item(li_indent, span_indent, row):
    desc = html.escape(row.desc, quote=False)
    return (
        f"{li_indent}<li>\n"
        f'{span_indent}<span class="term-dot" aria-hidden="true"></span>\n'
        f'{span_indent}<span class="term-unit">{row.unit}</span>\n'
        f'{span_indent}<span class="term-state {row.state}">active ({row.state})</span>\n'
        f'{span_indent}<span class="term-desc">{desc}</span>\n'
        f"{li_indent}</li>"
    )


def render_panel(page_text, lines, page_path):
    """-> new page text; raises Fault on any shape the tool does not model."""
    uls = list(UL_RE.finditer(page_text))
    if len(uls) != 1:
        raise Fault(
            f'expected exactly one <ul class="term-out"> in {page_path}, '
            f"found {len(uls)}"
        )
    m = uls[0]
    body = m.group("body")
    indent = m.group("indent")
    li_indent, span_indent = indent + "  ", indent + "    "

    items = ITEM_RE.findall(body)
    residue = body
    for item in items:
        residue = residue.replace(item, "", 1)
    if residue.strip():
        raise Fault(
            f"the term-out list in {page_path} holds content this tool does "
            "not model (text outside <li> items) — refusing to rewrite it"
        )
    location = [item for item in items if '<span class="term-unit">location.service</span>' in item]
    if len(location) != 1:
        raise Fault(
            f"expected exactly one location.service line in the panel of "
            f"{page_path}, found {len(location)} — this tool preserves that "
            "line, it does not invent it"
        )

    rendered = [render_item(li_indent, span_indent, row) for row in lines]
    rendered.append(li_indent + location[0])
    new_ul = (
        f'{indent}<ul class="term-out">\n' + "\n".join(rendered) + f"\n{indent}</ul>"
    )
    return page_text[: m.start()] + new_ul + page_text[m.end() :]


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Render the homepage Currently panel from the radar board."
    )
    ap.add_argument("--board", default=str(DEFAULT_BOARD), help="path to IDEAS.md")
    ap.add_argument("--page", default=str(DEFAULT_PAGE), help="path to index.html")
    ap.add_argument(
        "--max-desc-chars", type=int, default=DEFAULT_MAX_DESC_CHARS,
        help="cap on each term-desc (default 160, owner directive 2026-09-12)",
    )
    ap.add_argument(
        "--max-lines", type=int, default=DEFAULT_MAX_LINES,
        help="work lines to render (default 3, AGENTS.md's two-or-three)",
    )
    ap.add_argument("--dry-run", action="store_true", help="render nothing, report")
    args = ap.parse_args(argv)

    try:
        if args.max_desc_chars <= 0:
            raise Fault("--max-desc-chars must be greater than zero")
        if args.max_lines < 1:
            raise Fault("--max-lines must be at least one")

        board_path, page_path = Path(args.board), Path(args.page)
        try:
            board_text = board_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise Fault(f"cannot read the board: {board_path} ({exc.strerror})")
        try:
            page_text = page_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise Fault(f"cannot read the page: {page_path} ({exc.strerror})")

        in_progress, proposed, stamped, prefixless = parse_board(board_text)
        check_desc_caps(in_progress + proposed, args.max_desc_chars)
        lines = select_lines(in_progress, proposed, args.max_lines)
        if not lines:
            raise Fault(
                f"no open rows on the board ({stamped} stamped, "
                f"{prefixless} prefixless row(s) skipped) — the panel would "
                f"render no work lines; not writing {page_path}"
            )

        new_text = render_panel(page_text, lines, page_path)
        running = sum(1 for row in lines if row.state == "running")
        waiting = len(lines) - running
        tally = (
            f"{len(lines)} line(s) — {running} running, {waiting} waiting — "
            f"from {board_path}"
        )
        tail = f"; {stamped} stamped, {prefixless} prefixless row(s) skipped"

        if args.dry_run:
            print(f"dry-run: would render {tally} into {page_path}{tail}")
            return 0
        if new_text == page_text:
            print(f"up to date — {tally} already on the page; no write{tail}")
            return 0

        tmp = page_path.with_name(page_path.name + ".tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, page_path)
        print(
            f"rendered {tally} into {page_path}; location line preserved{tail}"
        )
        return 0
    except Fault as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

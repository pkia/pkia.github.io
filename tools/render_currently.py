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

`--check` renders in memory and compares against the page without ever
writing: an up-to-date page exits 0; a page that has drifted from the
board exits 1 naming each drifted unit line (unit, expected vs on-page
state/description), so a forgotten daily refresh fails loudly instead
of showing a stale panel that looks current.

The board is only trusted when its checkout is level with its remote:
before writing, the board file at HEAD is compared with the same file
at the remote tip (a fetch first, so the comparison is against what the
remote holds now) — a board that differs there fails the render naming
both commit shas and writes nothing, because a checkout left behind its
remote would put stale work lines on the live homepage while looking
current. When the check cannot run (not a checkout, no reachable
remote, offline) the render proceeds from the local board and says so
on stderr.

Dev-time tool: run `python3 tools/render_currently.py` from the repo
after changing the board (the default board is the sibling radar
checkout, ../radar/IDEAS.md; pass --board to point elsewhere). The daily
devlog job runs it as part of the portfolio refresh.

Exit codes: 0 rendered (or already up to date, or --check found no
drift); 1 a named fault — over-cap row, empty board, missing location
line, a page shape this tool does not model, unreadable input, a board
not level with its remote — and nothing is written; in --check mode a
page that drifted from the board is also exit 1, naming each drifted
unit line, and still nothing is written.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_BOARD = REPO.parent / "radar" / "IDEAS.md"
DEFAULT_PAGE = REPO / "index.html"

DEFAULT_MAX_DESC_CHARS = 160  # owner directive 2026-09-12
DEFAULT_MAX_LINES = 3         # AGENTS.md: "two or three work units"
FETCH_TIMEOUT_S = 30           # the remote check never hangs the render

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
UNIT_SPAN_RE = re.compile(r'<span class="term-unit">(.*?)</span>', re.S)
STATE_SPAN_RE = re.compile(r'<span class="term-state[^"]*">(.*?)</span>', re.S)
DESC_SPAN_RE = re.compile(r'<span class="term-desc">(.*?)</span>', re.S)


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


# ------------------------------------------------- the stale-board guard

def _git(root, *args, timeout=None):
    """Run one git verb quietly; -> CompletedProcess, or None on timeout."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired:
        return None


def check_board_fresh(board_path):
    """Refuse to render a board whose checkout is not level with its remote.

    The panel is public: a board checkout left behind its remote would put
    stale work lines on the live homepage while looking current. Before
    anything is written, the board file at HEAD is compared with the same
    file at the remote tip (origin/<branch> after a fetch) — differing
    blobs are a Fault naming both commit shas, and nothing is written.
    Disagreement fails closed in both directions: a checkout *ahead* of
    its remote renders board state the published board does not hold,
    which is the same drift read from the other side.

    When the check cannot run — not a git checkout, no reachable remote,
    a detached HEAD, a board file not tracked at both refs — the render
    proceeds from the local board and says so on stderr: a warning,
    never a silent pass. A remote that is merely *ahead in other files*
    (the board blob itself identical) also proceeds, with a note.
    """
    r = _git(board_path.parent, "rev-parse", "--show-toplevel")
    if r is None or r.returncode != 0:
        print(f"note: {board_path} is not inside a git checkout — the board "
              "was not checked against a remote", file=sys.stderr)
        return
    root = Path(r.stdout.strip())

    r = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    branch = r.stdout.strip() if r is not None and r.returncode == 0 else ""
    if not branch or branch == "HEAD":
        print(f"note: the board's checkout ({root}) has a detached HEAD — "
              "the board was not checked against a remote", file=sys.stderr)
        return

    r = _git(root, "fetch", "origin", timeout=FETCH_TIMEOUT_S)
    if r is None or r.returncode != 0:
        if r is None:
            reason = f"fetch timed out after {FETCH_TIMEOUT_S} s"
        else:
            lines = [ln for ln in r.stderr.splitlines() if ln.strip()]
            reason = lines[0].strip() if lines else "fetch failed"
        print(f"note: remote 'origin' unreachable ({reason}) — the board was "
              "not checked against it; rendering from the local checkout",
              file=sys.stderr)
        return

    remote_ref = f"origin/{branch}"
    local, remote = _git(root, "rev-parse", "HEAD"), _git(root, "rev-parse", remote_ref)
    if local is None or remote is None or local.returncode != 0 or remote.returncode != 0:
        print(f"note: no {remote_ref} ref after fetch — the board was not "
              "checked against a remote", file=sys.stderr)
        return
    local_sha, remote_sha = local.stdout.strip(), remote.stdout.strip()
    if local_sha == remote_sha:
        return  # level with the remote — render as today

    rel = os.path.relpath(board_path, root)
    blob_local = _git(root, "rev-parse", f"HEAD:{rel}")
    blob_remote = _git(root, "rev-parse", f"{remote_ref}:{rel}")
    if (blob_local is None or blob_remote is None
            or blob_local.returncode != 0 or blob_remote.returncode != 0):
        print(f"note: the board file is not tracked at both HEAD and "
              f"{remote_ref} — not comparable; rendering from the local "
              "checkout", file=sys.stderr)
        return
    if blob_local.stdout.strip() == blob_remote.stdout.strip():
        print(f"note: HEAD {local_sha[:12]} != {remote_ref} "
              f"{remote_sha[:12]}, but the board file is identical at both "
              "— rendering", file=sys.stderr)
        return

    raise Fault(
        f"the board at {board_path} is not level with its remote — HEAD "
        f"{local_sha} vs {remote_ref} {remote_sha}, and the board file "
        "differs between them: a checkout left behind its remote would put "
        "stale work lines on the page while looking current. Fetch or pull "
        "the board's checkout (or push the local board) and re-run; "
        "nothing was written."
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


def _item_summary(item):
    """-> (unit, state, desc) readable from one rendered panel <li>."""
    unit = UNIT_SPAN_RE.search(item)
    state = STATE_SPAN_RE.search(item)
    desc = DESC_SPAN_RE.search(item)
    unit_txt = unit.group(1) if unit else "(unparsed item)"
    state_txt = state.group(1) if state else "?"
    desc_txt = html.unescape(desc.group(1)) if desc else item.strip()
    return unit_txt, state_txt, desc_txt


def _panel_items(page_text, page_path):
    uls = list(UL_RE.finditer(page_text))
    if len(uls) != 1:
        raise Fault(
            f'expected exactly one <ul class="term-out"> in {page_path}, '
            f"found {len(uls)}"
        )
    return ITEM_RE.findall(uls[0].group("body"))


def describe_drift(current_text, expected_text, page_path):
    """-> list of one-line drift reports, each naming the drifted unit line.

    Compares the panel <li> items on the page against the items the board
    renders, aligning by unit name so an inserted line names only itself.
    Empty list means the page is up to date.
    """
    current = _panel_items(current_text, page_path)
    expected = _panel_items(expected_text, page_path)
    cur_by_unit, exp_by_unit = {}, {}
    for raw in expected:
        exp_by_unit.setdefault(_item_summary(raw)[0], []).append(raw)
    for raw in current:
        cur_by_unit.setdefault(_item_summary(raw)[0], []).append(raw)
    cur_raws, exp_raws = set(current), set(expected)

    drift = []
    for idx, raw in enumerate(expected, 1):
        if raw in cur_raws:
            continue
        unit = _item_summary(raw)[0]
        if unit in cur_by_unit:
            cur_raw = next(
                (r for r in cur_by_unit[unit] if r not in exp_raws),
                cur_by_unit[unit][0],
            )
            eu, es, ed = _item_summary(raw)
            cu, cs, cd = _item_summary(cur_raw)
            if es != cs or ed != cd:
                drift.append(
                    f'line {idx} {eu}: expected {es} "{ed}", '
                    f'page has {cs} "{cd}"'
                )
            else:
                drift.append(
                    f"line {idx} {eu}: the unit line's markup differs from "
                    "the board's rendering"
                )
        else:
            _, es, ed = _item_summary(raw)
            drift.append(
                f'line {idx} {unit}: missing from the page — board expects '
                f'{es} "{ed}"'
            )
    for idx, raw in enumerate(current, 1):
        if raw in exp_raws:
            continue
        unit = _item_summary(raw)[0]
        if unit in exp_by_unit:
            continue  # already reported against the expected line
        _, cs, cd = _item_summary(raw)
        drift.append(
            f'line {idx} {unit}: on the page ({cs} "{cd}") but not '
            "produced by the board"
        )
    if not drift:
        # same items but different bytes: ordering or surrounding markup
        for idx, (exp, cur) in enumerate(zip(expected, current), 1):
            if exp != cur:
                unit = _item_summary(exp)[0]
                drift.append(
                    f"line {idx} {unit}: unit line out of place or differs "
                    "in markup from the board's rendering"
                )
    return drift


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
    ap.add_argument(
        "--check", action="store_true",
        help="compare the rendered panel against the page; exit 1 on drift, "
             "never write",
    )
    args = ap.parse_args(argv)

    try:
        if args.check and args.dry_run:
            raise Fault("--check and --dry-run are mutually exclusive — pick one")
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

        # the stale-board guard: refuse before anything is written when the
        # board's checkout disagrees with its remote (fetch, compare blobs)
        check_board_fresh(board_path)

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

        if args.check:
            if new_text == page_text:
                print(f"check: up to date — {tally} already on the page; no write{tail}")
                return 0
            drift = describe_drift(page_text, new_text, page_path)
            print(
                f"FAIL: {page_path} has drifted from the board — "
                f"{len(drift)} panel line(s) out of date; nothing written:",
                file=sys.stderr,
            )
            for line in drift:
                print(f"  {line}", file=sys.stderr)
            return 1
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

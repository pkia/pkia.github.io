"""tests for tools/render_currently.py — the "Currently" panel, generated
from the radar board instead of hand-written.

The panel's owner caps (2026-09-12: one clause-style term-desc, max ~160
characters; two or three work units plus the final location.service
line) become the script's contract: an over-cap board row fails the
render naming the row, the location line is preserved byte-for-byte,
the command line / closing prompt / window chrome are never touched,
and a second run writes a byte-identical file.

Every test drives the real CLI in a subprocess (sys.executable, absolute
paths — PATH-independent), against fixture boards shaped like the real
IDEAS.md (wrapped rows, effort tags, SHIPPED/SKIPPED stamps) and fixture
pages shaped like the real panel.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "render_currently.py"


# ---------------------------------------------------------------- fixtures

PAGE_HEAD = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n<head>\n'
    '  <link rel="stylesheet" href="/styles.css?v=3" />\n'
    '  <link rel="icon" href="/favicon.svg" />\n'
    "</head>\n<body>\n"
    '<main>\n<section id="about">\n'
)
PAGE_TAIL = "</section>\n</main>\n</body>\n</html>\n"

PANEL_AROUND = (
    '            <div class="panel terminal" id="currently" aria-label="What I\'m currently working on">\n'
    '              <div class="terminal-bar">\n'
    '                <span class="terminal-dots" aria-hidden="true"><i></i><i></i><i></i></span>\n'
    '                <span class="terminal-title">ev@pi5: ~</span>\n'
    "                <span aria-hidden=\"true\"></span>\n"
    "              </div>\n"
    '              <div class="terminal-body">\n'
    '                <p class="term-line term-cmd">\n'
    '                  <span class="term-prompt" aria-hidden="true">ev@pi5:~$</span>\n'
    '                  <span class="term-type" style="--term-ch:26">systemctl status currently</span>\n'
    "                </p>\n"
    '                <ul class="term-out">\n'
    "{items}\n"
    "                </ul>\n"
    '                <p class="term-line term-last" aria-hidden="true">\n'
    '                  <span class="term-prompt">ev@pi5:~$</span>\n'
    "                </p>\n"
    "              </div>\n"
    "            </div>\n"
)


def panel_item(unit, state, desc):
    cls = {"waiting": "waiting", "running": "running", "permanent": "permanent"}[state]
    return (
        "                  <li>\n"
        '                    <span class="term-dot" aria-hidden="true"></span>\n'
        f'                    <span class="term-unit">{unit}</span>\n'
        f'                    <span class="term-state {cls}">active ({state})</span>\n'
        f'                    <span class="term-desc">{desc}</span>\n'
        "                  </li>"
    )


DEFAULT_ITEMS = [
    panel_item("devlog.timer", "waiting",
               "Daily 07:00 post — on time again this morning"),
    panel_item("streamhub-api.service", "running",
               "Private IPTV for the tailnet and LAN"),
    panel_item("location.service", "permanent", "Ireland — remote-friendly"),
]


def page(items=None):
    items = DEFAULT_ITEMS if items is None else items
    body = PANEL_AROUND.replace("{items}", "\n".join(items))
    return PAGE_HEAD + body + PAGE_TAIL


def board(proposed=(), in_progress=()):
    """A board shaped like the real IDEAS.md: wrapped rows, tags, stamps."""
    out = ["# Radar — idea board", "", "## Proposed", ""]
    for row in proposed:
        out += [row, ""]
    out += ["## In progress", ""]
    if in_progress:
        for row in in_progress:
            out += [row, ""]
    else:
        out += ["*(none — fixture placeholder.)*", ""]
    out += ["## Done", "", "- nothing here"]
    return "\n".join(out) + "\n"


def row(repo, idea, tag="S; new in posts/x.html", body="body prose wrapped\n  over two lines"):
    return f"- **{repo} — {idea}** *({tag})* — {body}"


def run_tool(board_path, page_path, *extra):
    return subprocess.run(
        [sys.executable, str(TOOL),
         "--board", str(board_path), "--page", str(page_path), *extra],
        capture_output=True, text=True,
    )


def term_out_of(page_text):
    """The bytes between <ul class="term-out"> and its </ul>."""
    start = page_text.index('<ul class="term-out">')
    end = page_text.index("</ul>", start)
    return page_text[start:end + len("</ul>")]


# ------------------------------------------------------------------ tests

def test_renders_board_rows_and_preserves_the_location_line(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[
        row("pi-cicd", "put the freshness verdict on the console page"),
        row("personal-website", "generate the Currently panel from the board"),
        row("radar", "make the board refuse a row it can never ship"),
        row("switch-l4t-gpu", "give the GPU numbers a baseline to defend"),
    ]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 0, r.stderr
    out = p.read_text(encoding="utf-8")
    # three work lines, in board order, waiting (Proposed), .timer units
    assert term_out_of(out) == (
        '<ul class="term-out">\n'
        + panel_item("pi-cicd.timer", "waiting", "put the freshness verdict on the console page") + "\n"
        + panel_item("personal-website.timer", "waiting", "generate the Currently panel from the board") + "\n"
        + panel_item("radar.timer", "waiting", "make the board refuse a row it can never ship") + "\n"
        + panel_item("location.service", "permanent", "Ireland — remote-friendly")
        + "\n                </ul>"
    )
    # the fourth open row never renders (cap of three)
    assert "baseline to defend" not in out
    # the hand-written work lines are gone — the board owns the work lines now
    assert "devlog.timer" not in out and "streamhub-api.service" not in out
    # chrome untouched: everything outside the list is byte-identical
    orig = page()
    assert out[:orig.index('<ul class="term-out">')] == orig[:orig.index('<ul class="term-out">')]
    i_out, i_orig = out.index("</ul>"), orig.index("</ul>")
    assert out[i_out:] == orig[i_orig:]
    assert "3 line(s)" in r.stdout


def test_in_progress_renders_running_before_proposed(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(
        proposed=[
            row("cluster-prototype", "restart the coordinator and prove the counter moves"),
            row("pi-cicd", "deploy the fingerprint demo like everything else"),
            row("personal-website", "give the 16 findings reasons"),
        ],
        in_progress=[
            row("radar", "generate the Currently panel from the board",
                tag="picked 2026-12-20", body="repo ~/personal-website, branch master"),
        ],
    ), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 0, r.stderr
    out = term_out_of(p.read_text(encoding="utf-8"))
    assert panel_item("radar.service", "running", "generate the Currently panel from the board") in out
    assert panel_item("cluster-prototype.timer", "waiting", "restart the coordinator and prove the counter moves") in out
    assert panel_item("pi-cicd.timer", "waiting", "deploy the fingerprint demo like everything else") in out
    # cap of three work lines: the fourth open row is dropped
    assert "give the 16 findings reasons" not in out
    # the In-progress row comes first
    assert out.index("radar.service") < out.index("cluster-prototype.timer") < out.index("pi-cicd.timer")


def test_editing_a_board_row_changes_the_regenerated_panel(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("pi-cicd", "one idea")]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")
    assert run_tool(b, p).returncode == 0
    first = p.read_text(encoding="utf-8")

    b.write_text(board(proposed=[row("pi-cicd", "a different idea")]), encoding="utf-8")
    assert run_tool(b, p).returncode == 0
    second = p.read_text(encoding="utf-8")

    assert first != second
    assert "a different idea" in second and "one idea" not in second
    # and the edit changed only that line's desc, nothing else
    assert first.replace("one idea", "a different idea") == second


def test_an_over_cap_description_fails_naming_the_row(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    long_idea = "x" * 200
    b.write_text(board(proposed=[row("pi-cicd", long_idea)]), encoding="utf-8")
    before = page()
    p.write_text(before, encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 1
    assert f'pi-cicd — {long_idea}' in r.stderr
    assert "160" in r.stderr
    assert "term-desc" in r.stderr or "cap" in r.stderr
    # a failed render writes nothing
    assert p.read_text(encoding="utf-8") == before


def test_a_second_run_produces_a_byte_identical_file(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[
        row("pi-cicd", "put the freshness verdict on the console page"),
        row("radar", "make the board refuse a row it can never ship"),
    ]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")
    assert run_tool(b, p).returncode == 0
    first = p.read_bytes()

    r = run_tool(b, p)

    assert r.returncode == 0, r.stderr
    assert p.read_bytes() == first
    assert "no write" in r.stdout or "up to date" in r.stdout


def test_stamped_rows_do_not_render(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[
        "- **pi-cicd — a shipped idea** *(S)* — **SHIPPED 2026-11-03, see Done** (repo `abc1234`)",
        "- **cluster — a skipped idea** *(S)* — **SKIPPED 2026-11-02: out of scope**",
        "- **personal-website — a recorded-done idea** *(S)* — body\n  **RECORDED DONE 2026-10-31** — see Done.",
        "- **radar — an open idea** *(S)* — body",
        "- **project-guard: adopt with a filter** *(S; pi-cicd)* — new in posts/x.html; **shipped 2026-09-11, see Done** (deny-list read at adopt time)",
    ]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 0, r.stderr
    out = term_out_of(p.read_text(encoding="utf-8"))
    assert panel_item("radar.timer", "waiting", "an open idea") in out
    for gone in ("a shipped idea", "a skipped idea", "a recorded-done idea", "adopt with a filter"):
        assert gone not in out
    assert "stamped" in r.stdout


def test_one_line_per_repo_so_no_unit_repeats(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[
        row("pi-cicd", "the first pi-cicd idea"),
        row("pi-cicd", "the second pi-cicd idea"),
        row("radar", "the radar idea"),
    ]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 0, r.stderr
    out = term_out_of(p.read_text(encoding="utf-8"))
    assert "the first pi-cicd idea" in out and "the second pi-cicd idea" not in out
    assert "the radar idea" in out
    assert out.count("pi-cicd.timer") == 1


def test_in_progress_beats_proposed_for_the_same_repo(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(
        proposed=[row("pi-cicd", "the proposed pi-cicd idea"), row("radar", "the radar idea")],
        in_progress=[row("pi-cicd", "the in-flight pi-cicd idea")],
    ), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 0, r.stderr
    out = term_out_of(p.read_text(encoding="utf-8"))
    assert panel_item("pi-cicd.service", "running", "the in-flight pi-cicd idea") in out
    assert "the proposed pi-cicd idea" not in out
    assert "the radar idea" in out


def test_a_missing_location_line_fails_rather_than_being_invented(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("radar", "an open idea")]), encoding="utf-8")
    no_location = page(items=[panel_item("devlog.timer", "waiting", "Daily 07:00 post")])
    p.write_text(no_location, encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 1
    assert "location.service" in r.stderr
    assert p.read_text(encoding="utf-8") == no_location


def test_an_empty_board_refuses_to_render_an_empty_panel(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[
        "- **pi-cicd — a shipped idea** *(S)* — **SHIPPED 2026-11-03, see Done**",
    ]), encoding="utf-8")
    before = page()
    p.write_text(before, encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 1
    assert "no open rows" in r.stderr
    assert p.read_text(encoding="utf-8") == before


def test_prefixless_rows_are_skipped_with_a_note(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[
        "- **a title with no repo prefix** *(S)* — body prose",
        row("radar", "the radar idea"),
    ]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 0, r.stderr
    out = term_out_of(p.read_text(encoding="utf-8"))
    assert "the radar idea" in out and "no repo prefix" not in out
    assert "a title with no repo prefix" in r.stderr


def test_dry_run_writes_nothing(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("radar", "the radar idea")]), encoding="utf-8")
    before = page()
    p.write_text(before, encoding="utf-8")

    r = run_tool(b, p, "--dry-run")

    assert r.returncode == 0, r.stderr
    assert p.read_text(encoding="utf-8") == before
    assert "dry-run" in r.stdout


def test_the_cap_flag_moves_the_limit(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    idea = "y" * 170
    b.write_text(board(proposed=[row("pi-cicd", idea)]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")

    assert run_tool(b, p).returncode == 1
    r = run_tool(b, p, "--max-desc-chars", "200")

    assert r.returncode == 0, r.stderr
    assert idea in p.read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", ["0", "-5"])
def test_a_nonpositive_cap_is_refused(tmp_path, bad):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("radar", "an open idea")]), encoding="utf-8")
    before = page()
    p.write_text(before, encoding="utf-8")

    r = run_tool(b, p, "--max-desc-chars", bad)

    assert r.returncode == 1
    assert "greater than zero" in r.stderr
    assert p.read_text(encoding="utf-8") == before


def test_a_missing_board_fails_naming_the_path(tmp_path):
    p = tmp_path / "index.html"
    p.write_text(page(), encoding="utf-8")

    r = run_tool(tmp_path / "no-such-IDEAS.md", p)

    assert r.returncode == 1
    assert "no-such-IDEAS.md" in r.stderr
    assert p.read_text(encoding="utf-8") == page()


def test_a_missing_page_fails_naming_the_path(tmp_path):
    b = tmp_path / "IDEAS.md"
    b.write_text(board(proposed=[row("radar", "an open idea")]), encoding="utf-8")

    r = run_tool(b, tmp_path / "no-such-index.html")

    assert r.returncode == 1
    assert "no-such-index.html" in r.stderr


def test_unrecognised_content_inside_the_list_refuses_rather_than_drops(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("radar", "an open idea")]), encoding="utf-8")
    # a bare paragraph between the <li> items — not a shape the tool models
    weird = PAGE_HEAD + PANEL_AROUND.replace("{items}", "                  <li>…</li>\n                  <p>a stray paragraph</p>\n                  <li>…</li>") + PAGE_TAIL
    p.write_text(weird, encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 1
    assert "term-out" in r.stderr
    assert p.read_text(encoding="utf-8") == weird


def test_the_real_homepage_renders_from_a_fixture_board(tmp_path):
    """The repo's own index.html (present in every checkout) with a fixture
    board: pins that the real page has exactly one term-out list, keeps its
    location line verbatim, and leaves the chrome byte-identical."""
    real = REPO / "index.html"
    if not real.exists():
        pytest.skip("index.html not in this checkout")
    p = tmp_path / "index.html"
    p.write_bytes(real.read_bytes())
    b = tmp_path / "IDEAS.md"
    b.write_text(board(proposed=[row("pi-cicd", "an idea from the board")]), encoding="utf-8")
    src = real.read_text(encoding="utf-8")

    r = run_tool(b, p)

    assert r.returncode == 0, r.stderr
    out = p.read_text(encoding="utf-8")
    assert src.count('<ul class="term-out">') == 1
    # chrome (everything outside the list) is byte-identical
    s, o = src.index('<ul class="term-out">'), out.index('<ul class="term-out">')
    assert out[:o] == src[:s]
    se, oe = src.index("</ul>", s), out.index("</ul>", o)
    assert out[oe:] == src[se:]
    # the real location line survives verbatim, as the last work item
    real_items = [m for m in __import__("re").findall(r"<li>.*?</li>", src[src.index('<ul class="term-out">'):src.index("</ul>", s)], __import__("re").S)]
    loc = [m for m in real_items if "location.service" in m]
    assert len(loc) == 1
    assert loc[0] in out
    assert out.index("an idea from the board") < out.index("location.service")


# ------------------------------------------- the stale-board guard

def git(cwd, *args):
    """One git verb in a fixture repo; -> stripped stdout, asserted green."""
    r = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True,
        env={**os.environ, "GIT_AUTHOR_NAME": "fixture",
             "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
             "GIT_COMMITTER_NAME": "fixture",
             "GIT_COMMITTER_EMAIL": "fixture@example.invalid"},
    )
    assert r.returncode == 0, f"git {args} failed in {cwd}: {r.stderr}"
    return r.stdout.strip()


def board_checkout(tmp_path, board_text, name="radar"):
    """A git checkout holding IDEAS.md plus a bare 'origin' it is level
    with; -> the checkout dir. Advancing the bare afterwards (via
    advance_remote) leaves this checkout behind its remote."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "-b", "master", "--bare", str(origin)],
                   check=True, capture_output=True)
    work = tmp_path / name
    work.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master", str(work)],
                   check=True, capture_output=True)
    (work / "IDEAS.md").write_text(board_text, encoding="utf-8")
    git(work, "add", "IDEAS.md")
    git(work, "commit", "-qm", "board")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "master")
    return work


def advance_remote(tmp_path, work, rel, text, name="advancer"):
    """Move the bare remote's master one commit ahead, writing `text` to
    `rel` — the checkout at `work` is left behind its remote."""
    origin = git(work, "remote", "get-url", "origin")
    advancer = tmp_path / name
    subprocess.run(["git", "clone", "-q", origin, str(advancer)],
                   check=True, capture_output=True)
    (advancer / rel).write_text(text, encoding="utf-8")
    git(advancer, "add", "-A")
    git(advancer, "commit", "-qm", f"advance {rel}")
    git(advancer, "push", "-q", "origin", "master")
    return advancer


def remote_tip(work):
    """The remote's true master tip, read from the bare itself (never from
    the checkout's possibly-stale tracking ref)."""
    return git(Path(git(work, "remote", "get-url", "origin")), "rev-parse", "master")


def test_a_checkout_left_behind_its_remote_fails_naming_both_shas(tmp_path):
    text = board(proposed=[row("radar", "an open idea")])
    work = board_checkout(tmp_path, text)
    advance_remote(tmp_path, work, "IDEAS.md",
                   board(proposed=[row("radar", "a different open idea")]))
    p = tmp_path / "index.html"
    p.write_text(page(), encoding="utf-8")

    r = run_tool(work / "IDEAS.md", p)

    local_sha, remote_sha = git(work, "rev-parse", "HEAD"), remote_tip(work)
    assert remote_sha != local_sha
    assert r.returncode == 1
    assert local_sha in r.stderr and remote_sha in r.stderr
    assert "not level with its remote" in r.stderr
    assert "stale work lines" in r.stderr
    assert p.read_text(encoding="utf-8") == page()      # nothing written
    assert not list(tmp_path.glob("*.tmp"))             # and no temp file left


def test_dry_run_on_a_stale_board_also_refuses(tmp_path):
    text = board(proposed=[row("radar", "an open idea")])
    work = board_checkout(tmp_path, text)
    advance_remote(tmp_path, work, "IDEAS.md", text + "- a late row\n")
    p = tmp_path / "index.html"
    p.write_text(page(), encoding="utf-8")

    r = run_tool(work / "IDEAS.md", p, "--dry-run")

    assert r.returncode == 1
    assert "not level with its remote" in r.stderr
    assert p.read_text(encoding="utf-8") == page()


def test_a_level_checkout_renders_the_same_bytes_as_a_plain_board_file(tmp_path):
    text = board(proposed=[row("radar", "an open idea"),
                           row("pi-cicd", "another idea")])
    work = board_checkout(tmp_path, text)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "IDEAS.md").write_text(text, encoding="utf-8")
    p1, p2 = tmp_path / "a.html", tmp_path / "b.html"
    for p in (p1, p2):
        p.write_text(page(), encoding="utf-8")

    r1 = run_tool(work / "IDEAS.md", p1)
    r2 = run_tool(plain / "IDEAS.md", p2)

    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr
    # a level checkout renders exactly what a plain board file renders —
    # the guard adds no bytes to the page — and is silent while doing it
    assert p1.read_text(encoding="utf-8") == p2.read_text(encoding="utf-8")
    assert r1.stderr == ""
    assert "not checked against a remote" in r2.stderr


def test_an_unreachable_remote_warns_and_renders_the_same_output(tmp_path):
    text = board(proposed=[row("radar", "an open idea")])
    work = board_checkout(tmp_path, text)
    dead = tmp_path / "no-such-remote.git"
    git(work, "remote", "set-url", "origin", str(dead))
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "IDEAS.md").write_text(text, encoding="utf-8")
    p1, p2 = tmp_path / "a.html", tmp_path / "b.html"
    for p in (p1, p2):
        p.write_text(page(), encoding="utf-8")

    r = run_tool(work / "IDEAS.md", p1)
    run_tool(plain / "IDEAS.md", p2)

    assert r.returncode == 0
    assert "unreachable" in r.stderr
    assert "not checked against it" in r.stderr
    assert str(dead) in r.stderr                       # the reason names it
    assert p1.read_text(encoding="utf-8") == p2.read_text(encoding="utf-8")


def test_a_remote_ahead_in_other_files_only_still_renders(tmp_path):
    text = board(proposed=[row("radar", "an open idea")])
    work = board_checkout(tmp_path, text)
    advance_remote(tmp_path, work, "LESSONS.md", "a new lesson\n")
    p = tmp_path / "index.html"
    p.write_text(page(), encoding="utf-8")

    r = run_tool(work / "IDEAS.md", p)

    assert r.returncode == 0, r.stderr
    assert "board file is identical at both" in r.stderr
    assert "an open idea" in p.read_text(encoding="utf-8")


def test_a_checkout_ahead_of_its_remote_also_refuses(tmp_path):
    """Disagreement fails closed in both directions: a local board the
    published remote does not hold (an implementer run that died before
    pushing) is the same drift read from the other side."""
    text = board(proposed=[row("radar", "an open idea")])
    work = board_checkout(tmp_path, text)
    (work / "IDEAS.md").write_text(
        board(proposed=[row("radar", "a newer local idea")]), encoding="utf-8")
    git(work, "add", "IDEAS.md")
    git(work, "commit", "-qm", "local board change, not pushed")
    p = tmp_path / "index.html"
    p.write_text(page(), encoding="utf-8")

    r = run_tool(work / "IDEAS.md", p)

    local_sha, remote_sha = git(work, "rev-parse", "HEAD"), remote_tip(work)
    assert remote_sha != local_sha
    assert r.returncode == 1
    assert local_sha in r.stderr and remote_sha in r.stderr
    assert p.read_text(encoding="utf-8") == page()


# ------------------------------------------------------------ --check mode

def test_check_on_an_up_to_date_page_exits_0_and_writes_nothing(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[
        row("pi-cicd", "put the freshness verdict on the console page"),
        row("radar", "make the board refuse a row it can never ship"),
    ]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")
    assert run_tool(b, p).returncode == 0
    before = p.read_bytes()

    r = run_tool(b, p, "--check")

    assert r.returncode == 0, r.stderr
    assert "up to date" in r.stdout
    assert p.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))


def test_check_on_a_page_one_board_row_behind_exits_1_naming_the_unit_line(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[
        row("pi-cicd", "put the freshness verdict on the console page"),
        row("radar", "make the board refuse a row it can never ship"),
    ]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")
    assert run_tool(b, p).returncode == 0
    before = p.read_bytes()

    # the board moves on, the page does not — the panel is now one row behind
    b.write_text(board(proposed=[
        row("pi-cicd", "put the freshness verdict on the console page"),
        row("radar", "make the board refuse a row it can never ship"),
        row("cluster-prototype", "restart the coordinator and prove the counter moves"),
    ]), encoding="utf-8")

    r = run_tool(b, p, "--check")

    assert r.returncode == 1
    assert "drifted" in r.stderr
    # the newly missing line is named, with the board's expected desc
    assert "cluster-prototype.timer" in r.stderr
    assert "restart the coordinator and prove the counter moves" in r.stderr
    assert "missing from the page" in r.stderr
    # unchanged lines are not dragged into the report
    assert "pi-cicd.timer" not in r.stderr
    assert "nothing written" in r.stderr
    assert p.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))


def test_check_names_the_unit_line_whose_description_changed(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("pi-cicd", "the first idea")]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")
    assert run_tool(b, p).returncode == 0
    before = p.read_bytes()

    b.write_text(board(proposed=[row("pi-cicd", "the rewritten idea")]), encoding="utf-8")

    r = run_tool(b, p, "--check")

    assert r.returncode == 1
    assert "pi-cicd.timer" in r.stderr
    assert "the rewritten idea" in r.stderr
    assert "the first idea" in r.stderr
    assert p.read_bytes() == before


def test_check_names_the_unit_line_when_a_row_moves_to_in_progress(tmp_path):
    """Proposed -> In progress changes the unit line .timer -> .service."""
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("radar", "an open idea")]), encoding="utf-8")
    p.write_text(page(), encoding="utf-8")
    assert run_tool(b, p).returncode == 0
    before = p.read_bytes()

    b.write_text(board(in_progress=[
        row("radar", "an open idea", tag="picked 2026-12-29",
            body="repo ~/radar, branch master"),
    ]), encoding="utf-8")

    r = run_tool(b, p, "--check")

    assert r.returncode == 1
    assert "radar.service" in r.stderr
    assert "radar.timer" in r.stderr
    assert p.read_bytes() == before


def test_check_and_dry_run_together_are_refused(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("radar", "an open idea")]), encoding="utf-8")
    before = page()
    p.write_text(before, encoding="utf-8")

    r = run_tool(b, p, "--check", "--dry-run")

    assert r.returncode == 1
    assert "mutually exclusive" in r.stderr
    assert p.read_text(encoding="utf-8") == before


def test_check_still_refuses_a_broken_page_shape(tmp_path):
    b = tmp_path / "IDEAS.md"
    p = tmp_path / "index.html"
    b.write_text(board(proposed=[row("radar", "an open idea")]), encoding="utf-8")
    no_location = page(items=[panel_item("devlog.timer", "waiting", "Daily 07:00 post")])
    p.write_text(no_location, encoding="utf-8")

    r = run_tool(b, p, "--check")

    assert r.returncode == 1
    assert "location.service" in r.stderr
    assert p.read_text(encoding="utf-8") == no_location

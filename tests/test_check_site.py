"""tests for tools/check_site.py — the site's house rules, executable.

Every gate is proven by planting its fault into a fixture site and
driving the real CLI; each planted fault must fail naming file and line.
The real repo tree must pass (that test is also the house-rules gate
CI runs).
"""

import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CHECKER = REPO / "tools" / "check_site.py"
BASE = "https://pkia.github.io"

PAGE_HEAD = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n<head>\n'
    '  <link rel="stylesheet" href="/styles.css?v={v}" />\n'
    '  <link rel="icon" href="/favicon.svg" />\n'
    '  <script src="/script.js?v={v}" defer></script>\n'
    "</head>\n<body>\n"
)
PAGE_TAIL = "</body>\n</html>\n"


def page(body="hello", v=3):
    return PAGE_HEAD.format(v=v) + body + PAGE_TAIL


def feed_xml(items):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<rss version="2.0">', "  <channel>",
             "    <title>EV — Devlog</title>",
             f"    <link>{BASE}/blog/</link>"]
    for name in items:
        url = f"{BASE}/blog/posts/{name}"
        lines += ["    <item>", f"      <title>t</title>",
                  f"      <link>{url}</link>",
                  f'      <guid isPermaLink="true">{url}</guid>',
                  "      <pubDate>Mon, 02 Nov 2026 07:00:00 +0100</pubDate>",
                  "    </item>"]
    lines += ["  </channel>", "</rss>", ""]
    return "\n".join(lines)


def sitemap_xml(names):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset>']
    for path in names:
        lines.append(f"  <url><loc>{BASE}{path}</loc></url>")
    lines += ["</urlset>", ""]
    return "\n".join(lines)


def post_title(name):
    return f"Title {name}"


def blog_index(cards):
    lines = ['<!DOCTYPE html>', '<html lang="en">', '<head>',
             '  <link rel="stylesheet" href="/styles.css?v=3" />',
             '</head>', '<body>', '  <div id="post-list">']
    for name in cards:
        lines.append(f'    <article class="post-card"><h2>'
                     f'<a href="/blog/posts/{name}">{post_title(name)}</a></h2>'
                     f'</article>')
    lines += ["  </div>", "</body>", "</html>", ""]
    return "\n".join(lines)


def make_site(root, posts=("2026-11-02.html", "2026-11-01.html"),
              cards=None, feed=None, sitemap=None):
    """A minimal but fully valid fixture site; defaults are consistent."""
    (root / "blog" / "posts").mkdir(parents=True)
    (root / "styles.css").write_text("body { color: #fff; }\n")
    (root / "script.js").write_text("console.log(1);\n")
    (root / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>\n")
    (root / "index.html").write_text(page("<h1>EV</h1><a href=\"/blog/\">blog</a>"))
    (root / "404.html").write_text(page("<h1>lost</h1>"))
    (root / "blog" / "index.html").write_text(blog_index(cards or posts))
    (root / "robots.txt").write_text(
        "User-agent: *\nAllow: /\n\n"
        f"Sitemap: {BASE}/sitemap.xml\n")
    for i, name in enumerate(posts):
        (root / "blog" / "posts" / name).write_text(
            page(f"<h1>{post_title(name)}</h1><p>post {i}</p>"))
    (root / "feed.xml").write_text(feed_xml(feed or posts))
    (root / "sitemap.xml").write_text(sitemap_xml(
        sitemap or ["/", "/blog/"] + [f"/blog/posts/{p}" for p in posts]))
    return root


def run(root, env_extra=None, argv=()):
    env = dict(os.environ)
    env.pop("GITHUB_STEP_SUMMARY", None)   # hermetic: this box's cron has none
    env.update({k: str(v) for k, v in (env_extra or {}).items()})
    return subprocess.run([sys.executable, str(CHECKER), "--root", str(root),
                           *argv],
                          capture_output=True, text=True, timeout=300, env=env)


def tree_state(root):
    """Every file's path, size and bytes — the read-only assertion's ruler."""
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


@pytest.fixture
def site(tmp_path):
    return make_site(tmp_path / "site")


def test_clean_fixture_passes(site):
    r = run(site)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OK" in r.stdout
    assert "2 posts" in r.stdout
    assert "feed 2 items" in r.stdout
    assert "busters script.js v=3, styles.css v=3" in r.stdout


def test_real_repo_tree_passes():
    r = run(REPO)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OK" in r.stdout
    assert "no network addresses" in r.stdout


def test_dangling_asset_names_file_and_line(site):
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + '  <img src="/missing.png" alt="x" />\n')
    r = run(site)
    assert r.returncode == 1
    line = f"blog/posts/2026-11-01.html:{len(p.read_text().splitlines())}"
    assert f"FAIL {line} assets" in r.stdout
    assert "missing.png" in r.stdout


def test_dangling_relative_asset(site):
    p = site / "blog" / "posts" / "2026-11-02.html"
    p.write_text(p.read_text() + '  <img src="local.png" alt="x" />\n')
    r = run(site)
    assert r.returncode == 1
    assert "assets" in r.stdout and "local.png" in r.stdout


def test_feed_missing_post(site):
    (site / "feed.xml").write_text(feed_xml(["2026-11-02.html"]))
    r = run(site)
    assert r.returncode == 1
    assert "feed.xml" in r.stdout
    assert "2026-11-01.html has no feed item" in r.stdout


def test_feed_item_maps_to_no_post(site):
    (site / "feed.xml").write_text(feed_xml(
        ["2026-11-02.html", "2026-12-31.html", "2026-11-01.html"]))
    r = run(site)
    assert r.returncode == 1
    assert "item maps to no post" in r.stdout
    assert "2026-12-31.html" in r.stdout


def test_feed_duplicate_item(site):
    (site / "feed.xml").write_text(feed_xml(
        ["2026-11-02.html", "2026-11-02.html", "2026-11-01.html"]))
    r = run(site)
    assert r.returncode == 1
    assert "appears in a second item" in r.stdout


def test_sitemap_missing_post(site):
    (site / "sitemap.xml").write_text(sitemap_xml(
        ["/", "/blog/", "/blog/posts/2026-11-02.html"]))
    r = run(site)
    assert r.returncode == 1
    assert "2026-11-01.html missing from sitemap" in r.stdout


def test_sitemap_loc_resolves_to_no_file(site):
    (site / "sitemap.xml").write_text(sitemap_xml(
        ["/", "/blog/", "/nope/", "/blog/posts/2026-11-02.html",
         "/blog/posts/2026-11-01.html"]))
    r = run(site)
    assert r.returncode == 1
    assert "sitemap.xml:5" in r.stdout
    assert "resolves to no file" in r.stdout


def test_sitemap_duplicate_post(site):
    (site / "sitemap.xml").write_text(sitemap_xml(
        ["/", "/blog/", "/blog/posts/2026-11-02.html",
         "/blog/posts/2026-11-02.html", "/blog/posts/2026-11-01.html"]))
    r = run(site)
    assert r.returncode == 1
    assert "listed again" in r.stdout


def test_index_out_of_order_names_offending_line(site):
    (site / "blog" / "index.html").write_text(blog_index(
        ["2026-11-01.html", "2026-11-02.html"]))
    r = run(site)
    assert r.returncode == 1
    # the newer card is the second card: line 9 of blog/index.html
    assert re.search(r"FAIL blog/index\.html:9 index: card out of order",
                     r.stdout)
    assert "2026-11-02.html" in r.stdout


def test_index_missing_card(site):
    (site / "blog" / "index.html").write_text(blog_index(["2026-11-02.html"]))
    r = run(site)
    assert r.returncode == 1
    assert "2026-11-01.html has no index card" in r.stdout


def test_card_title_drift_one_word_fails_naming_both_files_and_line(site):
    idxp = site / "blog" / "index.html"
    idxp.write_text(idxp.read_text().replace(
        ">Title 2026-11-02.html<", ">Title 2026-11-03.html<"))
    r = run(site)
    assert r.returncode == 1
    assert re.search(
        r"FAIL blog/index\.html:8 index: card title "
        r"'Title 2026-11-03\.html' for blog/posts/2026-11-02\.html does not "
        r"match <h1> at blog/posts/2026-11-02\.html:\d+ "
        r"\('Title 2026-11-02\.html'\)", r.stdout)


def test_card_title_matches_h1_across_markup_and_whitespace(site):
    idxp = site / "blog" / "index.html"
    idxp.write_text(idxp.read_text().replace(
        ">Title 2026-11-02.html<",
        ">Title\n              &amp; 2026-11-02.html<"))
    p = site / "blog" / "posts" / "2026-11-02.html"
    p.write_text(page("<h1>Title <em>&amp; 2026-11-02.html</em></h1>"
                      "<p>post 0</p>"))
    r = run(site)
    assert r.returncode == 0, r.stdout + r.stderr


def test_card_summary_is_never_compared(site):
    idxp = site / "blog" / "index.html"
    idxp.write_text(idxp.read_text().replace(
        "</h2></article>",
        "</h2><p>Hand-written summary, nothing like the post.</p></article>"))
    p = site / "blog" / "posts" / "2026-11-02.html"
    p.write_text(p.read_text().replace(
        "</head>", '<meta name="description" content="another summary"></head>'))
    r = run(site)
    assert r.returncode == 0, r.stdout + r.stderr


def test_card_for_nonexistent_post_fails(site):
    (site / "blog" / "index.html").write_text(blog_index(
        ["2026-11-02.html", "2026-11-01.html", "2026-10-31.html"]))
    r = run(site)
    assert r.returncode == 1
    assert re.search(
        r"FAIL blog/index\.html:\d+ index: card names "
        r"blog/posts/2026-10-31\.html, which does not exist", r.stdout)


def test_card_post_without_h1_fails(site):
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(page("<p>no heading here</p>"))
    r = run(site)
    assert r.returncode == 1
    assert "has no <h1> to compare" in r.stdout
    assert "blog/posts/2026-11-01.html" in r.stdout


def test_cache_buster_drift(site):
    (site / "index.html").write_text(page("<h1>EV</h1>", v=2))
    r = run(site)
    assert r.returncode == 1
    assert "cache-buster" in r.stdout
    assert "styles.css?v=2 differs from the site's v=3" in r.stdout
    assert "index.html:" in r.stdout


def test_cache_buster_missing(site):
    (site / "index.html").write_text(
        page("<h1>EV</h1>").replace('href="/styles.css?v=3"',
                                    'href="/styles.css"'))
    r = run(site)
    assert r.returncode == 1
    assert "without a ?v= cache-buster" in r.stdout


def test_private_ip_in_post_names_file_and_line(site):
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + "  <p>reachable at 192.168.0.25 tonight</p>\n")
    r = run(site)
    assert r.returncode == 1
    assert "addresses" in r.stdout
    assert "192.168.0.25" in r.stdout
    assert re.search(r"FAIL blog/posts/2026-11-01\.html:\d+ addresses", r.stdout)


def test_tailnet_hostname_is_an_address(site):
    p = site / "blog" / "posts" / "2026-11-02.html"
    p.write_text(p.read_text() + "  <p>see switchlab.tailnet.ts.net</p>\n")
    r = run(site)
    assert r.returncode == 1
    assert "tailnet hostname" in r.stdout
    assert "switchlab.tailnet.ts.net" in r.stdout


# ---- addresses gate over published non-HTML text ------------------------
# feed.xml item text, robots.txt, sitemap.xml and the CSS/JS assets are
# all served public; an address can ride in a feed description or a
# robots directive exactly as it can ride in a page.

def _first_item_description(site, description):
    feed_p = site / "feed.xml"
    text = feed_p.read_text().replace(
        "    </item>",
        f"      <description>{description}</description>\n    </item>", 1)
    feed_p.write_text(text)
    lineno = next(i for i, line in enumerate(text.splitlines(), 1)
                  if description in line)
    return lineno


def test_address_in_feed_description_names_file_and_line(site):
    lineno = _first_item_description(
        site, "tonight the worker answered at 192.168.0.25")
    r = run(site)
    assert r.returncode == 1
    assert f"FAIL feed.xml:{lineno} addresses" in r.stdout
    assert "192.168.0.25" in r.stdout


def test_ts_net_hostname_in_feed_description_faults(site):
    _first_item_description(
        site, "read it on switchlab.tailnet.ts.net while it lasted")
    r = run(site)
    assert r.returncode == 1
    assert "FAIL feed.xml:" in r.stdout
    assert "tailnet hostname" in r.stdout
    assert "switchlab.tailnet.ts.net" in r.stdout


def test_address_in_robots_txt_names_file_and_line(site):
    (site / "robots.txt").write_text(
        "User-agent: *\nAllow: /\n"
        "# stage mirror lives at 10.0.0.7\n"
        "Sitemap: https://pkia.github.io/sitemap.xml\n")
    r = run(site)
    assert r.returncode == 1
    assert re.search(r"FAIL robots\.txt:3 addresses", r.stdout)
    assert "10.0.0.7" in r.stdout


def test_address_in_stylesheet_faults(site):
    (site / "styles.css").write_text(
        "body { background: url(http://192.168.0.9/cam.png); }\n")
    r = run(site)
    assert r.returncode == 1
    assert re.search(r"FAIL styles\.css:1 addresses", r.stdout)
    assert "192.168.0.9" in r.stdout


# ---- SVG and JSON are served text too ------------------------------------
# The favicon is an SVG; any manifest or data file would be JSON. SVG
# markup carries text nodes (<desc>, <title>) the same way a feed line
# does, so the scan follows the served-text set, not the HTML set.

def test_address_in_svg_desc_names_file_and_line(site):
    (site / "favicon.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'>\n"
        "  <desc>cluster switch lives at 192.168.0.25</desc>\n"
        "</svg>\n")
    r = run(site)
    assert r.returncode == 1
    assert re.search(r"FAIL favicon\.svg:2 addresses", r.stdout)
    assert "192.168.0.25" in r.stdout


def test_ts_net_hostname_in_svg_faults(site):
    (site / "favicon.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'>\n"
        "  <desc>read it on switchlab.tailnet.ts.net while it lasted</desc>\n"
        "</svg>\n")
    r = run(site)
    assert r.returncode == 1
    assert "tailnet hostname" in r.stdout
    assert "switchlab.tailnet.ts.net" in r.stdout


def test_address_in_json_faults(site):
    (site / "manifest.json").write_text(
        '{\n  "name": "EV",\n'
        '  "debug_endpoint": "http://10.0.0.7:8800"\n}\n')
    r = run(site)
    assert r.returncode == 1
    assert re.search(r"FAIL manifest\.json:3 addresses", r.stdout)
    assert "10.0.0.7" in r.stdout


def test_public_urls_in_svg_and_json_are_not_faults(site):
    # the site's own public origin rides in served SVG/JSON the same way
    # it rides in the feed and robots.txt — never a fault
    (site / "favicon.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'>\n"
        f"  <desc>home is {BASE}/blog/</desc>\n"
        "</svg>\n")
    (site / "manifest.json").write_text(
        f'{{\n  "start_url": "{BASE}/blog/"\n}}\n')
    r = run(site)
    assert r.returncode == 0, r.stdout
    assert "no network addresses" in r.stdout


def test_public_origin_urls_in_published_text_are_not_faults(site):
    # the site's own public-origin URLs ride in feed item text and
    # robots.txt on every real page of this repo — never a fault
    _first_item_description(
        site, "full story at https://pkia.github.io/blog/")
    r = run(site)
    assert r.returncode == 0, r.stdout
    assert "no network addresses" in r.stdout


def test_public_ip_is_not_flagged(site):
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + "  <p>example: 93.184.216.34 and "
                 "https://example.com</p>\n")
    r = run(site)
    assert r.returncode == 0, r.stdout


def test_post_filename_without_date_prefix(site):
    (site / "blog" / "posts" / "scratch.html").write_text(page("<p>x</p>"))
    r = run(site)
    assert r.returncode == 1
    assert "does not start with YYYY-MM-DD" in r.stdout


def test_directory_urls_resolve_to_index(site):
    # '/' and '/blog/' hrefs are normal on every page; the fixture uses
    # them and still passes — this only pins the behaviour explicitly.
    assert run(site).returncode == 0


def test_checker_is_read_only():
    # The checker's two writes are the run summary and the --reads-used
    # export, each only when asked for. The scan below stays a proof of
    # scope rather than a token ban that has to be deleted: no
    # write/remove/exec verb anywhere, exactly TWO write call sites, and
    # each target refuses the checked tree (proven behaviourally by
    # test_summary_never_written_inside_tree and
    # test_reads_used_refuses_a_path_inside_the_tree).
    src = CHECKER.read_text()
    for banned in ("write_text", "unlink", "os.remove", "shutil", "subprocess",
                   "open(", "mkdir", "rename", "rmtree", "copyfile"):
        assert banned not in src, f"checker source must not {banned!r}"
    assert src.count("write_bytes(") == 2, "exactly two write call sites"
    assert "target.write_bytes(existing + sep + block.encode" in src, \
        "the first write goes to the summary target"
    assert "target.write_bytes(out)" in src, \
        "the second write goes to the reads-used target"
    # both write targets come from --summary / $GITHUB_STEP_SUMMARY and
    # --reads-used PATH — never from the checked root
    target_fn = src.split("def write_summary(")[1].split("def write_reads_used(")[0]
    assert "root" in target_fn, "write_summary must know the tree it guards"
    assert "target.read_bytes()" in target_fn
    export_fn = src.split("def write_reads_used(")[1].split("def reads_links(")[0]
    assert "root in target.parents" in export_fn, \
        "the export must refuse a target inside the checked tree"
    assert "target.write_bytes(out)" in export_fn


# ---- links gate: every <a href> lands ------------------------------------
# Internal links resolve the way Pages serves them — including the site's
# own origin-absolute URLs (https://pkia.github.io/...), which the assets
# gate always skipped as "external" — and every #fragment an internal link
# carries names a real anchor in its target file.

def test_dangling_internal_link_names_file_line_target(site):
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() +
                 '  <a href="/blog/posts/2026-12-31.html">ghost</a>\n')
    r = run(site)
    assert r.returncode == 1
    lineno = len(p.read_text().splitlines())
    assert f"FAIL blog/posts/2026-11-01.html:{lineno} links" in r.stdout
    assert "2026-12-31.html" in r.stdout
    assert "does not resolve" in r.stdout


def test_missing_anchor_names_file_line_and_target(site):
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() +
                 '  <a href="/blog/posts/2026-11-02.html#no-such-anchor">x</a>\n')
    r = run(site)
    assert r.returncode == 1
    lineno = len(p.read_text().splitlines())
    assert f"FAIL blog/posts/2026-11-01.html:{lineno} links" in r.stdout
    assert "#no-such-anchor" in r.stdout
    assert "blog/posts/2026-11-02.html" in r.stdout


def test_same_page_missing_anchor_faults(site):
    p = site / "blog" / "posts" / "2026-11-02.html"
    p.write_text(p.read_text() + '  <a href="#nope">x</a>\n')
    r = run(site)
    assert r.returncode == 1
    assert "#nope" in r.stdout and "not found on this page" in r.stdout


def test_origin_absolute_broken_link_faults(site):
    # the origin-absolute spelling is internal for this site: it must
    # resolve like the path spelling and fault the same way
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() +
                 f'  <a href="{BASE}/blog/posts/2026-12-31.html">x</a>\n')
    r = run(site)
    assert r.returncode == 1
    assert "links" in r.stdout and "2026-12-31.html" in r.stdout


def test_valid_anchor_links_pass(site):
    # the control: same-page fragment, cross-post fragment and an
    # origin-absolute link with a fragment all land on real anchors
    p = site / "blog" / "posts" / "2026-11-02.html"
    p.write_text(p.read_text() + '  <h2 id="summary">s</h2>\n'
                 '  <a href="#summary">x</a>\n'
                 f'  <a href="{BASE}/blog/posts/2026-11-01.html#top">y</a>\n')
    q = site / "blog" / "posts" / "2026-11-01.html"
    q.write_text(q.read_text() + '  <h2 id="top">t</h2>\n')
    r = run(site)
    assert r.returncode == 0, r.stdout


def test_ok_line_carries_link_counts(site):
    # index.html's one /blog/ link + the two index cards = 3 internal;
    # no external links -> no probe, no network, no skip note
    r = run(site)
    assert r.returncode == 0, r.stdout
    assert "links 3 internal / 0 external" in r.stdout
    assert "SKIPPED" not in r.stdout


# ---- reads pass: report-only no-repeat check -----------------------------
# The daily devlog writer greps the archive before choosing reads, but
# nothing checked the result. This pass lists every external URL carried
# by more than one post's "Interesting reads" list, naming every post —
# report-only, never fatal: pruning published prose is the owner's call.
# The fixture's external pass is skipped (unreachable probe) so these
# tests stay offline and only the reads output is under test.

NO_NET = {"CHECK_SITE_PROBE_URL": "http://localhost:1/probe"}


def add_reads(post_path, urls, heading="Interesting reads"):
    body = "".join(f'<a href="{u}">read {i}</a>' for i, u in enumerate(urls))
    post_path.write_text(post_path.read_text() +
                         f"<h2>{heading}</h2>\n<ul><li>{body}</li></ul>\n")


def test_reads_planted_repeat_reported_naming_both_posts(site):
    shared = "https://example.org/shared-read"
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              [shared, "https://example.org/only-two"])
    add_reads(site / "blog" / "posts" / "2026-11-01.html",
              [shared, "https://example.org/only-one"])
    r = run(site, NO_NET)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = [ln for ln in r.stdout.splitlines()
             if ln.startswith("reads: repeat")]
    assert len(lines) == 1, r.stdout
    assert shared in lines[0]
    assert "blog/posts/2026-11-01.html" in lines[0]
    assert "blog/posts/2026-11-02.html" in lines[0]
    assert "2 post(s) with an Interesting reads section, 3 unique " \
           "external link(s), 1 repeated (report-only)" in r.stdout


def test_reads_clean_tree_reports_no_repeats(site):
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["https://example.org/one"])
    add_reads(site / "blog" / "posts" / "2026-11-01.html",
              ["https://example.org/two"])
    r = run(site, NO_NET)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "reads: repeat" not in r.stdout
    assert "2 post(s) with an Interesting reads section, 2 unique " \
           "external link(s), 0 repeated (report-only)" in r.stdout


def test_reads_ignores_internal_links_and_counts_same_post_once(site):
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["/blog/", "/blog/", "https://example.org/one"])
    add_reads(site / "blog" / "posts" / "2026-11-01.html", ["/blog/"])
    r = run(site, NO_NET)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "reads: repeat" not in r.stdout
    assert "2 post(s) with an Interesting reads section, 1 unique " \
           "external link(s), 0 repeated (report-only)" in r.stdout


def test_reads_repeats_land_in_run_summary(tmp_path):
    site = make_site(tmp_path / "site")
    shared = "https://example.org/shared-read"
    add_reads(site / "blog" / "posts" / "2026-11-02.html", [shared])
    add_reads(site / "blog" / "posts" / "2026-11-01.html", [shared])
    summary = tmp_path / "summary.md"
    r = run(site, NO_NET, ["--summary", str(summary)])
    assert r.returncode == 0, r.stdout + r.stderr
    text = summary.read_text()
    assert "## Reads no-repeat check" in text
    assert shared in text
    assert "blog/posts/2026-11-01.html" in text
    assert "blog/posts/2026-11-02.html" in text
    assert "report-only" in text


# ---- --reads-used: export the archive's used reads URLs ------------------
# The daily writer needs the full list of URLs the archive has already
# used (not just the repeats) before choosing new reads; re-deriving it
# with an ad-hoc grep is a second parser that can drift from the pass.
# The export shares check_reads' walk, replaces the external pass (no
# probes), never writes inside the checked tree, and leaves a normal
# run's output alone.

def test_reads_used_stdout_lists_sorted_unique_urls(site):
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["https://example.org/zzz", "https://example.org/one"])
    add_reads(site / "blog" / "posts" / "2026-11-01.html",
              ["https://example.org/zzz", "https://example.org/mid"])
    r = run(site, NO_NET, ["--reads-used"])
    assert r.returncode == 0, r.stdout + r.stderr
    exported = [ln for ln in r.stdout.splitlines() if ln.startswith("http")]
    assert exported == ["https://example.org/mid",
                        "https://example.org/one",
                        "https://example.org/zzz"]
    # the shared URL is exported once, and the reads report still prints
    assert "3 unique external link(s), 1 repeated (report-only)" in r.stdout
    # no external pass output at all — the flag replaced it
    assert "external:" not in r.stdout and "external:" not in r.stderr


def test_reads_used_runs_no_probes(ext_site):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/live">alive</a>\n')
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["https://example.org/one"])
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"}, ["--reads-used"])
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert hits == {}, "the export must not fetch anything, not even the probe"
    assert "external:" not in r.stdout
    assert "not probed: --reads-used" in r.stdout
    assert "https://example.org/one" in r.stdout.splitlines()


def test_reads_used_writes_the_file_and_keeps_stdout_clean(site, tmp_path):
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["https://example.org/b"])
    add_reads(site / "blog" / "posts" / "2026-11-01.html",
              ["https://example.org/a"])
    out = tmp_path / "reads-used.txt"
    r = run(site, NO_NET, ["--reads-used", str(out)])
    assert r.returncode == 0, r.stdout + r.stderr
    assert out.read_text() == "https://example.org/a\nhttps://example.org/b\n"
    assert "reads-used: 2 unique reads URL(s) written to" in r.stdout
    assert "https://example.org/a" not in r.stdout.splitlines(), \
        "with a PATH the list belongs in the file, not on stdout"


def test_reads_used_write_failure_is_reported_not_fatal(site, tmp_path):
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["https://example.org/a"])
    blocked = tmp_path / "no-such-dir" / "reads.txt"
    r = run(site, NO_NET, ["--reads-used", str(blocked)])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "reads-used: not written" in r.stdout


def test_reads_used_refuses_a_path_inside_the_tree(site):
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["https://example.org/a"])
    before = tree_state(site)
    inside = site / "reads-used.txt"
    r = run(site, NO_NET, ["--reads-used", str(inside)])
    assert r.returncode == 0, r.stdout + r.stderr
    assert not inside.exists()
    assert "inside the checked tree" in r.stdout
    assert tree_state(site) == before


def test_reads_used_one_new_url_adds_exactly_that_line(site):
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["https://example.org/a", "https://example.org/b"])
    base_urls = [ln for ln in run(site, NO_NET, ["--reads-used"])
                 .stdout.splitlines() if ln.startswith("http")]
    # plant one more post carrying one URL the archive never used
    add_reads(site / "blog" / "posts" / "2026-11-01.html",
              ["https://example.org/a", "https://example.org/new"])
    after_urls = [ln for ln in run(site, NO_NET, ["--reads-used"])
                  .stdout.splitlines() if ln.startswith("http")]
    assert base_urls == ["https://example.org/a", "https://example.org/b"]
    assert after_urls == base_urls + ["https://example.org/new"], \
        "one new URL adds exactly one line, in sorted place"


def test_reads_used_on_a_faulting_tree_still_fails(site, tmp_path):
    p = site / "blog" / "posts" / "2026-11-02.html"
    p.write_text(p.read_text() + '  <img src="/missing.png" alt="x" />\n')
    out = tmp_path / "reads.txt"
    r = run(site, NO_NET, ["--reads-used", str(out)])
    assert r.returncode == 1
    assert not out.exists(), "a faulting run exports nothing"


def test_reads_used_summary_carries_only_the_reads_block(site, tmp_path):
    add_reads(site / "blog" / "posts" / "2026-11-02.html",
              ["https://example.org/a"])
    summary = tmp_path / "summary.md"
    r = run(site, NO_NET, ["--reads-used", str(tmp_path / "reads.txt"),
                           "--summary", str(summary)])
    assert r.returncode == 0, r.stdout + r.stderr
    text = summary.read_text()
    assert "## Reads no-repeat check" in text
    assert "## External link check" not in text, \
        "the external pass did not run; the summary makes no external claims"


def test_reads_used_real_tree_matches_the_stats_count():
    r = run(REPO, argv=["--reads-used"])
    assert r.returncode == 0, r.stdout + r.stderr
    urls = [ln for ln in r.stdout.splitlines() if ln.startswith("http")]
    m = re.search(r"reads: (\d+) post\(s\) with an Interesting reads "
                  r"section, (\d+) unique external link\(s\)", r.stdout)
    assert m, r.stdout
    assert len(urls) == int(m.group(2)), \
        "the export and the stats line count the same walk"
    assert urls == sorted(set(urls)), "sorted, unique"
    assert "not probed: --reads-used" in r.stdout
    assert "external:" not in r.stdout and "external:" not in r.stderr


# ---- external pass: timed, report-only, loud when skipped -----------------
# The pass is exercised against a loopback HTTP server (localhost, random
# port) so the real fetch path runs with zero external network. Planted
# links use the localhost hostname — an IP literal would trip the
# addresses gate on the fixture itself.

class _Routes(BaseHTTPRequestHandler):
    routes = {}
    hits = {}

    def do_GET(self):
        type(self).hits[self.path] = type(self).hits.get(self.path, 0) + 1
        route = type(self).routes.get(self.path)
        if route and route[0] == "sleep":
            time.sleep(route[1])
            self.send_response(200)
            self.send_header("Content-Length", "1")
            self.end_headers()
            self.wfile.write(b"x")
        elif route:
            self.send_response(route[0])
            self.send_header("Content-Length", str(len(route[1])))
            self.end_headers()
            self.wfile.write(route[1].encode())
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def log_message(self, *args, **kwargs):
        pass


def make_server(routes):
    handler = type("_Routes", (_Routes,), {"routes": routes, "hits": {}})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, handler.hits


@pytest.fixture
def ext_site(site):
    """A fixture site plus a loopback server; yields (site, base, srv, hits)."""
    srv, hits = make_server({"/probe": (200, "ok"),
                             "/live": (200, "yes"),
                             "/gone": (404, "no")})
    yield site, f"http://localhost:{srv.server_port}", srv, hits
    srv.shutdown()


def test_external_broken_link_reported_run_stays_green(ext_site):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/gone">dead</a>\n'
                 f'  <a href="{base}/live">alive</a>\n')
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"external: {base}/gone -> 404" in r.stdout
    assert "2 unique link(s), 1 flagged" in r.stdout
    assert hits["/gone"] == 1 and hits["/live"] == 1


def test_external_timeout_does_not_fail_run(site):
    srv, hits = make_server({"/probe": (200, "ok"), "/slow": ("sleep", 3)})
    base = f"http://localhost:{srv.server_port}"
    try:
        p = site / "blog" / "posts" / "2026-11-01.html"
        p.write_text(p.read_text() + f'  <a href="{base}/slow">slow</a>\n')
        r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe",
                       "CHECK_SITE_TIMEOUT": "1"})
    finally:
        srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"{base}/slow" in r.stdout and "unreachable" in r.stdout
    # the retry happened: one flaky timeout is a report, not a verdict
    assert hits["/slow"] == 2


def test_networkless_run_skips_external_loudly(ext_site):
    site, _base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() +
                 f'  <a href="{_base}/live">alive</a>\n')
    # nothing listens on port 1: the probe fails, the pass must skip
    r = run(site, {"CHECK_SITE_PROBE_URL": "http://localhost:1/probe"})
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SKIPPED" in r.stdout and "no network" in r.stdout
    assert "SKIPPED" in r.stderr, "the skip must be loud on stderr too"
    assert hits.get("/live", 0) == 0, "skipped pass must not fetch links"


def test_external_urls_fetched_once(ext_site):
    site, base, srv, hits = ext_site
    for name in ("2026-11-01.html", "2026-11-02.html"):
        p = site / "blog" / "posts" / name
        p.write_text(p.read_text() + f'  <a href="{base}/live">alive</a>\n')
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"})
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert hits["/live"] == 1, "the same external URL must fetch once"
    assert "1 unique link(s)" in r.stdout


# ---- external pass → run summary (report-only, at a glance) ---------------
# The 11-10 ship made the external pass report-only by design, so its
# findings lived in CI logs nobody opens. These tests pin the fix: the
# same facts the log carries land in the run summary (a markdown block
# GitHub renders on the job page), and the gate's exit code is untouched
# by the summary's presence, its absence, or its failure.

def test_summary_names_planted_dead_url_and_status(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/gone">dead</a>\n'
                 f'  <a href="{base}/live">alive</a>\n')
    summary = tmp_path / "summary.md"
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
            ["--summary", str(summary)])
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    text = summary.read_text()
    assert "## External link check" in text
    assert f"| {base}/gone | 404 |" in text
    assert "2 unique link(s), 1 flagged" in text
    assert f"{base}/live" not in text, "a live link is not a finding"
    assert "does not affect the run's verdict" in text


def test_summary_lists_every_flagged_link(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/gone">a</a>\n'
                 f'  <a href="{base}/missing">b</a>\n'
                 f'  <a href="{base}/live">c</a>\n')
    summary = tmp_path / "summary.md"
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
            ["--summary", str(summary)])
    srv.shutdown()
    assert r.returncode == 0
    text = summary.read_text()
    assert text.count("| http") == 2, text        # one row per finding, no more
    assert f"| {base}/gone | 404 |" in text
    assert f"| {base}/missing | 404 |" in text
    assert "3 unique link(s), 2 flagged" in text


def test_summary_clean_run_reports_zero_findings(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/live">alive</a>\n')
    summary = tmp_path / "summary.md"
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
            ["--summary", str(summary)])
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    text = summary.read_text()
    assert "1 unique link(s), 0 flagged" in text
    assert "no findings" in text
    assert "| URL |" not in text, "a clean run has no findings table"
    assert "404" not in text


def test_summary_does_not_change_exit_code(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/gone">dead</a>\n')
    env = {"CHECK_SITE_PROBE_URL": f"{base}/probe"}
    without = run(site, env)
    with_summary = run(site, env, ["--summary", str(tmp_path / "s.md")])
    srv.shutdown()
    assert without.returncode == 0 and with_summary.returncode == 0
    # and the internal-fault path keeps its 1, summary or not
    q = site / "index.html"
    q.write_text(q.read_text() + '  <img src="/nope.png" />\n')
    faulty = run(site, env, ["--summary", str(tmp_path / "s2.md")])
    assert faulty.returncode == 1, faulty.stdout
    assert not (tmp_path / "s2.md").exists(), \
        "a faulting run never reached the external pass, so it writes no summary"


def test_summary_honours_github_step_summary_env(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/gone">dead</a>\n')
    summary = tmp_path / "step_summary.md"
    summary.write_text("### Previous step\n\nalready here\n")   # CI appends
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe",
                   "GITHUB_STEP_SUMMARY": str(summary)})
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    text = summary.read_text()
    assert text.startswith("### Previous step"), "the summary must be appended"
    assert "already here" in text
    assert f"| {base}/gone | 404 |" in text


def test_summary_networkless_run_says_skipped(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/live">alive</a>\n')
    summary = tmp_path / "summary.md"
    r = run(site, {"CHECK_SITE_PROBE_URL": "http://localhost:1/probe"},
            ["--summary", str(summary)])
    srv.shutdown()
    assert r.returncode == 0
    text = summary.read_text()
    assert "SKIPPED" in text and "no network" in text
    assert "says nothing about the links" in text
    assert "0 flagged" not in text, "a skipped pass is never a clean result"


def test_summary_never_written_inside_tree(site):
    before = tree_state(site)
    inside = site / "summary.md"
    r = run(site, argv=["--summary", str(inside)])
    assert r.returncode == 0, r.stdout + r.stderr
    assert not inside.exists()
    assert "inside the checked tree" in r.stdout
    assert tree_state(site) == before


def test_summary_absent_writes_nothing(site):
    before = tree_state(site)
    r = run(site)      # no --summary, no GITHUB_STEP_SUMMARY
    assert r.returncode == 0
    assert "run summary" not in r.stdout
    assert tree_state(site) == before


def test_summary_write_failure_never_fails_the_run(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() + f'  <a href="{base}/gone">dead</a>\n')
    blocked = tmp_path / "no-such-dir" / "summary.md"
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
            ["--summary", str(blocked)])
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "summary not written" in r.stdout


# ---- external pass → allowlist: expected noise explained, stale named ----
# The 11-15 row: on a clean tree the pass flagged the same WAF 403s and
# private-repo 404s every run, and a summary that always says 16 is a
# summary nobody reads. The allowlist contract: a reason on file moves a
# finding out of the summary's findings table (the log line stays,
# marked), a dead URL with no reason stays in it, an entry that matched
# nothing is itself reported as stale, and none of it can change the
# exit code — report-only, either way.

def _plant(site, base, *paths):
    p = site / "blog" / "posts" / "2026-11-01.html"
    p.write_text(p.read_text() +
                 "".join(f'  <a href="{base}{path}">x</a>\n'
                         for path in paths))


def test_allowlisted_finding_leaves_the_summary_not_the_log(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    _plant(site, base, "/gone", "/live")
    (site / "tools").mkdir()
    (site / "tools" / "external-allowlist").write_text(
        f"{base}/gone | fixture noise\n")
    summary = tmp_path / "summary.md"
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
            ["--summary", str(summary)])
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    # the log keeps the fact, now carrying its reason
    assert f"external: {base}/gone -> 404 (allowlisted: fixture noise)" \
        in r.stdout
    assert "2 unique link(s), 1 flagged" in r.stdout
    assert "1 allowlisted finding(s) with a reason on file, " \
        "0 stale allowlist entry(ies)" in r.stdout
    text = summary.read_text()
    assert "2 unique link(s), 1 flagged" in text
    assert "**1 allowlisted**" in text
    assert f"| {base}/gone | 404 | fixture noise |" in text
    assert "**0 unexplained finding(s)**" in text
    assert text.count("| http") == 1, text   # the allowlisted row only


def test_dead_url_without_a_reason_is_the_summary_finding(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    _plant(site, base, "/gone", "/missing")
    (site / "tools").mkdir()
    (site / "tools" / "external-allowlist").write_text(
        f"{base}/gone | fixture noise\n")
    summary = tmp_path / "summary.md"
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
            ["--summary", str(summary)])
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    text = summary.read_text()
    assert "2 unique link(s), 2 flagged" in text
    assert "**1 finding(s) with no reason on file:**" in text
    assert f"| {base}/missing | 404 |" in text
    assert f"| {base}/gone | 404 | fixture noise |" in text
    # one allowlisted row + one real finding row, nothing more
    assert text.count("| http") == 2, text


def test_stale_allowlist_entry_is_reported_for_pruning(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    _plant(site, base, "/gone")     # /live is not even linked this run
    (site / "tools").mkdir()
    (site / "tools" / "external-allowlist").write_text(
        f"{base}/gone | fixture noise\n"
        f"{base}/live | was flaky once\n")
    summary = tmp_path / "summary.md"
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
            ["--summary", str(summary)])
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert (f"external: allowlist entry stale (not flagged this run): "
            f"{base}/live — was flaky once") in r.stdout
    assert ("1 allowlisted finding(s) with a reason on file, "
            "1 stale allowlist entry(ies)") in r.stdout
    text = summary.read_text()
    assert "**1 stale allowlist entry(ies)**" in text
    assert f"- {base}/live — was flaky once" in text


def test_malformed_allowlist_lines_reported_never_fatal(ext_site):
    site, base, srv, hits = ext_site
    _plant(site, base, "/gone")
    (site / "tools").mkdir()
    (site / "tools" / "external-allowlist").write_text(
        "# fixture allowlist\n"
        "just a sentence\n"
        "ftp://bad | scheme\n"
        f"{base}/gone |\n"
        f"{base}/gone | fixture noise\n"
        f"{base}/gone | second entry\n")
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"})
    srv.shutdown()
    assert r.returncode == 0, \
        "a malformed allowlist is a report, never a fault: " \
        + r.stdout + r.stderr
    for expected in ("allowlist line 2: exactly one '|' separator",
                     "allowlist line 3: URL must be http(s)",
                     "allowlist line 4: empty reason",
                     "allowlist line 6:",
                     "is already listed — first entry wins"):
        assert expected in r.stdout, r.stdout
        assert expected in r.stderr, "problems are loud on stderr too"
    # the one valid entry still works, first entry wins
    assert f"(allowlisted: fixture noise)" in r.stdout


def test_skipped_pass_names_no_stale_allowlist_entries(ext_site):
    site, base, srv, hits = ext_site
    _plant(site, base, "/gone")
    (site / "tools").mkdir()
    (site / "tools" / "external-allowlist").write_text(
        f"{base}/gone | fixture noise\n")
    r = run(site, {"CHECK_SITE_PROBE_URL": "http://localhost:1/probe"})
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SKIPPED" in r.stdout and "no network" in r.stdout
    assert "stale" not in r.stdout and "stale" not in r.stderr, \
        "nothing was measured, so no entry can be called stale"
    assert "allowlisted" not in r.stdout


def test_allowlist_flag_env_and_missing_file(ext_site, tmp_path):
    site, base, srv, hits = ext_site
    _plant(site, base, "/gone")
    (site / "tools").mkdir()
    (site / "tools" / "external-allowlist").write_text(
        f"{base}/gone | from the default path\n")
    elsewhere = tmp_path / "other-allowlist"
    elsewhere.write_text(f"{base}/gone | from the override\n")
    r_flag = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
                 ["--allowlist", str(elsewhere)])
    assert "(allowlisted: from the override)" in r_flag.stdout
    r_env = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe",
                       "CHECK_SITE_ALLOWLIST": str(elsewhere)})
    assert "(allowlisted: from the override)" in r_env.stdout
    r_default = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"})
    srv.shutdown()
    assert "(allowlisted: from the default path)" in r_default.stdout
    # a named allowlist that cannot be read is a loud report, not a fault
    r_missing = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"},
                    ["--allowlist", str(tmp_path / "nope")])
    assert r_missing.returncode == 0, r_missing.stdout
    assert "allowlist unreadable" in r_missing.stdout


def test_without_an_allowlist_the_pass_is_unchanged(ext_site):
    site, base, srv, hits = ext_site
    _plant(site, base, "/gone", "/live")
    r = run(site, {"CHECK_SITE_PROBE_URL": f"{base}/probe"})
    srv.shutdown()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "allowlist" not in r.stdout and "allowlist" not in r.stderr, \
        "no file, no allowlist output — the pass runs exactly as before"
    assert f"external: {base}/gone -> 404" in r.stdout
    assert "2 unique link(s), 1 flagged" in r.stdout


def test_real_repo_allowlist_parses_with_a_reason_everywhere():
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_site_mod", CHECKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    path = REPO / "tools" / "external-allowlist"
    assert path.is_file(), "the committed allowlist must exist"
    entries, problems = mod.load_allowlist(path)
    assert problems == [], problems
    assert len(entries) >= 29, "the measured noise of 2026-12-22 is on file"
    for url, reason_text in entries.items():
        assert url.startswith(("http://", "https://"))
        assert reason_text.strip(), f"no reason for {url}"

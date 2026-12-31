#!/usr/bin/env python3
"""check_site.py — the site's house rules, executable.

The repo's conventions (AGENTS.md) were enforced by remembering them.
This script runs the gates instead:

  assets      every local src=/href= reference in an HTML page (except
              <a href> — that is the links gate) resolves to a file in
              the repo (query strings and fragments stripped)
  links       every <a href> lands: internal links resolve the way
              Pages serves them (directory URLs and the site's own
              origin-absolute URLs map to index.html), and every
              in-page anchor an internal link carries — including
              same-page #fragment links — exists in its target file
  external    http(s) links outside the site's origin get one timed
              status check each (redirects followed, one retry on a
              network error). REPORT-ONLY by design: URL and status
              are named, but no third-party answer can fail the run —
              one flaky timeout must not turn red. A run with no
              network skips the pass loudly: the probe fetch fails and
              a named SKIPPED line goes to stdout and stderr, never a
              silent pass-over. The findings are also written to the
              run summary — $GITHUB_STEP_SUMMARY, or --summary PATH —
              so a dead link shows on the job's page without anyone
              opening the log; the summary is appended, and writing it
              never changes the exit code. The pass's EXPECTED NOISE
              (WAF 403s, bot 429s, private-repo 404s that repeat every
              run) is catalogued in tools/external-allowlist, one URL
              per line as "url | reason": an allowlisted finding keeps
              its log line but leaves the summary's findings table
              carrying only the explained noise, and an allowlist
              entry that no longer matches a flagged URL is itself
              reported as STALE so the file cannot rot silently. The
              allowlist is report-only like the rest of the pass — a
              missing, malformed or stale entry never changes the exit
              code, and a genuinely dead link must never be listed in
              it: dead links are the findings the summary exists to
              surface. Default path: <root>/tools/external-allowlist
              when present; --allowlist PATH or CHECK_SITE_ALLOWLIST
              overrides. Knobs (all optional env):
              CHECK_SITE_PROBE_URL (default the site's own origin),
              CHECK_SITE_TIMEOUT (default 10 s per attempt)
  reads       REPORT-ONLY: every external URL used in more than one
              post's "Interesting reads" list is reported with every post
              that carries it (file:line). Never fails the run —
              pruning published prose is the owner's call. The stats line
              and any repeated list also land in the run summary.
              --reads-used [PATH] exports the same pass's full result —
              the sorted unique external reads URLs, one per line, to
              stdout (no PATH) or to PATH — so the daily writer can check
              the no-repeat rule against the whole archive in one read
              instead of re-deriving it. When the flag is given the
              external pass does not run at all (no probes), the export
              never lands inside the checked tree, and a run without the
              flag is byte-identical to before.
  feed        feed.xml and blog/posts/ are 1:1 — every post appears in
              exactly one <item> (link or guid), every item maps to a post
  sitemap     sitemap.xml carries every post exactly once and only lists
              pages that resolve to real files
  index       blog/index.html cards are newest-first, card every post
              exactly once, name only posts that exist, and each card's
              title matches its post's <h1> (whitespace/HTML-normalised;
              summaries are never compared — they are hand-written prose)
  busters     styles.css / script.js carry the same ?v= cache-buster on
              every page that references them (and always a buster)
  addresses   no LAN/tailnet IP literals, no .ts.net hostnames and no
              known LAN hostnames in any page — or in any other
              published text file: the feed's item text, sitemap.xml,
              robots.txt, and the CSS/JS/SVG/JSON assets (AGENTS.md:
              "Never publish network addresses")

Every fault names its file and line. Exit 0 clean, 1 on any internal
fault; external link results are reports and never affect the exit code.
Stdlib only. The only files this script ever writes are the run summary
(only when one is named — $GITHUB_STEP_SUMMARY / --summary) and the
--reads-used export (only when a PATH is given); both refuse a target
inside the checked tree, and neither can change the run's exit code.
It never writes anywhere else, never removes anything. --root DIR checks
another tree (the tests build fixture sites and drive this CLI against
them).
"""

import argparse
import html
import http.client
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

BASE = "https://pkia.github.io"
POSTS_DIR = "blog/posts"
TOOLS_DIR = "tools"
INDEX_FILE = "blog/index.html"
FEED_FILE = "feed.xml"
SITEMAP_FILE = "sitemap.xml"
ASSET_ATTRS = ("src", "href", "poster", "srcset")
POST_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}.*\.html$")
LOCAL_SKIP_PREFIXES = ("http://", "https://", "//", "mailto:", "data:", "#")
OUR_NETLOC = urlsplit(BASE).netloc
REDIRECTS = (301, 302, 303, 307, 308)

# Private / link-local / CGNAT IPv4, local IPv6, tailnet hostnames, and
# the hostnames of this deployment's own machines. None may ship in a page.
ADDR_PATTERNS = (
    ("private IPv4 address", re.compile(
        r"(?<![\d.])(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
        r"|127\.\d{1,3}\.\d{1,3}\.\d{1,3}"
        r"|169\.254\.\d{1,3}\.\d{1,3}"
        r"|192\.168\.\d{1,3}\.\d{1,3}"
        r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
        r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
        r")(?![\d.])")),
    ("local IPv6 address", re.compile(
        r"(?i)(?<![\w:])(?:fe80:[0-9a-f:]+|f[cd][0-9a-f]{2}:[0-9a-f:]+)")),
    ("tailnet hostname", re.compile(
        r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.ts\.net(?![\w-])")),
)

BUSTER_RE = re.compile(r"(styles\.css|script\.js)\?v=(\d+)")
BARE_ASSET_RE = re.compile(r"[\"']/(?:styles\.css|script\.js)(?![?.\w])")

READS_HEADING_RE = re.compile(
    r"<h2[^>]*>\s*Interesting\s+reads\s*</h2>\s*<ul[^>]*>(.*?)</ul>",
    re.S | re.I)
HREF_RE = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"']+)["']""", re.I)


class RefCollector(HTMLParser):
    """Collects asset references as (line, tag, attr, url)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.refs = []

    def handle_starttag(self, tag, attrs):
        line = self.getpos()[0]
        for attr, value in attrs:
            if attr in ASSET_ATTRS and value:
                for candidate in value.split(","):
                    url = candidate.strip().split()[0] if candidate.strip() else ""
                    self.refs.append((line, tag, attr, url))


class AnchorCollector(HTMLParser):
    """The in-page anchor names a #fragment can target: every element's
    id=, plus <a name=> for the pre-HTML5 spelling."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.names = set()

    def handle_starttag(self, tag, attrs):
        for attr, value in attrs:
            if value and attr == "id":
                self.names.add(value)
            elif value and tag == "a" and attr == "name":
                self.names.add(value)


def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def is_local(url):
    if not url or url.startswith(LOCAL_SKIP_PREFIXES):
        return False
    return True


def strip_url(url):
    url = url.split("#", 1)[0]
    return url.split("?", 1)[0]


def resolve(root, page, url):
    """Map a reference to the file it names, the way the site resolves.

    Directory-style URLs (/, /blog/, relative 'blog/') map to that
    directory's index.html, as GitHub Pages serves them.
    """
    url = strip_url(url)
    if not url:
        return None
    if url.startswith("/"):
        path = url.lstrip("/")
    else:
        path = os.path.relpath((page.parent / url).resolve(), root)
    if path == "" or path == ".":
        return root / "index.html"
    if path.endswith("/") or (root / path).is_dir():
        return root / path / "index.html"
    return root / path


def classify_href(url):
    """Sort one <a href> into what the links gate can prove.

    -> ("frag", anchor)          same-page #fragment
    -> ("internal", "path#frag") a link the site itself serves (relative,
                                 /absolute, or origin-absolute)
    -> ("external", url)         http(s) outside the site's origin
    -> (None, None)              uncheckable: mailto:, tel:, javascript:,
                                 data:, ftp:, empty
    """
    if url.startswith("#"):
        return "frag", url[1:]
    u = urlsplit(url)
    if u.scheme and u.scheme not in ("http", "https"):
        return None, None
    if u.netloc and u.netloc.lower() != OUR_NETLOC:
        if url.startswith("//"):
            return "external", "https:" + url
        return "external", url
    path = u.path
    if not path and u.netloc:
        path = "/"          # origin-absolute link to the site root
    if not path:
        return ("frag", u.fragment) if u.fragment else (None, None)
    full = path + ("#" + u.fragment if u.fragment else "")
    return "internal", full


def fetch_status(url, timeout, hops=0):
    """GET a URL's status line without reading the body (http.client, so
    the read-only source scan never sees an open-like token). Returns
    (status, "") on any HTTP answer — a 404 is an answer — and
    (None, reason) when the network itself refused."""
    if hops > 5:
        return None, "too many redirects"
    u = urlsplit(url)
    if u.scheme == "https":
        conn = http.client.HTTPSConnection(u.netloc, timeout=timeout)
    elif u.scheme == "http":
        conn = http.client.HTTPConnection(u.netloc, timeout=timeout)
    else:
        return None, f"unsupported scheme {u.scheme!r}"
    try:
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        conn.request("GET", path, headers={"User-Agent": "pkia.github.io site-check"})
        resp = conn.getresponse()
        status = resp.status
        loc = resp.getheader("Location") if status in REDIRECTS else None
        resp.close()
    except Exception as err:
        return None, f"{type(err).__name__}: {err}"
    finally:
        conn.close()
    if status in REDIRECTS and loc:
        return fetch_status(urljoin(url, loc), timeout, hops + 1)
    return status, ""


def fetch_with_retry(url, timeout, attempts=2):
    """One flaky timeout is not a verdict: a network-level failure gets a
    second attempt; an HTTP status is an answer and is final."""
    detail = ""
    for _ in range(attempts):
        status, detail = fetch_status(url, timeout)
        if status is not None:
            return status, ""
    return None, f"unreachable after {attempts} attempts ({detail})"


def load_allowlist(path):
    """Read the external pass's allowlist: one URL per line, "url | reason".

    Blank lines and #-comments are ignored. A line without exactly one
    " | " separator, an entry whose URL is not http(s), an empty
    reason, or a URL listed twice is a *problem* — reported by line
    number (first entry wins) — but never a fault: the allowlist is as
    report-only as the pass it serves. Returns (entries, problems)
    where entries is {url: reason}.
    """
    entries, problems = {}, []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as err:
        return {}, [f"allowlist unreadable — {err}"]
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.count("|") != 1:
            problems.append(f"allowlist line {lineno}: exactly one "
                            f"'|' separator expected, got {line.count('|')}")
            continue
        url, reason = (part.strip() for part in line.split("|", 1))
        if not url.startswith(("http://", "https://")):
            problems.append(f"allowlist line {lineno}: URL must be "
                            f"http(s), got {url!r}")
            continue
        if not reason:
            problems.append(f"allowlist line {lineno}: empty reason "
                            f"for {url}")
            continue
        if url in entries:
            problems.append(f"allowlist line {lineno}: {url} is already "
                            f"listed — first entry wins")
            continue
        entries[url] = reason
    return entries, problems


def allowlist_target(cli_value, root):
    """Where the allowlist comes from: --allowlist PATH wins, then
    CHECK_SITE_ALLOWLIST, then <root>/tools/external-allowlist when it
    exists (a fixture tree without one runs exactly as before)."""
    raw = str(cli_value) if cli_value else os.environ.get(
        "CHECK_SITE_ALLOWLIST", "")
    if raw.strip():
        return Path(raw.strip()).expanduser()
    default = root / TOOLS_DIR / "external-allowlist"
    return default if default.is_file() else None


def check_external(refs, allowlist=None):
    """The external pass: report-only, never exit-code-bearing.

    refs is [(file, line, url)] as found by the links gate. One timed
    check per unique URL, in parallel; every non-answer or 4xx/5xx gets a
    line naming URL and status. allowlist (a {url: reason} dict, or None
    when no allowlist is in play) moves a flagged URL whose reason is on
    file from the findings to the suppressed list — the log line stays,
    marked, but the summary's findings table keeps only the unexplained
    links. An allowlist entry that matched no flagged URL this run is
    reported as stale, so the file cannot rot silently. Returns
    (unique, flagged, skipped, findings, suppressed, stale) where
    findings is [(url, detail-or-status)], suppressed is
    [(url, status, reason)] and stale is [(url, reason)] — the same
    facts the run summary is built from, so the log and the summary can
    never disagree.
    """
    unique = sorted({u for _, _, u in refs})
    if not unique:
        return 0, 0, False, [], [], []
    probe_url = os.environ.get("CHECK_SITE_PROBE_URL", BASE)
    timeout = float(os.environ.get("CHECK_SITE_TIMEOUT", "10"))
    status, detail = fetch_status(probe_url, timeout)
    if status is None:
        line = f"external: SKIPPED — no network (probe {probe_url}: {detail})"
        print(line)
        print(line, file=sys.stderr)
        # nothing was measured, so no allowlist entry can be called stale
        return len(unique), 0, True, [(probe_url, detail)], [], []
    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {u: pool.submit(fetch_with_retry, u, timeout) for u in unique}
        for u, fut in futures.items():
            results[u] = fut.result()
    flagged = 0
    findings = []
    suppressed = []
    for u in unique:
        status, detail = results[u]
        if status is None or status >= 400:
            flagged += 1
            shown = detail or status
            reason = allowlist.get(u) if allowlist else None
            if reason is not None:
                suppressed.append((u, shown, reason))
                print(f"external: {u} -> {shown} (allowlisted: {reason})")
            else:
                findings.append((u, shown))
                print(f"external: {u} -> {shown}")
    stale = []
    if allowlist:
        matched = {u for u, _, _ in suppressed}
        for u, reason in sorted(allowlist.items()):
            if u not in matched:
                stale.append((u, reason))
                print(f"external: allowlist entry stale (not flagged "
                      f"this run): {u} — {reason}")
    print(f"external: {len(unique)} unique link(s), {flagged} flagged")
    if allowlist is not None:
        print(f"external: {len(suppressed)} allowlisted finding(s) with a "
              f"reason on file, {len(stale)} stale allowlist entry(ies)")
    return len(unique), flagged, False, findings, suppressed, stale


def summary_target(cli_value):
    """Where the run summary goes: --summary PATH wins, else the CI
    mechanism ($GITHUB_STEP_SUMMARY). Empty/absent means write nothing."""
    raw = cli_value or os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not raw.strip():
        return None
    return Path(raw.strip()).expanduser()


def render_summary(unique, findings, skipped, probe_detail="",
                   suppressed=(), stale=()):
    """The summary block: markdown, one row per flagged link.

    skipped means the pass could not measure anything — that is stated
    as such, never rendered as a clean result. suppressed are the
    flagged links whose reason is on file (expected noise — a table
    with the reason, so the count stays honest); findings are the links
    nobody has explained, which is the list the summary exists for.
    stale are allowlist entries that matched nothing this run — listed
    for pruning. With no allowlist in play the block is exactly what
    it has always been.
    """
    lines = ["## External link check", ""]
    if skipped:
        lines += [f"**SKIPPED — no network** (probe unreachable: "
                  f"{probe_detail}). This says nothing about the links.", ""]
        return "\n".join(lines)
    if not unique:
        lines += ["**0 external links** — nothing to check.", ""]
        return "\n".join(lines)
    if findings or suppressed:
        lines += [f"**{unique} unique link(s), "
                  f"{len(findings) + len(suppressed)} flagged** — "
                  "report-only; this does not affect the run's verdict.",
                  ""]
        if suppressed:
            lines += [f"**{len(suppressed)} allowlisted** — expected noise, "
                      "reason on file:", "",
                      "| URL | Status | Reason |", "| --- | --- | --- |"]
            for url, shown, reason in suppressed:
                lines.append(f"| {url} | {shown} | {reason} |")
            lines.append("")
        if findings:
            if suppressed:
                lines += [f"**{len(findings)} finding(s) with no reason on "
                          "file:**", ""]
            lines += ["| URL | Status |", "| --- | --- |"]
            for url, shown in findings:
                lines.append(f"| {url} | {shown} |")
            lines.append("")
        else:
            lines += ["**0 unexplained finding(s)** — every flagged link "
                      "has a reason on file.", ""]
    else:
        lines += [f"**{unique} unique link(s), 0 flagged** — no findings: "
                  "every external link answered.", ""]
    if stale:
        lines += [f"**{len(stale)} stale allowlist entry(ies)** — not "
                  "flagged this run; prune or re-verify them:", ""]
        for url, reason in stale:
            lines.append(f"- {url} — {reason}")
        lines.append("")
    return "\n".join(lines)


def write_summary(path, block, root):
    """Append the block to the summary file. Never writes inside the
    checked tree; a failure is reported and swallowed so the summary can
    never change the run's verdict or its exit code."""
    try:
        target = path.resolve()
    except OSError as err:
        print(f"external: summary not written — {err}")
        return False
    if target == root or root in target.parents:
        print(f"external: summary not written — {target} is inside the "
              "checked tree")
        return False
    try:
        existing = target.read_bytes()
    except OSError:
        existing = b""
    sep = b"" if not existing or existing.endswith(b"\n") else b"\n"
    try:
        target.write_bytes(existing + sep + block.encode("utf-8"))
    except OSError as err:
        print(f"external: summary not written — {err}")
        return False
    print(f"external: findings written to the run summary ({target})")
    return True


def write_reads_used(path, urls, root):
    """Write the sorted unique reads URLs, one per line, to PATH — never
    inside the checked tree. A refusal or failure is reported and
    swallowed, exactly like the summary write: the export must never
    change the run's verdict. Returns True when the file was written."""
    try:
        target = path.resolve()
    except OSError as err:
        print(f"reads-used: not written — {err}")
        return False
    if target == root or root in target.parents:
        print(f"reads-used: not written — {target} is inside the "
              "checked tree")
        return False
    out = "".join(u + "\n" for u in urls).encode("utf-8")
    try:
        target.write_bytes(out)
    except OSError as err:
        print(f"reads-used: not written — {err}")
        return False
    print(f"reads-used: {len(urls)} unique reads URL(s) written to {target}")
    return True


def reads_links(text):
    """The external http(s) links in one post's 'Interesting reads' list,
    as [(url, line)], in order and once per post. Returns None when the
    post carries no such section."""
    m = READS_HEADING_RE.search(text)
    if m is None:
        return None
    links = []
    seen = set()
    for hm in HREF_RE.finditer(m.group(1)):
        url = html.unescape(hm.group(1)).strip()
        split = urlsplit(url)
        if split.scheme.lower() not in ("http", "https") or not split.netloc:
            continue
        if split.netloc.lower() == OUR_NETLOC:
            continue
        if url in seen:
            continue
        seen.add(url)
        line = line_of(text, m.start(1) + hm.start())
        links.append((url, line))
    return links


def check_reads(root):
    """Report-only no-repeat pass over the posts' 'Interesting reads'
    lists. Returns (repeats, stats, uses) where repeats is a list of
    (url, [(post rel, line), ...]) for every external URL carried by
    more than one post, oldest post first; stats holds the counts; and
    uses is the full {url: [(post rel, line), ...]} map — the export
    (--reads-used) and the stats are built from the same walk, so the
    exported list and the counts line can never disagree."""
    post_dir = root / POSTS_DIR
    post_files = sorted(post_dir.glob("*.html")) if post_dir.is_dir() else []
    uses = {}
    posts_with_reads = 0
    for path in post_files:
        if not POST_NAME_RE.match(path.name):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        links = reads_links(text)
        if links is None:
            continue
        posts_with_reads += 1
        for url, line in links:
            uses.setdefault(url, []).append((rel(root, path), line))
    repeats = [(url, where) for url, where in uses.items() if len(where) > 1]
    repeats.sort(key=lambda uw: (uw[1][0][0], uw[0]))
    stats = {"posts_with_reads": posts_with_reads, "unique_urls": len(uses)}
    return repeats, stats, uses


def render_reads_summary(repeats, stats):
    """The reads no-repeat block for the run summary (markdown)."""
    lines = ["## Reads no-repeat check", "",
             f"{stats['posts_with_reads']} post(s) carry an Interesting "
             f"reads list, {stats['unique_urls']} unique external link(s), "
             f"{len(repeats)} repeated — report-only; pruning published "
             "prose is the owner's call.", ""]
    for url, where in repeats:
        posts = ", ".join(f"{p}:{line}" for p, line in where)
        lines.append(f"- {url} — {len(where)} posts: {posts}")
    if repeats:
        lines.append("")
    return "\n".join(lines)


def find_faults(root):
    faults = []

    def fault(gate, path, line, message):
        faults.append(f"FAIL {path}:{line} {gate}: {message}")

    # ---- page inventory -------------------------------------------------
    html_files = sorted(p for p in root.rglob("*.html") if ".git" not in p.parts)
    post_dir = root / POSTS_DIR
    post_files = sorted(post_dir.glob("*.html")) if post_dir.is_dir() else []
    bad_names = [p for p in post_files if not POST_NAME_RE.match(p.name)]
    for p in bad_names:
        fault("posts", rel(root, p), 1,
              f"post filename does not start with YYYY-MM-DD: {p.name}")
    posts = {p.name: p for p in post_files if POST_NAME_RE.match(p.name)}
    post_urls = {f"{BASE}/{POSTS_DIR}/{name}": name for name in posts}

    # ---- gate: asset references resolve ----------------------------------
    total_refs = 0
    for page in html_files:
        parser = RefCollector()
        parser.feed(page.read_text(encoding="utf-8", errors="replace"))
        for line, tag, attr, url in parser.refs:
            if tag == "a" or not is_local(url):
                continue        # <a href> belongs to the links gate
            total_refs += 1
            target = resolve(root, page, url)
            if target is None or not target.is_file():
                fault("assets", rel(root, page), line,
                      f"{attr}={url!r} does not resolve to a file")

    # ---- gate: every <a href> lands (internal links + anchors) -----------
    anchors_cache = {}

    def anchors_of(path):
        key = str(path)
        if key not in anchors_cache:
            p = AnchorCollector()
            p.feed(path.read_text(encoding="utf-8", errors="replace"))
            anchors_cache[key] = p.names
        return anchors_cache[key]

    total_links = 0
    external_refs = []
    for page in html_files:
        parser = RefCollector()
        parser.feed(page.read_text(encoding="utf-8", errors="replace"))
        page_anchors = None
        for line, tag, attr, url in parser.refs:
            if tag != "a" or attr != "href":
                continue
            kind, detail = classify_href(url)
            if kind is None or detail is None:
                continue
            if kind == "external":
                external_refs.append((page, line, url))
                continue
            total_links += 1
            if kind == "frag":
                if page_anchors is None:
                    page_anchors = anchors_of(page)
                if detail and detail not in page_anchors:
                    fault("links", rel(root, page), line,
                          f"anchor '#{detail}' not found on this page")
                continue
            target = resolve(root, page, detail)
            frag = detail.split("#", 1)[1] if "#" in detail else ""
            if not target.is_file():
                fault("links", rel(root, page), line,
                      f"href {url!r} does not resolve to a file")
            elif frag and frag not in anchors_of(target):
                fault("links", rel(root, page), line,
                      f"anchor '#{frag}' not found in "
                      f"{target.relative_to(root).as_posix()}")

    # ---- gate: feed.xml is 1:1 with posts --------------------------------
    feed_path = root / FEED_FILE
    feed = feed_path.read_text(encoding="utf-8") if feed_path.is_file() else ""
    feed_items = list(re.finditer(r"<item>(.*?)</item>", feed, re.S))
    channel_end = feed.find("</channel>")
    feed_end_line = line_of(feed, channel_end) if channel_end != -1 else 1
    seen = {}
    for item in feed_items:
        iline = line_of(feed, item.start())
        block = item.group(1)
        urls = set()
        for tag in ("link", "guid"):
            m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", block, re.S)
            if m:
                urls.add(m.group(1).strip())
        mapped = {u for u in urls if u in post_urls}
        if not mapped:
            fault("feed", FEED_FILE, iline,
                  f"item maps to no post (link/guid: {sorted(urls) or 'none'})")
            continue
        for u in mapped:
            name = post_urls[u]
            if name in seen:
                fault("feed", FEED_FILE, iline,
                      f"post {name} appears in a second item (first at line "
                      f"{seen[name]})")
            seen[name] = iline
    for name in sorted(set(posts) - set(seen)):
        fault("feed", FEED_FILE, feed_end_line,
              f"post {name} has no feed item")

    # ---- gate: sitemap.xml lists every post once, only real pages --------
    sm_path = root / SITEMAP_FILE
    sm = sm_path.read_text(encoding="utf-8") if sm_path.is_file() else ""
    sm_end = sm.find("</urlset>")
    sm_end_line = line_of(sm, sm_end) if sm_end != -1 else 1
    sm_seen = {}
    for m in re.finditer(r"<loc>(.*?)</loc>", sm, re.S):
        loc = m.group(1).strip()
        sline = line_of(sm, m.start())
        path = loc[len(BASE) + 1:] if loc.startswith(BASE + "/") else None
        if path is None:
            fault("sitemap", SITEMAP_FILE, sline,
                  f"loc outside {BASE}: {loc}")
            continue
        if path == "":
            target = root / "index.html"
        elif path.endswith("/"):
            target = root / path / "index.html"
        else:
            target = root / path
        if not target.is_file():
            fault("sitemap", SITEMAP_FILE, sline,
                  f"loc resolves to no file: {loc}")
            continue
        if path.startswith(POSTS_DIR + "/"):
            name = path[len(POSTS_DIR) + 1:]
            if name not in posts:
                fault("sitemap", SITEMAP_FILE, sline,
                      f"loc names a non-post under {POSTS_DIR}/: {name}")
            elif name in sm_seen:
                fault("sitemap", SITEMAP_FILE, sline,
                      f"post {name} listed again (first at line {sm_seen[name]})")
            else:
                sm_seen[name] = sline
    for name in sorted(set(posts) - set(sm_seen)):
        fault("sitemap", SITEMAP_FILE, sm_end_line,
              f"post {name} missing from sitemap")

    # ---- gate: blog index newest-first, every post carded once -----------
    idx_path = root / INDEX_FILE
    idx = idx_path.read_text(encoding="utf-8") if idx_path.is_file() else ""
    cards = []          # (line, post name)
    title_cards = []    # (line, post name, card title text)
    for m in re.finditer(r'<article class="post-card[^"]*">(.*?)</article>',
                         idx, re.S):
        block = m.group(1)
        base_line = line_of(idx, m.start())
        link = re.search(
            r'<h2[^>]*>\s*<a href="/blog/posts/([^"]+)"[^>]*>(.*?)</a>\s*</h2>',
            block, re.S)
        if link is None:
            # an article without the standard heading still counts as a
            # card for ordering/coverage (its post link is still a card)
            for lm in re.finditer(r'href="/blog/posts/([^"]+)"', block):
                line = base_line + block.count("\n", 0, lm.start())
                cards.append((line, lm.group(1)))
            continue
        line = base_line + block.count("\n", 0, link.start())
        name = link.group(1)
        cards.append((line, name))
        title_cards.append((line, name, link.group(2)))
    prev_date = None
    for line, name in cards:
        date = name[:10]
        if prev_date is not None and date > prev_date:
            fault("index", INDEX_FILE, line,
                  f"card out of order: {name} sits after a newer card "
                  f"({prev_date} > … > {date})")
        prev_date = date
    card_names = [n for _, n in cards]
    for name in sorted(set(posts) - set(card_names)):
        fault("index", INDEX_FILE, 1, f"post {name} has no index card")
    for name, first_line in sorted({n: l for l, n in reversed(cards)}.items()):
        if card_names.count(name) > 1:
            fault("index", INDEX_FILE, first_line,
                  f"post {name} carded more than once")
    for line, name, raw_title in title_cards:
        post_path = root / POSTS_DIR / name
        if name not in posts or not post_path.is_file():
            fault("index", INDEX_FILE, line,
                  f"card names {POSTS_DIR}/{name}, which does not exist")
            continue
        post_text = post_path.read_text(encoding="utf-8", errors="replace")
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", post_text, re.S)
        if h1 is None:
            fault("index", INDEX_FILE, line,
                  f"card for {POSTS_DIR}/{name} has no <h1> to compare in "
                  f"{POSTS_DIR}/{name}")
            continue
        card_title = normalise_text(raw_title)
        post_title = normalise_text(h1.group(1))
        if card_title != post_title:
            h1_line = line_of(post_text, h1.start())
            fault("index", INDEX_FILE, line,
                  f"card title {card_title!r} for {POSTS_DIR}/{name} does "
                  f"not match <h1> at {POSTS_DIR}/{name}:{h1_line} "
                  f"({post_title!r})")

    # ---- gate: uniform cache-busters --------------------------------------
    busters = {}   # asset -> {version: count}
    for page in html_files:
        text = page.read_text(encoding="utf-8", errors="replace")
        for m in BUSTER_RE.finditer(text):
            asset, version = m.group(1), m.group(2)
            busters.setdefault(asset, {}).setdefault(version, 0)
            busters[asset][version] += 1
        for m in BARE_ASSET_RE.finditer(text):
            fault("cache-buster", rel(root, page), line_of(text, m.start()),
                  f"/{m.group(0).split('/')[-1]} referenced without a ?v= "
                  f"cache-buster")
    modes = {}
    for asset, versions in sorted(busters.items()):
        mode = max(versions, key=lambda v: versions[v])
        modes[asset] = mode
        for page in html_files:
            text = page.read_text(encoding="utf-8", errors="replace")
            for m in BUSTER_RE.finditer(text):
                if m.group(1) == asset and m.group(2) != mode:
                    fault("cache-buster", rel(root, page), line_of(text, m.start()),
                          f"{asset}?v={m.group(2)} differs from the site's "
                          f"v={mode}")

    # ---- gate: no network addresses ---------------------------------------
    # Pages, plus every other published text file: the feed's item text,
    # the sitemap, robots.txt, and the CSS/JS/SVG/JSON assets. A private
    # address can ride in a feed description, a robots directive or an
    # SVG <desc> exactly as it can ride in a page.
    addr_files = list(html_files)
    for extra in (feed_path, sm_path, root / "robots.txt"):
        if extra.is_file() and extra not in addr_files:
            addr_files.append(extra)
    for pattern in ("*.css", "*.js", "*.svg", "*.json"):
        for p in sorted(root.rglob(pattern)):
            if ".git" not in p.parts and p not in addr_files:
                addr_files.append(p)
    for text_file in addr_files:
        text = text_file.read_text(encoding="utf-8", errors="replace")
        for lineno, text_line in enumerate(text.splitlines(), 1):
            for label, addr_pattern in ADDR_PATTERNS:
                m = addr_pattern.search(text_line)
                if m:
                    fault("addresses", rel(root, text_file), lineno,
                          f"{label} in published text: {m.group(0)!r}")

    return faults, {
        "pages": len(html_files),
        "posts": len(posts),
        "feed_items": len(feed_items),
        "sitemap_locs": len(re.findall(r"<loc>", sm)),
        "cards": len(cards),
        "asset_refs": total_refs,
        "internal_links": total_links,
        "external_refs": len(external_refs),
        "busters": modes,
        "addr_files": len(addr_files),
    }, external_refs


def rel(root, path):
    return Path(path).relative_to(root).as_posix()


def normalise_text(fragment):
    """HTML fragment -> comparable text: tags stripped, entities decoded,
    all whitespace collapsed to single spaces."""
    text = re.sub(r"<[^>]+>", "", fragment)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent,
                    help="site tree to check (default: this repo)")
    ap.add_argument("--summary", default=None,
                    help="append the external-link findings to this file "
                         "(default: $GITHUB_STEP_SUMMARY when set, else none)")
    ap.add_argument("--allowlist", default=None, type=Path,
                    help="the external pass's allowlist, one 'url | reason' "
                         "per line (default: <root>/tools/external-allowlist "
                         "when present; CHECK_SITE_ALLOWLIST overrides)")
    ap.add_argument("--reads-used", nargs="?", const="-", default=None,
                    metavar="PATH",
                    help="export the sorted unique external reads URLs, one "
                         "per line, to PATH (or to stdout when no PATH is "
                         "given); the external pass does not run (no probes)")
    args = ap.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        print(f"FAIL {root}: not a directory")
        return 1
    allow_path = allowlist_target(args.allowlist, root)
    entries, problems = load_allowlist(allow_path) if allow_path else ({}, [])
    for problem in problems:
        print(f"external: {problem}")
        print(f"external: {problem}", file=sys.stderr)
    faults, stats, external_refs = find_faults(root)
    for line in faults:
        print(line)
    if faults:
        print(f"site-check: {len(faults)} fault(s) in {stats['pages']} pages")
        return 1
    reads_repeats, reads_stats, reads_uses = check_reads(root)
    for url, where in reads_repeats:
        carried = ", ".join(f"{p}:{line}" for p, line in where)
        print(f"reads: repeat {url} — in {len(where)} posts: {carried}")
    print(f"reads: {reads_stats['posts_with_reads']} post(s) with an "
          f"Interesting reads section, {reads_stats['unique_urls']} unique "
          f"external link(s), {len(reads_repeats)} repeated (report-only)")
    # --reads-used: the export replaces the external pass (no probes), so
    # a consumer asking for the list never pays for network checks; the
    # reads report above still prints, unchanged.
    if args.reads_used == "-":
        for url in sorted(reads_uses):
            print(url)
    elif args.reads_used is not None:
        write_reads_used(Path(args.reads_used).expanduser(),
                         sorted(reads_uses), root)
    if args.reads_used is None:
        ext_checked, _ext_flagged, ext_skipped, findings, suppressed, \
            stale = check_external(external_refs, entries if allow_path else None)
    else:
        ext_checked, ext_skipped = 0, False
        findings, suppressed, stale = [], [], []
    summary = summary_target(args.summary)
    if summary is not None:
        if args.reads_used is None:
            probe_detail = findings[0][1] if (ext_skipped and findings) else ""
            block = render_summary(ext_checked, findings, ext_skipped,
                                   probe_detail, suppressed, stale)
            block = block.rstrip("\n") + "\n\n" + render_reads_summary(
                reads_repeats, reads_stats)
        else:
            # the external pass did not run: saying "0 external links"
            # would be a claim this run never measured, so only the
            # reads block is written
            block = render_reads_summary(reads_repeats, reads_stats)
        write_summary(summary, block, root)
    busters = ", ".join(f"{a} v={v}" for a, v in stats["busters"].items()) or "none"
    if args.reads_used is not None:
        # honest note: the external links were counted but not probed —
        # the export asked for the reads list, not the network
        links_note = (f"links {stats['internal_links']} internal / "
                      f"{stats['external_refs']} external (not probed: "
                      "--reads-used)")
    else:
        links_note = (f"links {stats['internal_links']} internal / "
                      f"{ext_checked} external")
        if ext_skipped:
            links_note += " (external skipped: no network)"
    print(f"OK — {stats['pages']} pages, {stats['posts']} posts, feed "
          f"{stats['feed_items']} items, sitemap {stats['sitemap_locs']} locs, "
          f"index {stats['cards']} cards, {stats['asset_refs']} asset refs, "
          f"busters {busters}, no network addresses in "
          f"{stats['addr_files']} files, {links_note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Generate Moyuin's GitHub profile languages.svg from actual authored commits (including forks)."""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

USERNAME = os.environ.get("GH_USERNAME", "Moyuin-aka")
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("PROFILE_STATS_PAT", "")
LOOKBACK_DAYS = int(os.environ.get("LANG_LOOKBACK_DAYS", "365"))
MAX_REPOS = int(os.environ.get("LANG_MAX_REPOS", "45"))
MAX_COMMITS_PER_REPO = int(os.environ.get("LANG_MAX_COMMITS_PER_REPO", "30"))
TOP_N = int(os.environ.get("LANG_TOP_N", "6"))
MAX_FILE_CHURN = int(os.environ.get("LANG_MAX_FILE_CHURN", "1200"))
OUTPUT_PATH = Path(os.environ.get("LANG_OUTPUT", "profile/languages.svg"))

EXT_TO_LANG: dict[str, str] = {
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".astro": "Astro",
    ".swift": "Swift",
    ".py": "Python",
    ".rs": "Rust",
    ".go": "Go",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".hh": "C++",
    ".c": "C",
    ".h": "C++",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".java": "Java",
    ".kt": "Kotlin",
    ".rb": "Ruby",
    ".zig": "Zig",
    ".sol": "Solidity",
}

EXCLUDED_PATH_RE = re.compile(
    r"(?:^|/)(?:node_modules|dist|build|\.vercel|\.next|\.astro|\.nuxt|vendor|third_party|__pycache__|target|\.build|Pods|public/assets|assets/vendor|static/js)/"
    r"|\.min\.(?:js|css)$|\.d\.ts$|\.bundle\.js$|\.map$|package-lock\.json$|pnpm-lock\.yaml$|yarn\.lock$",
    re.IGNORECASE,
)

# Languages intentionally excluded from the bar (markup/styles/legacy)
HIDE_LANGS = {
    s.strip().lower()
    for s in os.environ.get("LANG_HIDE", "JavaScript").split(",")
    if s.strip()
}

PURPLE_STOPS = [
    "#7C3AED",
    "#8B5CF6",
    "#A78BFA",
    "#C4B5FD",
]


def gh_get(path: str, params: dict[str, str] | None = None):
    url = f"https://api.github.com{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {TOKEN}",
            "User-Agent": "moyuin-profile-languages/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 409, 422):
            return None
        raise


def list_recent_repos(since_iso: str) -> list[dict]:
    repos: list[dict] = []
    page = 1
    while len(repos) < MAX_REPOS:
        batch = gh_get(
            "/user/repos",
            {
                "affiliation": "owner,collaborator",
                "sort": "pushed",
                "direction": "desc",
                "per_page": "100",
                "page": str(page),
            },
        )
        if not batch:
            break
        for repo in batch:
            if repo.get("archived"):
                continue
            pushed = repo.get("pushed_at") or ""
            if pushed and pushed < since_iso:
                return repos[:MAX_REPOS]
            # Skip the profile repo itself
            if repo.get("full_name", "").lower() == f"{USERNAME.lower()}/{USERNAME.lower()}":
                continue
            repos.append(repo)
            if len(repos) >= MAX_REPOS:
                break
        if len(batch) < 100:
            break
        page += 1
    return repos[:MAX_REPOS]


def classify_file(filename: str) -> str | None:
    if not filename or EXCLUDED_PATH_RE.search(filename):
        return None
    lower = filename.lower()
    for ext, lang in EXT_TO_LANG.items():
        if lower.endswith(ext):
            if lang.lower() in HIDE_LANGS:
                return None
            return lang
    return None


def collect_repo_stats(repo: dict, since_iso: str) -> dict[str, int]:
    full_name = repo["full_name"]
    commits = gh_get(
        f"/repos/{full_name}/commits",
        {
            "author": USERNAME,
            "since": since_iso,
            "per_page": str(MAX_COMMITS_PER_REPO),
        },
    )
    if not isinstance(commits, list) or not commits:
        return {}

    counts: dict[str, int] = defaultdict(int)
    for c in commits:
        # Skip merge commits (2+ parents) so upstream merges in forks don't inflate stats
        if len(c.get("parents") or []) > 1:
            continue
        sha = c.get("sha")
        if not sha:
            continue
        detail = gh_get(f"/repos/{full_name}/commits/{sha}")
        if not isinstance(detail, dict):
            continue
        for f in detail.get("files") or []:
            lang = classify_file(f.get("filename") or "")
            if not lang:
                continue
            # Weight additions higher than pure deletions; cap huge single-file churn
            additions = int(f.get("additions") or 0)
            deletions = int(f.get("deletions") or 0)
            score = min(additions + deletions // 3, MAX_FILE_CHURN)
            if score > 0:
                counts[lang] += score
    return counts


def mix_hex(a: str, b: str, ratio: float) -> str:
    ra, ga, ba = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
    rb, gb, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
    return "#{:02X}{:02X}{:02X}".format(
        round(ra + (rb - ra) * ratio),
        round(ga + (gb - ga) * ratio),
        round(ba + (bb - ba) * ratio),
    )


def gradient_color(index: int, total: int) -> str:
    if total <= 1:
        return PURPLE_STOPS[0]
    t = index / (total - 1)
    pos = t * (len(PURPLE_STOPS) - 1)
    left = min(int(pos), len(PURPLE_STOPS) - 2)
    return mix_hex(PURPLE_STOPS[left], PURPLE_STOPS[left + 1], pos - left)


def xml_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_svg(langs: list[tuple[str, float]]) -> str:
    width = 300
    pad_x = 25
    bar_w = width - pad_x * 2
    bar_h = 8
    bar_y = 20
    rows = (len(langs) + 1) // 2
    height = 46 + rows * 25 + 10

    bar_rects = []
    cur_x = 0.0
    for idx, (name, pct) in enumerate(langs):
        seg_w = (pct / 100.0) * bar_w
        color = gradient_color(idx, len(langs))
        bar_rects.append(
            f'      <rect mask="url(#rect-mask)" data-testid="lang-progress" '
            f'x="{cur_x:.2f}" y="0" width="{seg_w + 0.5:.2f}" height="{bar_h}" fill="{color}" />'
        )
        cur_x += seg_w

    legend_items = []
    left_col = langs[:rows]
    right_col = langs[rows:]
    for col_idx, col in enumerate((left_col, right_col)):
        col_x = 0 if col_idx == 0 else 150
        for row_idx, (name, pct) in enumerate(col):
            global_idx = row_idx if col_idx == 0 else rows + row_idx
            color = gradient_color(global_idx, len(langs))
            y = row_idx * 25
            label = f"{xml_escape(name)} {pct:.2f}%"
            legend_items.append(
                f'        <g transform="translate({col_x}, {y})">\n'
                f'          <circle cx="5" cy="6" r="5" fill="{color}" />\n'
                f'          <text data-testid="lang-name" x="15" y="10" class="lang-name">{label}</text>\n'
                f'        </g>'
            )

    return f'''<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Languages">
  <style>
    .lang-name {{
      font: 400 11px 'Segoe UI', Ubuntu, Sans-Serif;
      fill: #B799FF;
    }}
  </style>
  <rect x="0.5" y="0.5" rx="4.5" height="99%" width="{width - 1}" fill="#00000000" stroke-opacity="0" />
  <g transform="translate(0, {bar_y})">
    <svg x="{pad_x}">
      <mask id="rect-mask">
        <rect x="0" y="0" width="{bar_w}" height="{bar_h}" fill="white" rx="5" />
      </mask>
{chr(10).join(bar_rects)}
      <g transform="translate(0, 25)">
{chr(10).join(legend_items)}
      </g>
    </svg>
  </g>
</svg>
'''


def main() -> int:
    if not TOKEN:
        print("Missing GITHUB_TOKEN or PROFILE_STATS_PAT", file=sys.stderr)
        return 1

    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=LOOKBACK_DAYS)
    since_iso = since.strftime("%Y-%m-%dT%H:%M:%SZ")

    repos = list_recent_repos(since_iso)
    print(f"Scanning {len(repos)} recently active repos (incl. forks) since {since_iso[:10]}...")

    totals: dict[str, int] = defaultdict(int)
    per_repo_summary: list[tuple[str, bool, dict[str, int]]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(collect_repo_stats, r, since_iso): r for r in repos}
        for fut in as_completed(futs):
            repo = futs[fut]
            try:
                stats = fut.result()
            except Exception as exc:
                print(f"  warn: {repo['full_name']}: {exc}", file=sys.stderr)
                continue
            if stats:
                per_repo_summary.append((repo["name"], bool(repo.get("fork")), dict(stats)))
                for lang, score in stats.items():
                    totals[lang] += score

    if not totals:
        print("No authored source commits found; keeping existing SVG.", file=sys.stderr)
        return 1

    ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)[:TOP_N]
    total_score = sum(v for _, v in ranked)
    langs = [(name, (score / total_score) * 100.0) for name, score in ranked]

    print("Top languages (authored commits, incl. forks):")
    for name, pct in langs:
        print(f"  {name}: {pct:.2f}% ({totals[name]} weighted lines)")
    forks_counted = [name for name, is_fork, _ in per_repo_summary if is_fork]
    if forks_counted:
        print(f"Forks included: {', '.join(sorted(forks_counted))}")

    if "--dry-run" not in sys.argv:
        OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT_PATH.write_text(render_svg(langs), encoding="utf-8")
        print(f"Wrote {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

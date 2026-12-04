"""Generate Finshala-themed live GitHub Analytics SVG via GitHub GraphQL API."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from fonts_css import FONTS_CSS

BASE_QUERY = """
query($login: String!) {
  user(login: $login) {
    createdAt
    followers { totalCount }
    contributionsCollection {
      contributionYears
    }
    repositories(
      first: 100
      ownerAffiliations: OWNER
      isFork: false
      privacy: PUBLIC
      orderBy: {field: STARGAZERS, direction: DESC}
    ) {
      totalCount
      nodes {
        name
        stargazerCount
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
            }
          }
        }
      }
    }
  }
}
"""


def run_graphql(query: str, variables: dict, token: str) -> dict:
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "2bhavyasodhi7-profile-analytics",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "errors" in data and not data.get("data"):
        raise RuntimeError(f"GraphQL error: {data['errors']}")
    return data["data"]


def fetch_github_stats(username: str, token: str) -> dict:
    base = run_graphql(BASE_QUERY, {"login": username}, token)
    user = base["user"]
    now = datetime.now(timezone.utc)
    years = sorted(set(user["contributionsCollection"].get("contributionYears") or [now.year]))

    # Query every contribution year cleanly in a single GraphQL request for all-time totals
    year_blocks = []
    for yr in years:
        start = f"{yr}-01-01T00:00:00Z"
        end = now.strftime("%Y-%m-%dT%H:%M:%SZ") if yr == now.year else f"{yr}-12-31T23:59:59Z"
        year_blocks.append(
            f'y{yr}: contributionsCollection(from: "{start}", to: "{end}") {{ '
            f'totalCommitContributions totalPullRequestContributions '
            f'totalIssueContributions totalRepositoryContributions '
            f'contributionCalendar {{ totalContributions weeks {{ contributionDays {{ date contributionCount }} }} }} '
            f'}}'
        )

    years_query = f'query($login: String!) {{ user(login: $login) {{ {" ".join(year_blocks)} }} }}'
    years_data = run_graphql(years_query, {"login": username}, token)["user"]

    today_str = now.strftime("%Y-%m-%d")
    total_contribs = 0
    total_commits = 0
    total_prs = 0
    day_map: dict[str, int] = {}

    for yr in years:
        col = years_data.get(f"y{yr}") or {}
        cal = col.get("contributionCalendar") or {}
        total_contribs += int(cal.get("totalContributions", 0))
        total_commits += int(col.get("totalCommitContributions", 0))
        total_prs += int(col.get("totalPullRequestContributions", 0))
        for week in cal.get("weeks", []):
            for day in week.get("contributionDays", []):
                d_str = day["date"]
                if d_str <= today_str:
                    cnt = int(day["contributionCount"])
                    if cnt > day_map.get(d_str, 0) or d_str not in day_map:
                        day_map[d_str] = cnt

    all_days = [{"date": d, "contributionCount": day_map[d]} for d in sorted(day_map)]

    return {
        "createdAt": user.get("createdAt", ""),
        "totalContributions": total_contribs,
        "totalCommits": total_commits,
        "totalPRs": total_prs,
        "days": all_days,
        "repositories": user["repositories"],
    }


def compute_streaks(days: list[dict]) -> tuple[int, int]:
    longest = 0
    running = 0
    for d in days:
        if d["contributionCount"] > 0:
            running += 1
            if running > longest:
                longest = running
        else:
            running = 0

    # Current streak: if today has 0 so far, allow yesterday's active run
    current = 0
    idx = len(days) - 1
    if idx >= 0 and days[idx]["contributionCount"] == 0:
        idx -= 1
    while idx >= 0 and days[idx]["contributionCount"] > 0:
        current += 1
        idx -= 1

    return current, longest


def render_analytics_svg(user_data: dict, username: str) -> str:
    all_days = user_data["days"]
    total_contribs = int(user_data["totalContributions"])
    current_streak, longest_streak = compute_streaks(all_days)
    commits = int(user_data["totalCommits"])
    prs = int(user_data["totalPRs"])
    commits_prs = commits + prs

    repos_info = user_data["repositories"]
    repo_count = int(repos_info["totalCount"])
    stars = sum(int(r.get("stargazerCount", 0)) for r in repos_info.get("nodes", []))

    # Language bytes aggregation
    lang_bytes: dict[str, int] = {}
    for repo in repos_info.get("nodes", []):
        for edge in repo.get("languages", {}).get("edges", []):
            name = edge["node"]["name"]
            lang_bytes[name] = lang_bytes.get(name, 0) + int(edge["size"])

    total_bytes = sum(lang_bytes.values()) or 1
    top_langs = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)[:5]
    if not top_langs:
        top_langs = [("Python", 1)]

    # Build chronological weekly buckets from first active contribution up to today
    first_active = next((i for i, d in enumerate(all_days) if d["contributionCount"] > 0), 0)
    active_days = all_days[first_active:] if all_days else [
        {"date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "contributionCount": 0}
    ]

    week_buckets: list[tuple[str, int]] = []
    for i in range(0, len(active_days), 7):
        chunk = active_days[i : i + 7]
        week_buckets.append((chunk[0]["date"], sum(int(d["contributionCount"]) for d in chunk)))

    counts = [cnt for _, cnt in week_buckets]
    peak = max(counts) if counts else 1
    scale_max = max(peak, 4)
    avg = sum(counts) / max(len(counts), 1)

    # Chart geometry inside left bento panel (x=48..672, y=276..496)
    cx0, cx1 = 76.0, 644.0
    cy0, cy1 = 336.0, 452.0
    cw = cx1 - cx0
    ch = cy1 - cy0

    n_pts = len(counts)
    coords = []
    for i, val in enumerate(counts):
        px = cx0 + (i / max(n_pts - 1, 1)) * cw
        py = cy1 - (val / scale_max) * ch
        coords.append((px, py))

    polyline_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    area_pts = f"{cx0:.1f},{cy1:.1f} {polyline_pts} {cx1:.1f},{cy1:.1f}"
    avg_y = cy1 - (avg / scale_max) * ch
    last_x, last_y = coords[-1]
    start_lbl = week_buckets[0][0][:7]
    mid_lbl = week_buckets[len(week_buckets) // 2][0][:7]
    end_lbl = active_days[-1]["date"][:7]

    # Polyline length approximation for smooth draw-on animation
    path_len = 0.0
    for i in range(1, len(coords)):
        dx = coords[i][0] - coords[i - 1][0]
        dy = coords[i][1] - coords[i - 1][1]
        path_len += (dx * dx + dy * dy) ** 0.5
    path_len = max(int(path_len) + 40, 600)

    # Top language bars inside right bento panel (x=696..1152, y=276..496)
    bar_colors = ["#f96835", "#ff956f", "#9fbf7f", "#d9cfb4", "#b5b8aa"]
    max_lang_bytes = top_langs[0][1] or 1
    lang_rows = []
    for idx, (lang_name, b_count) in enumerate(top_langs):
        pct = (b_count / total_bytes) * 100.0
        rel_w = max(12.0, (b_count / max_lang_bytes) * 204.0)
        ly = 344 + idx * 30
        color = bar_colors[idx % len(bar_colors)]
        lang_rows.append(
            f'<text x="720" y="{ly}" class="sans" font-size="12.5" font-weight="600" fill="#f3f1e8">{escape(lang_name[:18])}</text>'
            f'<rect x="866" y="{ly - 9}" width="204" height="8" fill="#2a2f25"/>'
            f'<rect x="866" y="{ly - 9}" width="{rel_w:.1f}" height="8" fill="{color}"/>'
            f'<text x="1128" y="{ly}" class="mono" font-size="11.5" fill="#b5b8aa" text-anchor="end">{pct:.1f}%</text>'
        )

    synced_date = datetime.now(timezone.utc).strftime("%Y-%m-%d UTC")

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 520" width="1200" height="520" role="img" aria-label="Live GitHub Analytics for {escape(username)}">
<defs>
  <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0%" stop-color="#f96835" stop-opacity="0.28"/>
    <stop offset="100%" stop-color="#f96835" stop-opacity="0.02"/>
  </linearGradient>
  <clipPath id="langScanClip">
    <rect x="866" y="330" width="204" height="145"/>
  </clipPath>
</defs>
<style>
{FONTS_CSS}
.display {{ font-family: 'Barlow Condensed', 'Bahnschrift Condensed', 'Arial Narrow', Impact, sans-serif; font-weight: 800; text-transform: uppercase; }}
.sans {{ font-family: 'IBM Plex Sans', 'Segoe UI', Arial, sans-serif; }}
.mono {{ font-family: 'IBM Plex Mono', ui-monospace, Consolas, monospace; }}
.live-dot {{ animation: livePulse 2s ease-in-out infinite; }}
.tracer-line {{
  stroke-dasharray: 42 {path_len};
  animation: tracePulse 3.6s linear infinite;
}}
.lang-scan {{ animation: langScan 3.2s ease-in-out infinite; }}
@keyframes livePulse {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: 0.35; }} }}
@keyframes tracePulse {{
  from {{ stroke-dashoffset: {path_len + 42}; }}
  to {{ stroke-dashoffset: 0; }}
}}
@keyframes langScan {{
  0% {{ transform: translateX(-40px); opacity: 0; }}
  20% {{ opacity: 0.8; }}
  80% {{ opacity: 0.8; }}
  100% {{ transform: translateX(240px); opacity: 0; }}
}}
@media (prefers-reduced-motion: reduce) {{
  * {{ animation: none !important; }}
}}
</style>

<rect width="1200" height="520" fill="#181b17"/>

<!-- Section Header -->
<text x="48" y="42" class="mono" font-size="11" font-weight="500" fill="#f3f1e8" letter-spacing="1.4">02 · LIVE GITHUB TELEMETRY</text>
<rect class="live-dot" x="960" y="34" width="6" height="6" fill="#9fbf7f"/>
<text x="1152" y="42" class="mono" font-size="10.5" fill="#b5b8aa" text-anchor="end" letter-spacing="1">SYNCED · {escape(synced_date)}</text>

<text x="48" y="102" class="display" font-size="60" fill="#f3f1e8" letter-spacing="-1">LIVE METRICS.</text>
<text x="48" y="154" class="display" font-size="60" fill="#ff956f" letter-spacing="-1">REAL ACTIVITY.</text>

<!-- StatStrip (4-column hairline strip modeled on Index.tsx) -->
<line x1="48" y1="176" x2="1152" y2="176" stroke="#44483d" stroke-width="1"/>
<line x1="48" y1="256" x2="1152" y2="256" stroke="#44483d" stroke-width="1"/>
<line x1="324" y1="176" x2="324" y2="256" stroke="#44483d" stroke-width="1"/>
<line x1="600" y1="176" x2="600" y2="256" stroke="#44483d" stroke-width="1"/>
<line x1="876" y1="176" x2="876" y2="256" stroke="#44483d" stroke-width="1"/>

<!-- Stat 1 -->
<text x="64" y="229" class="display" font-size="48" fill="#f3f1e8">{total_contribs}</text>
<text x="172" y="213" class="mono" font-size="10.5" fill="#f3f1e8" letter-spacing="0.8">ALL-TIME</text>
<text x="172" y="229" class="mono" font-size="10.5" fill="#b5b8aa" letter-spacing="0.8">CONTRIBUTIONS</text>

<!-- Stat 2 -->
<text x="344" y="229" class="display" font-size="48" fill="#ff956f">{current_streak}D</text>
<text x="448" y="213" class="mono" font-size="10.5" fill="#f3f1e8" letter-spacing="0.8">ACTIVE STREAK</text>
<text x="448" y="229" class="mono" font-size="10.5" fill="#b5b8aa" letter-spacing="0.8">BEST: {longest_streak}D</text>

<!-- Stat 3 -->
<text x="620" y="229" class="display" font-size="48" fill="#f3f1e8">{commits_prs}</text>
<text x="744" y="213" class="mono" font-size="10.5" fill="#f3f1e8" letter-spacing="0.8">COMMITS + PRS</text>
<text x="744" y="229" class="mono" font-size="10.5" fill="#b5b8aa" letter-spacing="0.8">{commits}C · {prs}PR</text>

<!-- Stat 4 -->
<text x="896" y="229" class="display" font-size="48" fill="#f3f1e8">{repo_count}</text>
<text x="1004" y="213" class="mono" font-size="10.5" fill="#f3f1e8" letter-spacing="0.8">PUBLIC REPOS</text>
<text x="1004" y="229" class="mono" font-size="10.5" fill="#b5b8aa" letter-spacing="0.8">{stars} TOTAL STARS</text>

<!-- Left Bento Panel: All-Time Activity Curve (FireChart style) -->
<rect x="48" y="276" width="624" height="220" fill="#23271f" stroke="#44483d" stroke-width="1"/>
<line x1="48" y1="316" x2="672" y2="316" stroke="#44483d" stroke-width="1"/>
<text x="68" y="300" class="mono" font-size="11" font-weight="500" fill="#f3f1e8" letter-spacing="1.2">ALL-TIME CONTRIBUTION PULSE</text>
<text x="652" y="300" class="mono" font-size="11" fill="#ff956f" text-anchor="end" letter-spacing="0.8">AVG {avg:.1f}/WK · PEAK {peak}/WK</text>

<line x1="{cx0:.1f}" y1="{avg_y:.1f}" x2="{cx1:.1f}" y2="{avg_y:.1f}" stroke="#b5b8aa" stroke-opacity="0.55" stroke-width="1" stroke-dasharray="4 4"/>

<polygon points="{area_pts}" fill="url(#areaGrad)"/>
<polyline points="{polyline_pts}" fill="none" stroke="#f96835" stroke-width="2.2" stroke-linejoin="miter"/>
<polyline class="tracer-line" points="{polyline_pts}" fill="none" stroke="#f3f1e8" stroke-width="2.6" stroke-linejoin="miter"/>
<rect class="live-dot" x="{last_x - 4:.1f}" y="{last_y - 4:.1f}" width="8" height="8" fill="#f96835"/>

<line x1="{cx0:.1f}" y1="{cy1:.1f}" x2="{cx1:.1f}" y2="{cy1:.1f}" stroke="#44483d" stroke-width="1"/>
<text x="{cx0:.1f}" y="476" class="mono" font-size="10" fill="#b5b8aa">{escape(start_lbl)}</text>
<text x="{(cx0 + cx1)/2:.1f}" y="476" class="mono" font-size="10" fill="#b5b8aa" text-anchor="middle">{escape(mid_lbl)}</text>
<text x="{cx1:.1f}" y="476" class="mono" font-size="10" fill="#ff956f" text-anchor="end">{escape(end_lbl)} (NOW)</text>

<!-- Right Bento Panel: Language Telemetry (ScorePreview style) -->
<rect x="696" y="276" width="456" height="220" fill="#23271f" stroke="#44483d" stroke-width="1"/>
<line x1="696" y1="316" x2="1152" y2="316" stroke="#44483d" stroke-width="1"/>
<text x="718" y="300" class="mono" font-size="11" font-weight="500" fill="#f3f1e8" letter-spacing="1.2">LANGUAGE TELEMETRY</text>
<text x="1130" y="300" class="mono" font-size="10.5" fill="#b5b8aa" text-anchor="end" letter-spacing="1">BY REPO BYTES</text>

{"".join(lang_rows)}
<g clip-path="url(#langScanClip)">
  <rect class="lang-scan" x="866" y="330" width="32" height="145" fill="#f3f1e8" fill-opacity="0.18"/>
</g>

<rect x="0.5" y="0.5" width="1199" height="519" fill="none" stroke="#44483d" stroke-width="1"/>
</svg>'''


def sample_data() -> dict:
    from datetime import timedelta

    base = datetime(2026, 11, 5, tzinfo=timezone.utc)
    sample_counts = [2, 5, 1, 0, 4, 7, 3, 2, 6, 8, 4, 1, 0, 3, 5, 9, 4, 2, 6, 3, 1, 4, 7, 5, 2, 0, 3, 6, 8, 4]
    days = [
        {"date": (base + timedelta(days=i)).strftime("%Y-%m-%d"), "contributionCount": c}
        for i, c in enumerate(sample_counts)
    ]
    return {
        "createdAt": "2024-11-03T00:00:00Z",
        "totalContributions": 873,
        "totalCommits": 392,
        "totalPRs": 18,
        "days": days,
        "repositories": {
            "totalCount": 16,
            "nodes": [
                {
                    "name": "FINSHALA",
                    "stargazerCount": 5,
                    "languages": {
                        "edges": [
                            {"size": 142000, "node": {"name": "Python"}},
                            {"size": 98000, "node": {"name": "TypeScript"}},
                            {"size": 24000, "node": {"name": "CSS"}},
                            {"size": 18000, "node": {"name": "JavaScript"}},
                            {"size": 11000, "node": {"name": "HTML"}},
                        ]
                    },
                }
            ],
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", default=os.environ.get("GITHUB_USER", "2bhavyasodhi7"))
    parser.add_argument("--out", default="dist/analytics.svg")
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if args.mock:
        data = sample_data()
    else:
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            print("GITHUB_TOKEN is required when not using --mock", file=sys.stderr)
            return 1
        try:
            data = fetch_github_stats(args.user, token)
        except urllib.error.URLError as exc:
            print(f"Network/API error fetching GitHub metrics: {exc}", file=sys.stderr)
            return 1

    svg = render_analytics_svg(data, args.user)
    out_path.write_text(svg, encoding="utf-8")
    print(f"Wrote {out_path} ({len(svg)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

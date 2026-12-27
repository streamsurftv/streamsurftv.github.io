#!/usr/bin/env python3
"""Sync streamsurftv.github.io index.html and demo GIF from saikumargudelly/streamsurf_tv."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SOURCE_REPO = os.environ.get("SOURCE_REPO", "saikumargudelly/streamsurf_tv")
SOURCE_BRANCH = os.environ.get("SOURCE_BRANCH", "main")
MAX_RELEASES = int(os.environ.get("MAX_RELEASES", "6"))
API_BASE = "https://api.github.com"

ROOT = Path(__file__).resolve().parent.parent
INDEX_PATH = ROOT / "index.html"
ASSETS_DIR = ROOT / "assets"


def _headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {
        "Accept": accept,
        "User-Agent": "streamsurftv-site-sync/1.0",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_bytes(url: str, accept: str = "*/*") -> bytes:
    req = urllib.request.Request(url, headers=_headers(accept))
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def fetch_json(url: str):
    return json.loads(fetch_bytes(url, "application/vnd.github+json").decode("utf-8"))


def fmt_mib(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.2f} MiB"


def fmt_inline_md(text: str) -> str:
    """Convert minimal inline markdown (`code`, **bold**) safely to HTML."""
    parts = re.split(r"(`[^`]+`)", text)
    out: list[str] = []
    for part in parts:
        if len(part) >= 2 and part.startswith("`") and part.endswith("`"):
            out.append(f"<code>{html.escape(part[1:-1])}</code>")
        else:
            escaped = html.escape(part)
            escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
            out.append(escaped)
    return "".join(out)


def pick_apk_asset(release: dict) -> dict | None:
    assets = [a for a in release.get("assets", []) if a.get("name", "").endswith(".apk")]
    if not assets:
        return None
    tag = release.get("tag_name", "")
    preferred = [
        f"veyra-tv-{tag}-release.apk",
        f"StreamSurf-TV-{tag}.apk",
        "app-release.apk",
        "veyra-tv-latest.apk",
    ]
    for name in preferred:
        for asset in assets:
            if asset.get("name") == name:
                return asset
    return assets[0]


def clean_digest(asset: dict | None) -> str:
    if not asset:
        return ""
    digest = asset.get("digest") or ""
    if digest.startswith("sha256:"):
        return digest[len("sha256:") :]
    return digest


def short_sha(sha: str) -> str:
    if len(sha) <= 18:
        return sha
    return f"{sha[:8]}…{sha[-7:]}"


def extract_release_bullets(body: str, prev_tag: str | None, tag: str) -> list[str]:
    bullets: list[str] = []
    if body:
        skip_section = False
        for raw in body.splitlines():
            line = raw.strip()
            if not line:
                continue
            if line.startswith("#"):
                lower = line.lower()
                skip_section = any(
                    k in lower for k in ("download", "checksum", "benchmark", "full changelog")
                )
                continue
            if skip_section:
                continue
            if line.lower().startswith("**full changelog**") or line.startswith("---"):
                continue
            if re.match(r"^[-*•]\s+", line):
                item = re.sub(r"^[-*•]\s+", "", line)
                # Drop GitHub auto-generated "by @user in https://..." suffix for brevity.
                item = re.sub(r"\s+by\s+@\S+\s+in\s+https://\S+$", "", item)
                bullets.append(item.strip())
            elif len(bullets) < 2 and not line.startswith("|"):
                bullets.append(line)

    if not bullets and prev_tag:
        compare_url = (
            f"{API_BASE}/repos/{SOURCE_REPO}/compare/"
            f"{urllib.parse.quote(prev_tag)}...{urllib.parse.quote(tag)}"
        )
        try:
            cmp_data = fetch_json(compare_url)
            for c in reversed(cmp_data.get("commits", [])):
                msg = (c.get("commit", {}).get("message") or "").splitlines()[0].strip()
                if not msg or msg.startswith("Merge ") or msg.startswith("chore(release)"):
                    continue
                bullets.append(msg)
        except Exception:
            pass

    if not bullets:
        bullets.append(f"See full release notes for {tag} on GitHub.")

    return bullets[:4]


def render_changelog_html(releases: list[dict]) -> str:
    cards: list[str] = []
    for i, rel in enumerate(releases[:MAX_RELEASES]):
        tag = rel["tag_name"]
        raw_name = (rel.get("name") or tag).strip()
        title = raw_name if tag in raw_name else f"{tag} — {raw_name}"
        date = (rel.get("published_at") or "")[:10]
        asset = pick_apk_asset(rel)
        prev_tag = releases[i + 1]["tag_name"] if i + 1 < len(releases) else None
        bullets = extract_release_bullets(rel.get("body") or "", prev_tag, tag)

        meta_parts: list[str] = []
        if date:
            meta_parts.append(html.escape(date))
        if asset:
            size = int(asset.get("size", 0))
            meta_parts.append(
                f"<code>{html.escape(asset['name'])}</code> ({size:,} B / {fmt_mib(size)})"
            )
            sha = clean_digest(asset)
            if sha:
                meta_parts.append(f"SHA-256 <code>{html.escape(short_sha(sha))}</code>")

        meta_html = f'<p class="feat-meta">{" · ".join(meta_parts)}</p>' if meta_parts else ""
        items_html = "\n".join(f"              <li>{fmt_inline_md(b)}</li>" for b in bullets)
        rel_url = html.escape(rel.get("html_url") or f"https://github.com/{SOURCE_REPO}/releases/tag/{tag}")
        cards.append(
            "          <div class=\"feat-card\">\n"
            f"            <h3><a href=\"{rel_url}\">{html.escape(title)}</a></h3>\n"
            f"            {meta_html}\n"
            "            <ul>\n"
            f"{items_html}\n"
            "            </ul>\n"
            "          </div>"
        )
    return "\n".join(cards)


def parse_readme_features(readme: str) -> list[tuple[str, list[str]]]:
    match = re.search(r"(?ms)^##\s+What's Inside\s*$(.*?)^(?:##\s+|\Z)", readme)
    if not match:
        return []
    section = match.group(1)
    groups: list[tuple[str, list[str]]] = []
    cur_title: str | None = None
    cur_items: list[str] = []

    for raw in section.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("### "):
            if cur_title and cur_items:
                groups.append((cur_title, cur_items))
            cur_title = line[4:].strip()
            cur_items = []
        elif re.match(r"^[-*]\s+", line):
            item = re.sub(r"^[-*]\s+", "", line)
            cur_items.append(item)
    if cur_title and cur_items:
        groups.append((cur_title, cur_items))
    return groups


def render_features_html(groups: list[tuple[str, list[str]]]) -> str:
    cards: list[str] = []
    for title, items in groups:
        lis = "\n".join(f"              <li>{fmt_inline_md(item)}</li>" for item in items)
        cards.append(
            "          <div class=\"feat-card\">\n"
            f"            <h3>{html.escape(title)}</h3>\n"
            "            <ul>\n"
            f"{lis}\n"
            "            </ul>\n"
            "          </div>"
        )
    return "\n".join(cards)


def git_blob_sha1(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


def sync_demo_gif() -> tuple[str, str] | None:
    """Sync newest GIF from docs/assets in SOURCE_REPO. Returns (filename, version_label)."""
    contents_url = f"{API_BASE}/repos/{SOURCE_REPO}/contents/docs/assets?ref={SOURCE_BRANCH}"
    items = fetch_json(contents_url)
    gifs = [it for it in items if it.get("type") == "file" and it.get("name", "").lower().endswith(".gif")]
    if not gifs:
        return None

    best_item = None
    best_date = ""
    for g in gifs:
        path = f"docs/assets/{g['name']}"
        commits_url = (
            f"{API_BASE}/repos/{SOURCE_REPO}/commits?"
            f"path={urllib.parse.quote(path)}&sha={SOURCE_BRANCH}&per_page=1"
        )
        commits = fetch_json(commits_url)
        date = commits[0]["commit"]["committer"]["date"] if commits else ""
        if date > best_date or (date == best_date and g["size"] > (best_item or {}).get("size", 0)):
            best_date = date
            best_item = g

    if not best_item:
        return None

    name = best_item["name"]
    target = ASSETS_DIR / name
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    remote_git_sha = best_item.get("sha", "")
    local_git_sha = git_blob_sha1(target.read_bytes()) if target.exists() else ""

    if not remote_git_sha or remote_git_sha != local_git_sha:
        remote_bytes = fetch_bytes(best_item["download_url"])
        target.write_bytes(remote_bytes)

    # Remove older superseded GIFs in assets/ so the repo stays lean.
    for existing in ASSETS_DIR.glob("*.gif"):
        if existing.name != name:
            existing.unlink()

    ver_match = re.search(r"v(\d+(?:\.\d+)*)", name)
    ver_label = (f"v{ver_match.group(1)}.0" if "." not in ver_match.group(1) else f"v{ver_match.group(1)}") if ver_match else "Latest"
    return name, ver_label


def replace_block(content: str, name: str, inner_html: str) -> str:
    start_marker = f"<!-- AUTO:{name}:START -->"
    end_marker = f"<!-- AUTO:{name}:END -->"
    pattern = re.compile(
        re.escape(start_marker) + r".*?" + re.escape(end_marker),
        re.DOTALL,
    )
    if not pattern.search(content):
        raise ValueError(f"Missing marker pair {start_marker} .. {end_marker} in index.html")
    replacement = f"{start_marker}\n{inner_html}\n          {end_marker}"
    return pattern.sub(lambda _: replacement, content, count=1)


def main() -> int:
    html_text = INDEX_PATH.read_text(encoding="utf-8")

    # 1. Releases -> Latest version + Changelog section
    releases_raw = fetch_json(f"{API_BASE}/repos/{SOURCE_REPO}/releases?per_page=15")
    releases = [r for r in releases_raw if not r.get("draft") and not r.get("prerelease")]
    if not releases:
        raise RuntimeError("No published releases found.")

    latest = releases[0]
    tag = latest["tag_name"]
    asset = pick_apk_asset(latest)
    if not asset:
        raise RuntimeError(f"Latest release {tag} has no APK asset.")

    apk_name = asset["name"]
    apk_url = asset["browser_download_url"]
    apk_size = int(asset["size"])
    apk_mib = fmt_mib(apk_size)
    apk_sha = clean_digest(asset)
    apk_sha_short = short_sha(apk_sha) if apk_sha else ""
    rel_url = latest.get("html_url") or f"https://github.com/{SOURCE_REPO}/releases/tag/{tag}"

    # Update inline version & download links cleanly.
    html_text = re.sub(
        r'(<span class="brand-tag">)v[^<]+(</span>)',
        rf"\g<1>{tag}\g<2>",
        html_text,
    )
    html_text = re.sub(
        rf"https://github\.com/{re.escape(SOURCE_REPO)}/releases/download/[^/\"<\s]+/[^\"<\s]+\.apk",
        apk_url,
        html_text,
    )
    html_text = re.sub(
        rf"https://github\.com/{re.escape(SOURCE_REPO)}/releases/tag/v[^\"<\s]+",
        rel_url,
        html_text,
    )
    html_text = re.sub(r">Download v[\d.]+ APK<", f">Download {tag} APK<", html_text)
    html_text = re.sub(r">Download [^<]+\.apk<", f">Download {apk_name}<", html_text)
    html_text = re.sub(r">View v[\d.]+ Release Notes<", f">View {tag} Release Notes<", html_text)
    html_text = re.sub(r"Enter the v[\d.]+ release URL", f"Enter the {tag} release URL", html_text)
    html_text = re.sub(
        r"(adb install -r )[^\s<]+\.apk",
        rf"\g<1>{apk_name}",
        html_text,
    )
    if apk_sha:
        html_text = re.sub(
            r"(<div class=\"dl-sub\">Android 7\.1\+ \(API 25\+\) · )[^<]+(<code>)[^<]+(</code></div>)",
            rf"\g<1>{apk_mib} ({apk_size:,} B) · SHA-256: \g<2>{apk_sha_short}\g<3>",
            html_text,
        )
        html_text = re.sub(
            r"(<li>SHA-256: <code>)[0-9a-f]{32,64}(</code></li>)",
            rf"\g<1>{apk_sha}\g<2>",
            html_text,
        )
    html_text = re.sub(
        r"A [\d.]+ MiB native shell",
        f"A {apk_mib} native shell",
        html_text,
    )
    html_text = re.sub(
        r"([\d.]+ MiB R8 APK)",
        f"{apk_mib} R8 APK",
        html_text,
    )

    spec_apk_html = (
        f'            <div class="spec-val">{apk_mib} <span>R8 Full</span></div>\n'
        f'            <div class="spec-lbl">{apk_size:,} bytes · Media3 included</div>'
    )
    html_text = replace_block(html_text, "SPEC_APK", spec_apk_html)

    changelog_html = render_changelog_html(releases)
    html_text = replace_block(html_text, "CHANGELOG", changelog_html)

    # 2. README -> Features section
    readme_url = f"https://raw.githubusercontent.com/{SOURCE_REPO}/{SOURCE_BRANCH}/README.md"
    readme_text = fetch_bytes(readme_url, "text/plain").decode("utf-8")
    feature_groups = parse_readme_features(readme_text)
    if feature_groups:
        features_html = render_features_html(feature_groups)
        html_text = replace_block(html_text, "FEATURES", features_html)
    else:
        print("Warning: Could not parse '## What's Inside' from README.md; keeping existing features.", file=sys.stderr)

    # 3. Demo GIF
    gif_info = sync_demo_gif()
    if gif_info:
        gif_name, gif_ver = gif_info
        gif_html = (
            '          <div class="showcase-bar">\n'
            f'            <span>StreamSurf TV {html.escape(gif_ver)} — Real Android TV Capture</span>\n'
            "          </div>\n"
            '          <div class="tv-frame" style="padding: 0; overflow: hidden;">\n'
            f'            <img src="assets/{html.escape(gif_name)}" alt="StreamSurf TV {html.escape(gif_ver)} Demo" style="width: 100%; height: auto; display: block;" />\n'
            "          </div>"
        )
        html_text = replace_block(html_text, "DEMO_GIF", gif_html)

    if html_text != INDEX_PATH.read_text(encoding="utf-8"):
        INDEX_PATH.write_text(html_text, encoding="utf-8")
        print(f"Updated index.html for {tag} ({apk_name}, {apk_mib})")
    else:
        print(f"index.html already up to date for {tag}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except urllib.error.HTTPError as exc:
        print(f"HTTP error: {exc.code} {exc.reason} ({exc.url})", file=sys.stderr)
        raise SystemExit(1)

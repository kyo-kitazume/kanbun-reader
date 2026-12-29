#!/usr/bin/env python3
"""
変更を同期し、APIキー混入チェックを行ったうえで GitHub Pages へ公開するスクリプト。

2つの公開モードに自動対応:
  1) GitHub API 直接公開（Macに git が無くても動作・おすすめ）
     .env に以下を追記して `python3 scripts/publish.py` を実行:
       GITHUB_REPO="あなたのGitHubID/kanbun-podcast-reader"
       GITHUB_TOKEN="github_pat_..."
     ※初回は GitHub Pages (main / root) の自動有効化まで行います。

  2) 通常の git push 公開（.git が初期化済み＆git導入済みの場合）
     `python3 scripts/publish.py`

使い方:
  python3 scripts/publish.py
  python3 scripts/publish.py -m "鬼谷子 第十篇・前編を追加"
"""

import argparse
import base64
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_audio  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parent.parent

SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z\-_]{30,}"),
    re.compile(r"AQ\.[0-9A-Za-z\-_]{30,}"),
    re.compile(r"ghp_[0-9A-Za-z]{30,}"),
    re.compile(r"github_pat_[0-9A-Za-z_]{30,}"),
]

EXCLUDED_DIRS = {".git", "__pycache__", "docs"}
EXCLUDED_PATTERNS = [
    ".env",
    ".env.*",
    "gemini_api.txt",
    "*api*.txt",
    "*secret*",
    "*token*",
    "*.key",
    ".DS_Store",
    "*.pyc",
    "*.wav",
]

TEXT_EXTS_FOR_SCAN = {".html", ".js", ".css", ".json", ".py", ".md", ".txt", ".webmanifest", ".svg"}


def is_excluded(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in EXCLUDED_DIRS:
            return True
    name = rel_path.name
    for pat in EXCLUDED_PATTERNS:
        if fnmatch.fnmatch(name.lower(), pat.lower()):
            return True
    return False


def collect_publishable_files() -> list[tuple[str, Path]]:
    """公開対象ファイル一覧 (posix相対パス, Path) を返す。機密・一時ファイルは完全除外。"""
    files: list[tuple[str, Path]] = []
    for path in sorted(ROOT_DIR.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT_DIR)
        if is_excluded(rel):
            continue
        files.append((rel.as_posix(), path))
    return files


def check_no_api_key_leaks(files: list[tuple[str, Path]] | None = None) -> None:
    """公開対象ファイルに APIキー / GitHubトークン が混入していないか安全チェックする。"""
    targets = files if files is not None else collect_publishable_files()
    for rel_str, path in targets:
        if path.suffix.lower() not in TEXT_EXTS_FOR_SCAN:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        for pat in SECRET_PATTERNS:
            if pat.search(content):
                print(f"🚨 危険: {rel_str} に APIキーまたはトークンらしき文字列が見つかりました！", file=sys.stderr)
                print("   公開を中止しました。キーを削除してから再実行してください。", file=sys.stderr)
                sys.exit(1)


def git_blob_sha1(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("utf-8")
    return hashlib.sha1(header + data).hexdigest()


def gh_api(
    token: str,
    method: str,
    endpoint: str,
    payload: dict | None = None,
    allow_404: bool = False,
) -> dict | None:
    url = f"https://api.github.com{endpoint}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "KanbunPodcastReader/1.0",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120, context=generate_audio.get_ssl_context()) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        if allow_404 and e.code in (404, 409):
            return None
        raise RuntimeError(f"GitHub API {method} {endpoint} -> HTTP {e.code}: {err_body[:400]}") from e


def publish_via_github_api(repo_slug: str, token: str, message: str) -> None:
    """git コマンド不要で GitHub Git Data API 経由で変更ファイルのみを差分プッシュする。"""
    if "/" not in repo_slug:
        print(f"❌ GITHUB_REPO は 'ユーザー名/リポジトリ名' の形式で指定してください: {repo_slug}", file=sys.stderr)
        sys.exit(1)

    owner, repo = repo_slug.split("/", 1)
    files = collect_publishable_files()
    check_no_api_key_leaks(files)

    print(f"🚀 GitHub API 経由で公開します: {owner}/{repo}（対象 {len(files)} ファイル）")

    # 1. リポジトリ情報とデフォルトブランチ確認
    repo_info = gh_api(token, "GET", f"/repos/{owner}/{repo}")
    branch = (repo_info or {}).get("default_branch") or "main"

    # 2. ブランチ HEAD 取得（空リポジトリなら初回ファイルを作成して初期化）
    ref = gh_api(token, "GET", f"/repos/{owner}/{repo}/git/ref/heads/{branch}", allow_404=True)
    if ref is None:
        print("  🌱 空のリポジトリを検出したため、main ブランチを初期化しています...")
        gh_api(
            token,
            "PUT",
            f"/repos/{owner}/{repo}/contents/.nojekyll",
            {
                "message": "Initialize GitHub Pages repository",
                "content": "",
                "branch": "main",
            },
        )
        branch = "main"
        ref = gh_api(token, "GET", f"/repos/{owner}/{repo}/git/ref/heads/{branch}")

    head_sha = ref["object"]["sha"]
    head_commit = gh_api(token, "GET", f"/repos/{owner}/{repo}/git/commits/{head_sha}")
    base_tree_sha = head_commit["tree"]["sha"]

    # 3. 既存ツリーと SHA-1 を比較し、変更・新規ファイルのみ Blob 作成
    existing_tree = gh_api(token, "GET", f"/repos/{owner}/{repo}/git/trees/{base_tree_sha}?recursive=1")
    remote_shas: dict[str, str] = {
        item["path"]: item["sha"]
        for item in (existing_tree or {}).get("tree", [])
        if item.get("type") == "blob"
    }

    local_map: dict[str, bytes] = {}
    to_upload: list[tuple[str, bytes]] = []
    for rel_str, path in files:
        raw = path.read_bytes()
        local_map[rel_str] = raw
        if remote_shas.get(rel_str) != git_blob_sha1(raw):
            to_upload.append((rel_str, raw))

    deleted_paths = [p for p in remote_shas if p not in local_map]

    if not to_upload and not deleted_paths:
        print("✅ すべてのファイルがすでに最新です（アップロード不要）。")
    else:
        print(f"  📦 アップロード対象: {len(to_upload)}件 / 削除: {len(deleted_paths)}件")
        tree_entries = []

        # 既存のまま維持するファイル
        for rel_str in local_map:
            if rel_str in remote_shas and remote_shas[rel_str] == git_blob_sha1(local_map[rel_str]):
                tree_entries.append({
                    "path": rel_str,
                    "mode": "100644",
                    "type": "blob",
                    "sha": remote_shas[rel_str],
                })

        # 新規・更新ファイルをアップロード
        for idx, (rel_str, raw) in enumerate(to_upload, 1):
            size_kb = len(raw) / 1024
            print(f"  ⬆️  [{idx}/{len(to_upload)}] {rel_str} ({size_kb:.0f} KB)")
            blob = gh_api(
                token,
                "POST",
                f"/repos/{owner}/{repo}/git/blobs",
                {
                    "content": base64.b64encode(raw).decode("ascii"),
                    "encoding": "base64",
                },
            )
            tree_entries.append({
                "path": rel_str,
                "mode": "100644",
                "type": "blob",
                "sha": blob["sha"],
            })

        # 完全置換ツリー（base_tree なし）を作成することで不要ファイルも整理される
        new_tree = gh_api(token, "POST", f"/repos/{owner}/{repo}/git/trees", {"tree": tree_entries})
        new_commit = gh_api(
            token,
            "POST",
            f"/repos/{owner}/{repo}/git/commits",
            {
                "message": message or "Update kanbun episodes",
                "tree": new_tree["sha"],
                "parents": [head_sha],
            },
        )
        gh_api(
            token,
            "PATCH",
            f"/repos/{owner}/{repo}/git/refs/heads/{branch}",
            {"sha": new_commit["sha"], "force": False},
        )
        print(f"  ✅ コミット反映完了: {new_commit['sha'][:7]}")

    # 4. GitHub Pages の状態確認＆未有効化なら自動有効化
    pages = gh_api(token, "GET", f"/repos/{owner}/{repo}/pages", allow_404=True)
    if pages is None:
        print("  🌐 GitHub Pages を自動有効化しています...")
        try:
            pages = gh_api(
                token,
                "POST",
                f"/repos/{owner}/{repo}/pages",
                {"source": {"branch": branch, "path": "/"}},
            )
        except Exception as exc:
            print(f"  ℹ️  GitHub Pages の自動有効化をスキップしました（Settings → Pages から手動有効化できます）: {exc}")

    pages_url = (pages or {}).get("html_url") or f"https://{owner}.github.io/{repo}/"
    if not pages_url.endswith("/"):
        pages_url += "/"
    print(f"\n✨ 公開完了！1〜2分後にスマホから以下を開けます:")
    print(f"   💼 ビジネス古典用 : {pages_url}")
    print(f"   🎓 漢文スタート用 : {pages_url}student.html")
    print("   （それぞれ「ホーム画面に追加」で別々のアプリとして起動できます）")


def run_git(args: list[str], capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(ROOT_DIR),
        text=True,
        capture_output=capture,
    )


def publish(message: str = "") -> None:
    generate_audio.sync_data_js()
    files = collect_publishable_files()
    check_no_api_key_leaks(files)

    env_vals = generate_audio.load_env_vars()
    gh_token = os.environ.get("GITHUB_TOKEN") or env_vals.get("GITHUB_TOKEN", "")
    gh_repo = os.environ.get("GITHUB_REPO") or env_vals.get("GITHUB_REPO", "")

    # 1) .env に GITHUB_TOKEN + GITHUB_REPO があれば git 不要の API 公開を優先
    if gh_token and gh_repo:
        publish_via_github_api(gh_repo.strip(), gh_token.strip(), message)
        return

    # 2) ローカル git が使える場合は従来の git push 公開
    git_ok = False
    if shutil.which("git"):
        probe = subprocess.run(["git", "--version"], capture_output=True, text=True)
        git_ok = probe.returncode == 0

    if git_ok and (ROOT_DIR / ".git").exists():
        remote_check = run_git(["remote", "get-url", "origin"], capture=True)
        if remote_check.returncode == 0:
            run_git(["add", "-A"])
            status = run_git(["status", "--porcelain"], capture=True)
            if not status.stdout.strip():
                print("✅ 新しい変更はありません（すでに最新状態です）。")
                return
            commit_msg = message or "Update kanbun episodes"
            res_commit = run_git(["commit", "-m", commit_msg])
            if res_commit.returncode != 0:
                sys.exit(res_commit.returncode)
            print("🚀 GitHub へプッシュしています...")
            res_push = run_git(["push", "-u", "origin", "HEAD"])
            if res_push.returncode != 0:
                sys.exit(res_push.returncode)
            origin_url = remote_check.stdout.strip()
            m = re.search(r"github\.com[:/]([^/]+)/([^/.]+)", origin_url)
            if m:
                print(f"\n✨ 公開完了！1〜2分後に iPhone から開けます:\n   https://{m.group(1)}.github.io/{m.group(2)}/")
            else:
                print("\n✨ GitHub へのプッシュが完了しました！")
            return

    # 3) 未設定時のガイド
    print("ℹ️  GitHub Pages への初回連携設定がまだ完了していません。")
    print("")
    print("【一番カンタンな方法（Mac に git を入れずに公開）】")
    print("  1. GitHub で新しい Public リポジトリを作成（例: kanbun-podcast-reader）")
    print("  2. GitHub でトークンを作成: https://github.com/settings/personal-access-tokens/new")
    print("     - Repository access: Only select repositories → 作成したリポジトリ")
    print("     - Permissions: Contents (Read and write) / Pages (Read and write)")
    print("  3. .env に以下の2行を追記（.env は絶対に公開されません）:")
    print('     GITHUB_REPO="あなたのGitHubID/kanbun-podcast-reader"')
    print('     GITHUB_TOKEN="github_pat_あなたのトークン"')
    print("  4. 実行:")
    print("     python3 scripts/publish.py")
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="GitHub Pages へ安全に公開する（git不要のAPI公開対応）")
    parser.add_argument("-m", "--message", default="", help="コミットメッセージ")
    args = parser.parse_args()
    publish(message=args.message)


if __name__ == "__main__":
    main()

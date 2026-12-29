#!/usr/bin/env python3
"""
docs/student_queue_30.json の残りキューから1日あたり指定本数（既定3本）を自動生成し、
GitHub Pages へ自動公開するバッチランナー。

特徴:
  - すでに音声まで完了しているエピソードは自動スキップ
  - 途中でAPI上限(429)に達しても、完了分までは安全に保存＆公開し、次回未完了分から自動再開
  - 全28本が完了すると何もしないで正常終了（冪等）

使い方:
  python3 scripts/batch_student_queue.py --count 3 --publish
  python3 scripts/batch_student_queue.py --status
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import create_episode  # noqa: E402
import generate_audio  # noqa: E402
import publish  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parent.parent
QUEUE_PATH = ROOT_DIR / "docs" / "student_queue_30.json"
EPISODES_DIR = ROOT_DIR / "episodes"


def is_episode_audio_complete(ep_id: str) -> bool:
    ep_path = EPISODES_DIR / ep_id / "episode.json"
    if not ep_path.exists():
        return False
    try:
        ep = json.loads(ep_path.read_text(encoding="utf-8"))
        chapters = ep.get("chapters", [])
        if not chapters:
            return False
        return all((ROOT_DIR / ch["audioFile"]).exists() for ch in chapters if ch.get("audioFile"))
    except Exception:
        return False


def save_queue(queue: dict) -> None:
    QUEUE_PATH.write_text(json.dumps(queue, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="中1漢文30本キューから1日N本ずつ自動生成＆公開")
    parser.add_argument("--count", type=int, default=3, help="1回の実行で作成する本数（既定: 3）")
    parser.add_argument("--workers", type=int, default=2, help="TTS並列数（無料枠安定のため既定: 2）")
    parser.add_argument("--publish", action="store_true", help="生成後に自動で GitHub Pages へ公開")
    parser.add_argument("--status", action="store_true", help="進捗状況だけ表示して終了")
    args = parser.parse_args()

    if not QUEUE_PATH.exists():
        print(f"❌ キューファイルが見つかりません: {QUEUE_PATH}", file=sys.stderr)
        sys.exit(1)

    queue = json.loads(QUEUE_PATH.read_text(encoding="utf-8"))
    items = queue.get("items", [])

    # すでに実ファイルが揃っていれば status を done に同期
    changed_status = False
    for item in items:
        if item.get("status") != "done" and is_episode_audio_complete(item["id"]):
            item["status"] = "done"
            changed_status = True
    if changed_status:
        save_queue(queue)

    done_items = [i for i in items if i.get("status") == "done"]
    pending_items = [i for i in items if i.get("status") != "done"]

    print(f"📚 漢文スタート自動キュー進捗: 完了 {len(done_items)} / 全 {len(items)} 本（残り {len(pending_items)} 本）")
    if args.status:
        for p in pending_items[:10]:
            print(f"  [ ] {p['vol']} {p['topic']} ({p['id']})")
        if len(pending_items) > 10:
            print(f"  ... 他 {len(pending_items) - 10} 本")
        return

    if not pending_items:
        print("🎉 全28本の自動追加はすべて完了しています！")
        return

    api_key = generate_audio.load_api_key()
    if not api_key:
        print("❌ GEMINI_API_KEY が .env に見つかりません。", file=sys.stderr)
        sys.exit(1)

    voice = queue.get("voice", "Aoede")
    max_minutes = int(queue.get("maxMinutes", 8))
    targets = pending_items[: max(1, args.count)]
    succeeded: list[dict] = []

    for idx, item in enumerate(targets, 1):
        ep_id = item["id"]
        print(f"\n==========================================")
        print(f"🚀 [{idx}/{len(targets)}] {item['vol']} {item['topic']} を生成します")
        print(f"==========================================")
        try:
            ep_path = EPISODES_DIR / ep_id / "episode.json"
            if ep_path.exists():
                print(f"  ℹ️  テキスト({ep_id})は生成済みのため音声生成から再開します。")
            else:
                source_material, sources = create_episode.step1_search_source(api_key, item["topic"])
                episode = create_episode.build_student_episode(
                    api_key=api_key,
                    topic=item["topic"],
                    source_material=source_material,
                    sources=sources,
                    max_minutes=max_minutes,
                    chars_per_minute=300,
                    voice=voice,
                    fixed_id=ep_id,
                    fixed_vol=item["vol"],
                    fixed_series=item["series"],
                    aruaru_hint=item.get("aruaruHint", ""),
                )
                episode = create_episode.step2_5_build_speech_script(
                    api_key=api_key,
                    episode=episode,
                    max_minutes=max_minutes,
                    chars_per_minute=300,
                )
                create_episode.save_and_register_episode(episode)

            generate_audio.generate_for_episode(
                episode_id=ep_id,
                api_key=api_key,
                voice=voice,
                workers=args.workers,
            )

            if is_episode_audio_complete(ep_id):
                item["status"] = "done"
                item["completedAt"] = time.strftime("%Y-%m-%d %H:%M")
                save_queue(queue)
                succeeded.append(item)
                print(f"  ✅ {item['vol']} ({ep_id}) 完了！")

        except Exception as exc:
            err_msg = str(exc)
            print(f"  ⚠️  {item['vol']} ({ep_id}) で一時停止: {err_msg}", file=sys.stderr)
            if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                print("  ⏳ 本日のAPI上限に達したため、ここで安全に終了し次回残りから再開します。")
                break

        # 次のエピソード前にレート制限回避のため少し休む
        if idx < len(targets):
            time.sleep(6)

    done_now = sum(1 for i in items if i.get("status") == "done")
    remain_now = len(items) - done_now

    if succeeded and args.publish:
        titles = ", ".join(f"{x['vol']} {x['topic'].split('（')[0]}" for x in succeeded)
        print(f"\n🌐 GitHub Pages へ公開します（今回追加: {titles}）...")
        publish.publish(message=f"Auto-add student episodes: {titles}")

    print(f"\n📊 本日のバッチ完了: 今回 {len(succeeded)} 本追加 / 累計 {done_now}/{len(items)} 本（残り {remain_now} 本）")
    if remain_now == 0:
        print("🎊 全28本の自動追加が完了しました！定期実行をオフにして大丈夫です。")


if __name__ == "__main__":
    main()

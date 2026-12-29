#!/usr/bin/env python3
"""
Gemini TTS を使って episodes/<id>/episode.json の各章の音声を【並列高速生成】するスクリプト。
外部パッケージ不要（Python標準ライブラリ + macOS標準の afconvert のみ）。

特徴:
  - ThreadPoolExecutor による並列生成（既定 3並列で音質そのまま約2.5〜3倍速）
  - 429 / 503 時の自動リトライ＆無料枠の別TTSモデルへの自動フォールバック
  - 編集済みの speech_script.txt を反映して特定章だけ再生成する --from-script 対応

使い方:
  python3 scripts/generate_audio.py --episode kikokushi_09_ken --voice Charon
  python3 scripts/generate_audio.py --episode kikokushi_09_ken --workers 3 --voice Charon
  python3 scripts/generate_audio.py --episode kikokushi_09_ken --from-script --chapter 02_ch2 --force
"""

import argparse
import base64
import concurrent.futures
import json
import math
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
EPISODES_DIR = ROOT_DIR / "episodes"

DEFAULT_CHARS_PER_MINUTE = 300

# 品質優先順。1日上限(429)や一時混雑(503)が出た場合、次の無料枠モデルへ自動フォールバック
DEFAULT_MODELS = [
    "gemini-3.8-flash-tts",
    "gemini-3.8-flash-lite-tts",
    "gemini-3.1-flash-tts-preview",
    "gemini-2.5-flash-preview-tts",
]

ALL_VOICES = [
    "Charon", "Orus", "Algenib", "Rasalgethi", "Sadaltager", "Alnilam",
    "Kore", "Iapetus", "Erinome", "Schedar", "Achernar", "Gacrux",
    "Aoede", "Algieba", "Despina", "Vindemiatrix", "Sulafat", "Leda",
    "Callirrhoe", "Umbriel", "Enceladus", "Achird", "Zubenelgenubi",
    "Zephyr", "Autonoe", "Puck", "Laomedeia", "Fenrir", "Pulcherrima", "Sadachbia",
]

_print_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg, flush=True)


def get_ssl_context() -> ssl.SSLContext:
    """macOS の Python.org 版でも正しく TLS 検証できるよう CA バンドルを解決する。"""
    for ca_path in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
        if os.path.exists(ca_path):
            return ssl.create_default_context(cafile=ca_path)
    return ssl.create_default_context()


def load_env_vars() -> dict[str, str]:
    """プロジェクト直下の .env ファイルから KEY=VALUE を読み込む。"""
    values: dict[str, str] = {}
    env_file = ROOT_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def load_api_key() -> str:
    """環境変数、.env、または gemini_api.txt（いずれもGit管理外）から GEMINI_API_KEY を読み込む。"""
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if key:
        return key.strip()
    env_vals = load_env_vars()
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if env_vals.get(name):
            return env_vals[name]
    api_txt = ROOT_DIR / "gemini_api.txt"
    if api_txt.exists():
        m = re.search(
            r"(?:AIza[0-9A-Za-z\-_]{30,}|AQ\.[0-9A-Za-z\-_]{30,})",
            api_txt.read_text(encoding="utf-8", errors="ignore"),
        )
        if m:
            return m.group(0)
    return ""


def count_speech_chars(text: str) -> int:
    """改行や空白を除いた発話文字数を返す。"""
    return len(re.sub(r"\s+", "", text or ""))


def recalculate_durations(episode: dict, chars_per_minute: int = DEFAULT_CHARS_PER_MINUTE) -> tuple[int, int]:
    """各章とエピソード全体の推定再生時間（秒・分）を speechText から算出して更新する。"""
    total_chars = 0
    total_seconds = 0
    for ch in episode.get("chapters", []):
        chars = count_speech_chars(ch.get("speechText", ""))
        sec = max(5, round(chars / (chars_per_minute / 60.0)))
        ch["estimatedSeconds"] = sec
        total_chars += chars
        total_seconds += sec

    est_minutes = max(1, math.ceil(total_seconds / 60.0))
    episode["estimatedChars"] = total_chars
    episode["estimatedMinutes"] = est_minutes
    return total_chars, est_minutes


def export_speech_script(episode: dict, ep_dir: Path) -> Path:
    """人間が読みを確認・手直ししやすい音声専用台本 (speech_script.txt) を書き出す。"""
    ep_id = episode["id"]
    lines = [
        "# 音声読み上げ専用台本（TTS誤読防止用）",
        "# ここは「音声の読み」だけを制御します（画面表示の原文・読み下し文には影響しません）。",
        "# 気になる読み方を見つけたら、このファイルを直接編集して以下を実行してください:",
        f"#   python3 scripts/generate_audio.py --episode {ep_id} --from-script --chapter 01_ch1 --force",
        "",
    ]
    for ch in episode.get("chapters", []):
        lines.append(f"=== [{ch['id']}] {ch.get('numberLabel', '')}：{ch.get('title', '')} ===")
        lines.append((ch.get("speechText") or "").strip())
        lines.append("")

    script_path = ep_dir / "speech_script.txt"
    script_path.write_text("\n".join(lines), encoding="utf-8")
    return script_path


def import_speech_script(episode: dict, ep_dir: Path) -> int:
    """編集済みの speech_script.txt から各章の speechText を episode.json へ取り込む。"""
    script_path = ep_dir / "speech_script.txt"
    if not script_path.exists():
        raise FileNotFoundError(f"音声台本ファイルが見つかりません: {script_path}")

    raw = script_path.read_text(encoding="utf-8")
    blocks: dict[str, list[str]] = {}
    current_id = None

    for line in raw.splitlines():
        if line.startswith("#") and current_id is None:
            continue
        m = re.match(r"^===\s*\[([^\]]+)\].*===\s*$", line.strip())
        if m:
            current_id = m.group(1).strip()
            blocks[current_id] = []
            continue
        if current_id is not None:
            blocks[current_id].append(line)

    updated_count = 0
    for ch in episode.get("chapters", []):
        cid = ch["id"]
        if cid in blocks:
            new_text = "\n".join(blocks[cid]).strip()
            if new_text and new_text != (ch.get("speechText") or "").strip():
                ch["speechText"] = new_text
                updated_count += 1

    recalculate_durations(episode)
    return updated_count


def call_gemini_tts(
    api_key: str,
    model: str,
    voice: str,
    style_prompt: str,
    speech_text: str,
    max_retries: int = 2,
    chapter_label: str = "",
) -> tuple[bytes, str]:
    """Gemini TTS REST APIを呼び出し、(audio_bytes, mime_type) を返す。
    重要: Gemini 3.8 TTS では text フィールドは厳密にそのまま朗読されるため、
    指示文は絶対に text に混ぜず、3.8系では speechMetadata.style のみで渡す。
    """
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )

    def build_payload(use_metadata: bool) -> bytes:
        part: dict = {"text": speech_text}
        if use_metadata and style_prompt and "3.8" in model:
            part["speechMetadata"] = {"style": style_prompt}
        payload = {
            "contents": [{"role": "user", "parts": [part]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": voice,
                        }
                    }
                },
            },
        }
        return json.dumps(payload).encode("utf-8")

    use_meta = bool(style_prompt and "3.8" in model)
    prefix = f"[{chapter_label}] " if chapter_label else ""

    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(
            url,
            data=build_payload(use_meta),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=180, context=get_ssl_context()) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                candidates = body.get("candidates", [])
                if not candidates:
                    raise RuntimeError(f"候補が返りませんでした: {body}")
                parts = candidates[0].get("content", {}).get("parts", [])
                for part in parts:
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        mime = inline.get("mimeType") or inline.get("mime_type") or "audio/L16;rate=24000"
                        return base64.b64decode(inline["data"]), mime
                raise RuntimeError(f"音声データが見つかりませんでした: {body}")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            if e.code == 400 and use_meta and "speechMetadata" in err_body:
                use_meta = False
                continue
            is_daily_cap = "per_day" in err_body.lower() or "per day" in err_body.lower()
            if e.code in (429, 503) and not is_daily_cap and attempt < max_retries:
                wait_sec = 12 * attempt
                log(f"  ⏳ {prefix}一時混雑/RPM制限 ({e.code}, {model})。{wait_sec}秒待って再試行...")
                time.sleep(wait_sec)
                continue
            raise RuntimeError(f"HTTP {e.code} ({model}): {err_body[:300]}") from e


def save_audio(raw_bytes: bytes, mime_type: str, out_path: Path, bitrate: int = 48000) -> Path:
    """PCM/WAVデータを保存し、macOSならafconvertで省パケット＆高音質なM4A(AAC)に変換する。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = out_path.with_suffix(".wav")

    mime_lower = mime_type.lower()
    if "wav" in mime_lower and raw_bytes[:4] == b"RIFF":
        tmp_wav.write_bytes(raw_bytes)
    else:
        rate_match = re.search(r"rate=(\d+)", mime_lower)
        sample_rate = int(rate_match.group(1)) if rate_match else 24000
        with wave.open(str(tmp_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(raw_bytes)

    afconvert = shutil.which("afconvert")
    if afconvert and out_path.suffix.lower() == ".m4a":
        # 24kHz mono音声は 48kbps AAC で明瞭かつ省パケット（10分で約3.6MB）
        res = subprocess.run(
            [afconvert, "-f", "m4af", "-d", "aac", "-b", str(bitrate), str(tmp_wav), str(out_path)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            subprocess.run(
                [afconvert, "-f", "m4af", "-d", "aac", str(tmp_wav), str(out_path)],
                check=True,
            )
        tmp_wav.unlink(missing_ok=True)
        return out_path

    return tmp_wav


def sync_data_js() -> None:
    """episodes/index.json と各 episode.json を episodes/data.js にまとめる。"""
    index_path = EPISODES_DIR / "index.json"
    if not index_path.exists():
        return
    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    episodes_map = {}
    for item in index_data.get("episodes", []):
        ep_path = ROOT_DIR / item["path"]
        if ep_path.exists():
            ep_obj = json.loads(ep_path.read_text(encoding="utf-8"))
            episodes_map[item["id"]] = ep_obj
            if "estimatedMinutes" in ep_obj:
                item["estimatedMinutes"] = ep_obj["estimatedMinutes"]
            if "partIndex" in ep_obj:
                item["partIndex"] = ep_obj["partIndex"]
            if "partTotal" in ep_obj:
                item["partTotal"] = ep_obj["partTotal"]
            if "audience" in ep_obj:
                item["audience"] = ep_obj["audience"]

    index_path.write_text(json.dumps(index_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    js_content = (
        "// Auto-generated from episodes/*.json for zero-server fallback\n"
        f"window.__KANBUN_INDEX__ = {json.dumps(index_data, ensure_ascii=False, indent=2)};\n"
        f"window.__KANBUN_EPISODES__ = {json.dumps(episodes_map, ensure_ascii=False, indent=2)};\n"
    )
    (EPISODES_DIR / "data.js").write_text(js_content, encoding="utf-8")


def generate_for_episode(
    episode_id: str,
    api_key: str,
    voice: str = "",
    model: str = "",
    chapter_id: str = "",
    delay: float = 0.0,
    force: bool = False,
    from_script: bool = False,
    workers: int = 3,
) -> None:
    """指定エピソードの全章（または指定章）の音声を並列生成し、M4A保存する。"""
    ep_dir = EPISODES_DIR / episode_id
    ep_path = ep_dir / "episode.json"
    if not ep_path.exists():
        raise FileNotFoundError(f"エピソードが見つかりません: {ep_path}")

    episode = json.loads(ep_path.read_text(encoding="utf-8"))
    updated = False

    if from_script:
        changed = import_speech_script(episode, ep_dir)
        log(f"📝 speech_script.txt を読み込みました（更新章数: {changed}）")
        updated = True

    chosen_voice = voice or episode.get("defaultVoice", "Charon")
    style_prompt = episode.get("ttsStylePrompt", "")
    models_to_try = [model] if model else list(DEFAULT_MODELS)

    chapters = episode.get("chapters", [])
    if chapter_id:
        chapters = [c for c in chapters if c["id"] == chapter_id]
        if not chapters:
            raise ValueError(f"章ID '{chapter_id}' が見つかりません。")

    todo: list[tuple[int, dict, Path]] = []
    for idx, ch in enumerate(chapters):
        rel_audio = ch.get("audioFile") or f"episodes/{episode_id}/audio/{ch['id']}.m4a"
        out_path = ROOT_DIR / rel_audio
        if out_path.exists() and not force:
            log(f"⏭️  スキップ（生成済み）: {ch['id']} ({ch['title']})")
            continue
        todo.append((idx, ch, out_path))

    if not todo:
        log("✅ 対象章はすべて生成済みです。")
        if updated:
            recalculate_durations(episode)
            ep_path.write_text(json.dumps(episode, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        sync_data_js()
        return

    max_workers = max(1, min(workers, len(todo)))
    t_start = time.time()
    log(
        f"\n🎙️  音声並列生成: {episode['series']} {episode['episodeNumber']}「{episode['title']}」"
        f"（推定 約{episode.get('estimatedMinutes', '?')}分）"
    )
    log(f"🗣️  声: {chosen_voice} / 対象: {len(todo)}章 / 並列数: {max_workers}")

    # モデルごとの利用不可フラグ（404や1日上限到達時に他スレッドも即スキップする）
    exhausted_models: set[str] = set()
    exhausted_lock = threading.Lock()

    def process_one(task_order: int, ch: dict, out_path: Path) -> tuple[str, str]:
        # バースト緩和のため初期投入を少しだけずらす
        if max_workers > 1 and task_order < max_workers:
            time.sleep(0.8 * task_order)

        t0 = time.time()
        log(f"🔊 生成開始: {ch['id']} {ch['title']} ...")
        last_err = None

        for m in models_to_try:
            with exhausted_lock:
                if m in exhausted_models:
                    continue
            try:
                raw_audio, mime = call_gemini_tts(
                    api_key=api_key,
                    model=m,
                    voice=chosen_voice,
                    style_prompt=style_prompt,
                    speech_text=ch["speechText"],
                    chapter_label=ch["id"],
                )
                saved_path = save_audio(raw_audio, mime, out_path)
                rel_saved = str(saved_path.relative_to(ROOT_DIR))
                size_kb = saved_path.stat().st_size / 1024
                log(f"  ✅ 完了: {ch['id']} ({size_kb:.0f} KB / {time.time() - t0:.1f}s / {m})")
                return ch["id"], rel_saved
            except Exception as exc:
                last_err = exc
                err_str = str(exc)
                if "404" in err_str or "NOT_FOUND" in err_str or "per_day" in err_str.lower() or "per day" in err_str.lower():
                    with exhausted_lock:
                        exhausted_models.add(m)
                    log(f"  ℹ️  [{ch['id']}] モデル {m} は上限/利用不可のため予備モデルへ切替...")
                    continue
                if "429" in err_str or "503" in err_str:
                    log(f"  ℹ️  [{ch['id']}] モデル {m} が混雑のため別モデルを試行...")
                    continue
                break

        raise RuntimeError(f"{ch['id']} の音声生成に失敗: {last_err}") from last_err

    results: dict[str, str] = {}
    if max_workers == 1:
        for order, (_, ch, out_path) in enumerate(todo):
            cid, rel_saved = process_one(order, ch, out_path)
            results[cid] = rel_saved
            if order < len(todo) - 1 and delay > 0:
                time.sleep(delay)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(process_one, order, ch, out_path): ch["id"]
                for order, (_, ch, out_path) in enumerate(todo)
            }
            for fut in concurrent.futures.as_completed(futures):
                cid, rel_saved = fut.result()
                results[cid] = rel_saved

    for ch in episode.get("chapters", []):
        if ch["id"] in results:
            if ch.get("audioFile") != results[ch["id"]]:
                ch["audioFile"] = results[ch["id"]]
                updated = True
            if not ch.get("audioReady"):
                ch["audioReady"] = True
                updated = True

    if updated:
        recalculate_durations(episode)
        ep_path.write_text(json.dumps(episode, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sync_data_js()
    log(f"⏱️  音声生成完了（{len(results)}章 / 合計 {time.time() - t_start:.1f}秒）")


def main() -> None:
    parser = argparse.ArgumentParser(description="Gemini TTSで漢文ポッドキャスト音声を並列生成")
    parser.add_argument("--episode", default="kikokushi_09_ken", help="エピソードID")
    parser.add_argument("--chapter", default="", help="特定章だけ生成（例: 01_ch1）")
    parser.add_argument("--voice", default="", help="声の名前（例: Charon, Kore, Orus, Aoede 等30種類）")
    parser.add_argument("--model", default="", help="Gemini TTSモデル名（未指定時は自動選択＆フォールバック）")
    parser.add_argument("--workers", type=int, default=3, help="同時並列数（既定: 3。1にすると直列実行）")
    parser.add_argument("--delay", type=float, default=0.0, help="直列実行時の章間待機秒数（既定: 0）")
    parser.add_argument("--force", action="store_true", help="既存音声があっても再生成する")
    parser.add_argument("--from-script", action="store_true", help="編集済みの speech_script.txt を反映してから音声生成する")
    args = parser.parse_args()

    api_key = load_api_key()
    if not api_key:
        print("❌ GEMINI_API_KEY が設定されていません。", file=sys.stderr)
        print('  .env に GEMINI_API_KEY="あなたのキー" と書いてから再実行してください。', file=sys.stderr)
        sys.exit(1)

    try:
        generate_for_episode(
            episode_id=args.episode,
            api_key=api_key,
            voice=args.voice,
            model=args.model,
            chapter_id=args.chapter,
            delay=args.delay,
            force=args.force,
            from_script=args.from_script,
            workers=args.workers,
        )
    except Exception as exc:
        print(f"❌ {exc}", file=sys.stderr)
        sys.exit(1)

    print("\n✨ 完了しました！")


if __name__ == "__main__":
    main()

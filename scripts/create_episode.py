#!/usr/bin/env python3
"""
中国古典を「適正尺（既定: 最大20分）へ自動分割」し、
「表示用（原文＋美しい読み下し文）」と「音声用台本（TTS誤読ゼロの読み校正版）」を
完全に分離して生成するワンストップ・パイプライン。

処理ステップ:
  ① 素材検索（Wikisource 中国語版 API から正確な原文を取得。無料・上限なし）
  ①.5 エピソード分割プランニング（最大20分=約6,000文字以内に収まるよう論旨ごとに自動分割）
  ② 表示用コンテンツ生成（原文・ルビ付き読み下し文・現代語訳・ビジネス実例）
  ②.5 音声専用台本の作成＆読み校正（難読漢字・古典訓読みをひらがな化 + 推定分数チェック + speech_script.txt 出力）
  ③ 音声生成（Gemini TTS → 軽量M4A）＆本棚登録（--publish で GitHub Pages 公開まで）

使い方例:
  python3 scripts/create_episode.py "鬼谷子 第十篇 謀" --max-minutes 20 --voice Charon
  python3 scripts/create_episode.py "荘子 逍遥遊" --max-minutes 20 --plan-only
  python3 scripts/create_episode.py "韓非子 説難" --max-minutes 15 --part 1 --voice Orus --publish
"""

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_audio  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parent.parent
EPISODES_DIR = ROOT_DIR / "episodes"

TEXT_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
]

# 実行中に 404/503 が続いたモデルを記憶し、毎ステップ待ち直すのを防ぐ
_SKIPPED_TEXT_MODELS: set[str] = set()

WIKISOURCE_API = "https://zh.wikisource.org/w/api.php"
USER_AGENT = "KanbunPodcastReader/1.0 (https://github.com/local/kanbun-podcast-reader)"


def call_gemini_text(
    api_key: str,
    prompt: str,
    model: str = "",
    use_search: bool = False,
    json_mode: bool = False,
    max_retries: int = 2,
) -> tuple[str, list[dict]]:
    """Gemini REST APIでテキスト生成（404/429/503/タイムアウト時の高速フォールバック付き）。"""
    models = [model] if model else [m for m in TEXT_MODELS if m not in _SKIPPED_TEXT_MODELS]
    if not models:
        models = list(TEXT_MODELS)
    last_err = None

    for m in models:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{m}:generateContent?key={api_key}"
        )

        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.35 if not json_mode else 0.25,
            },
        }
        if use_search:
            payload["tools"] = [{"googleSearch": {}}]
        if json_mode:
            payload["generationConfig"]["responseMimeType"] = "application/json"

        data = json.dumps(payload).encode("utf-8")

        for attempt in range(1, max_retries + 1):
            req = urllib.request.Request(
                url,
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=45, context=generate_audio.get_ssl_context()) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                    candidates = body.get("candidates", [])
                    if not candidates:
                        raise RuntimeError(f"応答が空でした: {body}")
                    cand = candidates[0]
                    parts = cand.get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in parts if "text" in p).strip()

                    sources = []
                    gm = cand.get("groundingMetadata") or {}
                    seen = set()
                    for chunk in gm.get("groundingChunks", []):
                        web = chunk.get("web") or {}
                        uri = web.get("uri")
                        title = web.get("title") or uri
                        if uri and uri not in seen:
                            seen.add(uri)
                            sources.append({"title": title, "url": uri})
                    return text, sources
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8", errors="replace")
                last_err = RuntimeError(f"HTTP {e.code} ({m}): {err_body[:400]}")
                if e.code in (429, 503) and attempt < max_retries:
                    wait_sec = 4 * attempt
                    print(f"  ⏳ 一時混雑/制限 ({e.code}, {m})。{wait_sec}秒待って再試行します...")
                    time.sleep(wait_sec)
                    continue
                if e.code in (404, 429, 503) and len(models) > 1:
                    if e.code in (404, 503):
                        _SKIPPED_TEXT_MODELS.add(m)
                    print(f"  ℹ️  モデル {m} をスキップし、別モデルへ切り替えます ({e.code})...")
                    break
                raise last_err from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last_err = RuntimeError(f"Network/Timeout ({m}): {e}")
                if attempt < max_retries:
                    print(f"  ⏳ 通信タイムアウト ({m})。再試行します...")
                    time.sleep(3)
                    continue
                if len(models) > 1:
                    _SKIPPED_TEXT_MODELS.add(m)
                    print(f"  ℹ️  モデル {m} が応答遅延のため別モデルへ切り替えます...")
                    break
                raise last_err from e

    raise last_err or RuntimeError("テキスト生成に失敗しました。")


def sanitize_ruby_html(ruby_html: str, fallback_plain: str) -> str:
    """<ruby>タグの崩れや不要タグを検査・修復し、安全なHTMLを返す。"""
    if not ruby_html:
        return fallback_plain
    s = re.sub(r"<nbsp\s*/?>", "", ruby_html)
    # 不正な <ruby>漢字/よみ</ruby> 形式を修復
    s = re.sub(r"<ruby>([^<>/]+)/([^<>/]+)</ruby>", r"<ruby>\1<rt>\2</rt></ruby>", s)
    # 漢字とルビが同一 (<ruby>生<rt>生</rt></ruby>) なら外す
    s = re.sub(r"<ruby>([^<>]+)<rt>\1</rt></ruby>", r"\1", s)
    # 開閉タグの数が一致しない場合は安全のためプレーン本文へフォールバック
    if s.count("<ruby>") != s.count("</ruby>") or s.count("<rt>") != s.count("</rt>"):
        return fallback_plain
    return s


def parse_json_response(raw_text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip())
    try:
        return json.loads(cleaned, strict=False)
    except json.JSONDecodeError:
        # 文字列内の生改行や制御文字を退避して再試行
        fixed = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", cleaned)
        return json.loads(fixed, strict=False)


def fetch_wikisource_pages(queries: list[str], max_pages: int = 3) -> tuple[str, list[dict]]:
    """中国語版 Wikisource API から古典原文ページを無料取得する。"""
    ctx = generate_audio.get_ssl_context()
    candidate_titles: list[str] = []
    seen_titles: set[str] = set()

    for q_str in queries:
        if not q_str:
            continue
        params = urllib.parse.urlencode({
            "action": "query",
            "list": "search",
            "srsearch": q_str,
            "srlimit": 5,
            "format": "json",
        })
        req = urllib.request.Request(f"{WIKISOURCE_API}?{params}", headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                for hit in data.get("query", {}).get("search", []):
                    t = hit.get("title", "")
                    if t and t not in seen_titles and not any(bad in t for bad in ("篇目考", "跋", "序", "目録")):
                        seen_titles.add(t)
                        candidate_titles.append(t)
        except Exception:
            continue

    # 直接タイトル一致候補も試す（例: 莊子/逍遙遊, 韓非子/說難, 鬼谷子）
    extracted_chunks: list[str] = []
    sources: list[dict] = []

    for title in candidate_titles[:max_pages]:
        params = urllib.parse.urlencode({
            "action": "query",
            "titles": title,
            "prop": "extracts",
            "explaintext": 1,
            "redirects": 1,
            "format": "json",
        })
        req = urllib.request.Request(f"{WIKISOURCE_API}?{params}", headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=25, context=ctx) as resp:
                pages = json.loads(resp.read().decode("utf-8")).get("query", {}).get("pages", {})
                for p in pages.values():
                    ext = (p.get("extract") or "").strip()
                    actual_title = p.get("title") or title
                    if len(ext) >= 80:
                        url = "https://zh.wikisource.org/wiki/" + urllib.parse.quote(actual_title.replace(" ", "_"))
                        sources.append({"title": f"Wikisource: {actual_title}", "url": url})
                        # 長大な合本ページの場合は先頭・該当箇所が収まる最大18,000字まで取得
                        extracted_chunks.append(f"=== {actual_title} ===\n{ext[:18000]}")
        except Exception:
            continue

    return "\n\n".join(extracted_chunks), sources


def step1_search_source(api_key: str, topic: str, model: str = "") -> tuple[str, list[dict]]:
    """① 中国語版 Wikisource API で正確な古典原文を取得し、該当篇を正確に抽出する。"""
    print(f"\n🔎 [ステップ①] 素材を検索しています: 「{topic}」 ...")

    # まず検索用の繁体字タイトル候補を軽量作成
    q_prompt = f"""中国古典リクエスト「{topic}」を中国語版 Wikisource (zh.wikisource.org) で検索するための繁体字クエリをJSONで返してください。
例：「荘子 逍遥遊」→ {{"book": "莊子", "chapter": "逍遙遊", "queries": ["莊子/逍遙遊", "莊子 逍遙遊"]}}
例：「鬼谷子 第十篇 謀」→ {{"book": "鬼谷子", "chapter": "謀", "queries": ["鬼谷子 謀", "鬼谷子/謀", "鬼谷子"]}}
例：「韓非子 説難」→ {{"book": "韓非子", "chapter": "說難", "queries": ["韓非子/說難", "韓非子 說難"]}}

出力JSON:
{{"book": "繁体字の書名", "chapter": "繁体字の篇名", "queries": ["クエリ1", "クエリ2", "クエリ3"]}}"""

    q_raw, _ = call_gemini_text(api_key=api_key, prompt=q_prompt, model=model, json_mode=True)
    q_info = parse_json_response(q_raw)
    queries = q_info.get("queries") or [topic]
    book_tc = q_info.get("book", "")
    chapter_tc = q_info.get("chapter", "")
    if book_tc and chapter_tc:
        direct = f"{book_tc}/{chapter_tc}"
        if direct not in queries:
            queries.insert(0, direct)

    wiki_text, sources = fetch_wikisource_pages(queries, max_pages=3)
    if wiki_text:
        print(f"  📖 Wikisource から原文データを取得しました（{len(wiki_text)}文字 / {len(sources)}件）")
        for s in sources:
            print(f"     - {s['title']}")
    else:
        print("  ℹ️  Wikisource で直接一致が見つからなかったため、古典知識ベースから整理します。")

    extract_prompt = f"""あなたは中国古典（漢文）の文献学者です。
ユーザーのリクエスト「{topic}」（書名：{book_tc} / 篇名：{chapter_tc}）について、以下の Wikisource 取得テキストから**該当篇の正確な原文（白文・句読点付き）だけ**を漏れなく抽出し、論旨の段落ごとに番号を振って整理してください。

【Wikisource 取得テキスト】
{wiki_text[:24000] if wiki_text else "（取得データなし。信頼できる標準底本の原文を正確に記すこと）"}

【出力内容】
1. 書名・篇名（例：『鬼谷子』巻中・謀篇第十）
2. 該当篇の**正確な原文（白文・句読点付き）**（段落番号 1, 2, 3... 付き。省略や要約をせず、全文を正確に抽出すること）
3. 古典特有の難読字・訓読み上の重要な注意点（誤読されやすい漢字とその正確な読み）"""

    text, _ = call_gemini_text(api_key=api_key, prompt=extract_prompt, model=model, json_mode=False)
    print(f"  ✅ 素材整理完了（抽出テキスト: {len(text)}文字）")
    return text, sources


def step1_5_plan_parts(
    api_key: str,
    topic: str,
    source_material: str,
    max_minutes: int,
    chars_per_minute: int,
    model: str = "",
) -> dict:
    """①.5 原文のボリュームから、1エピソードが max_minutes 以内に収まるよう意味のまとまりで分割設計する。"""
    max_chars = max_minutes * chars_per_minute
    target_chars = int(max_chars * 0.78)
    print(f"\n📐 [ステップ①.5] 適正尺（上限 {max_minutes}分 ≒ {max_chars}文字 / 目標 約{target_chars}文字）で分割設計中 ...")

    prompt = f"""あなたは通勤向け音声教養番組のプロデューサーです。
以下の中国古典の調査素材を、**1エピソードあたり音声ベースで最大{max_minutes}分（読み上げ文字数 上限{max_chars}文字、理想は{int(target_chars*0.75)}〜{target_chars}文字 ≒ {int(max_minutes*0.6)}〜{int(max_minutes*0.8)}分）**に収まるよう、エピソード分割プランを作成してください。

【分量計算の目安（重要）】
- 漢文原文100文字を「ひらがな開きの書き下し文（約240文字）＋現代語訳（約200文字）＋ビジネス実例解説（約240文字）」に仕立てると、読み上げ台本は**原文の約6.5〜7倍の文字数**になります。
- したがって、1エピソード（目標 {target_chars}文字）に収まる**原文の総量はおよそ {int(target_chars / 7.0)}〜{int(target_chars / 6.0)}文字（3〜5章段）**が適正です。
- 原文全体がこれより長い場合は、**物語・寓話・論旨の自然な切れ目**で必ず2本以上（前編・後編、または第1部・第2部・第3部…）に分割してください。
- 原文全体が十分短く1エピソードで余裕をもって収まる場合のみ `parts` を1件にしてください。

【対象テーマ】
{topic}

【調査素材】
{source_material}

【出力JSONスキーマ】
{{
  "series": "〇〇をビジネスに読む（書名に『』は付けない。例：鬼谷子をビジネスに読む、荘子をビジネスに読む）",
  "seriesReading": "シリーズ名の読み（例：きこくしをビジネスによむ）",
  "workBaseId": "英小文字とアンダースコアの基底ID（例：kikokushi_10_bou）",
  "source": "出典表記（例：『鬼谷子』巻中・謀篇第十）",
  "parts": [
    {{
      "partIndex": 1,
      "episodeNumber": "第十回（前編） など（全1部なら '第十回'）",
      "title": "篇名とパート小見出し（例：謀（ぼう）— 状況を見極める戦略の型）",
      "titleReading": "タイトルの読み上げ用表記（例：ぼう。じょうきょうをみきわめる、せんりゃくのかた）",
      "subtitle": "このパートが扱うビジネス上の問い（1行）",
      "estimatedMinutes": 15,
      "chapterOutline": [
        "第一章で扱う段落の要点",
        "第二章で扱う段落の要点"
      ],
      "assignedOriginalText": "このパートで扱う範囲の漢文原文（白文）を漏れなくそのまま転記"
    }}
  ]
}}"""

    raw_json, _ = call_gemini_text(
        api_key=api_key,
        prompt=prompt,
        model=model,
        json_mode=True,
    )
    plan = parse_json_response(raw_json)
    parts = plan.get("parts", [])
    print(f"  ✅ 分割プラン確定: 全 {len(parts)} パート（{plan.get('series')} / {plan.get('source')}）")
    for p in parts:
        orig_len = len(re.sub(r"\s+", "", p.get("assignedOriginalText", "")))
        print(
            f"     - Part {p['partIndex']}/{len(parts)}: {p['episodeNumber']}「{p['title']}」"
            f"（原文 {orig_len}字 / 予想 約{p.get('estimatedMinutes', '?')}分 / {len(p.get('chapterOutline', []))}章）"
        )
    return plan


def step2_build_display_episode(
    api_key: str,
    plan: dict,
    part: dict,
    part_total: int,
    max_minutes: int,
    chars_per_minute: int,
    voice: str,
    sources: list[dict],
    existing_txt: str = "",
    model: str = "",
) -> dict:
    """② 表示用コンテンツ（原文・ルビ付き読み下し文・現代語訳・ビジネス実例）を作成する。"""
    target_chars = int(max_minutes * chars_per_minute * 0.78)
    print(f"\n✍️  [ステップ②] 表示用テキスト作成中: Part {part['partIndex']}/{part_total}「{part['title']}」 ...")

    base_id = re.sub(r"[^a-z0-9_]+", "_", plan.get("workBaseId", "episode").lower()).strip("_")
    ep_id = base_id if part_total == 1 else f"{base_id}_p{part['partIndex']}"

    part_context = ""
    if part_total > 1:
        part_context = f"全{part_total}部のうち第{part['partIndex']}部です。オープニングでは前回の流れ（第2部以降）や今回の位置づけに触れ、最終章末尾では次回への自然な予告（最終部なら全体の総括）を入れてください。"

    extra_txt_block = ""
    if existing_txt:
        extra_txt_block = f"""
【参考：ユーザーが用意した既存原稿】
以下の構成・表現を尊重しつつ、対応する原文（白文）とルビ付き読み下し文を補完してください。
---
{existing_txt}
---
"""

    prompt = f"""あなたは中国古典をビジネスパーソン向けに解説する上質なデジタル文庫の編集長です。
ここでは**画面表示用コンテンツ（目で読んで美しい原文・読み下し文・訳・ビジネス実例）**を作成してください。
（※音声読み上げ用のひらがな変換は次の専用工程で行うため、ここでは美しい正字・標準漢字のまま丁寧に書いてください。）

【エピソード設定】
- シリーズ: {plan['series']}
- 回・表記: {part['episodeNumber']}
- タイトル: {part['title']}
- 副題: {part['subtitle']}
- 出典: {plan['source']}
- パート構成: {part_context or '全1回完結'}
- 分量目標: 読み上げ総文字数が **約{target_chars}文字以内（最大{max_minutes}分以内）** に収まる引き締まった密度にすること

【このパートで扱う原文（白文）】
{part.get('assignedOriginalText', '')}

【章立て案】
{json.dumps(part.get('chapterOutline', []), ensure_ascii=False)}
{extra_txt_block}

【各フィールドの作成ルール】
1. `chapters` の先頭は `00_opening`（オープニング）。現代のビジネス現場での身近な問いかけから入り、今回の篇の狙いを180〜260文字で提示。`original`, `kakikudashi`, `kakikudashiRuby`, `modern` は空文字 `""`。
2. 続けて 3〜6 章（`01_ch1`, `02_ch2`, ...）に原文を分割して配置する。
3. 各章の必須項目：
   - `original`: 正確な漢文の原文（白文・句読点「、」「。」付き）。省略・改変しない。
   - `kakikudashi`: 格調高く正確な日本語の書き下し文（美しい漢字表記）。
   - `kakikudashiRuby`: `kakikudashi` と一字一句同じ本文に対し、**古典特有の難読語・読み間違いやすい語のみ（1章あたり10〜15箇所程度）** `<ruby>漢字<rt>よみ</rt></ruby>` を付与したHTML文字列。日常漢字には振らないこと。タグの閉じ忘れ厳禁。
   - `modern`: 簡潔で明快な現代語訳（150〜260文字目安）。
   - `commentary`: **現代のビジネスシーンにおける具体的な実例・ケーススタディ・意思決定への応用**（180〜280文字目安）。会議・交渉・組織設計・新規事業などの具体的場面を描く。

【出力JSONスキーマ】
{{
  "chapters": [
    {{
      "id": "00_opening",
      "numberLabel": "序",
      "title": "オープニング",
      "original": "",
      "kakikudashi": "",
      "kakikudashiRuby": "",
      "modern": "",
      "commentary": "..."
    }},
    {{
      "id": "01_ch1",
      "numberLabel": "第一章",
      "title": "章の見出し",
      "original": "漢文の原文",
      "kakikudashi": "書き下し文",
      "kakikudashiRuby": "<ruby>漢<rt>かん</rt></ruby>文の書き下し文",
      "modern": "現代語訳",
      "commentary": "ビジネスシーンでの具体例と解説"
    }}
  ]
}}"""

    raw_json, _ = call_gemini_text(
        api_key=api_key,
        prompt=prompt,
        model=model,
        json_mode=True,
    )
    data = parse_json_response(raw_json)
    chapters = data.get("chapters", [])
    for i, ch in enumerate(chapters):
        if not ch.get("id"):
            ch["id"] = "00_opening" if i == 0 else f"{i:02d}_ch{i}"
        ch["kakikudashiRuby"] = sanitize_ruby_html(
            ch.get("kakikudashiRuby", ""), ch.get("kakikudashi", "")
        )
        ch["audioFile"] = f"episodes/{ep_id}/audio/{ch['id']}.m4a"

    episode = {
        "id": ep_id,
        "series": plan["series"],
        "seriesReading": plan.get("seriesReading", plan["series"]),
        "episodeNumber": part["episodeNumber"],
        "title": part["title"],
        "titleReading": part.get("titleReading", part["title"]),
        "subtitle": part["subtitle"],
        "source": plan["source"],
        "partIndex": part["partIndex"],
        "partTotal": part_total,
        "ttsStylePrompt": "calm, intellectual, measured podcast narration",
        "defaultVoice": voice,
        "createdAt": time.strftime("%Y-%m-%d"),
        "chapters": chapters,
    }
    if sources:
        episode["groundingSources"] = sources[:6]

    print(f"  ✅ 表示用コンテンツ完成（全{len(chapters)}章）")
    return episode


def step2_5_build_speech_script(
    api_key: str,
    episode: dict,
    max_minutes: int,
    chars_per_minute: int,
    model: str = "",
) -> dict:
    """②.5 表示用コンテンツから『TTS誤読ゼロの音声専用台本 (speechText)』を別工程で生成＆校正する。"""
    max_chars = max_minutes * chars_per_minute
    print(f"\n🎙️  [ステップ②.5] 音声専用台本（漢字読み校正・間調整）を作成しています ...")

    is_student = episode.get("audience") == "student"
    chapters_payload = [
        {
            "id": ch["id"],
            "stepType": ch.get("stepType", ""),
            "numberLabel": ch.get("numberLabel", ""),
            "title": ch.get("title", ""),
            "idiom": ch.get("idiom"),
            "kakikudashi": ch.get("kakikudashi", ""),
            "kakikudashiRuby": ch.get("kakikudashiRuby", ""),
            "modern": ch.get("modern", ""),
            "commentary": ch.get("commentary", ""),
            "takeaway": ch.get("takeaway", ""),
        }
        for ch in episode.get("chapters", [])
    ]

    if is_student:
        template_rules = """4. **中学生5ステップの構成テンプレート**：
   - `01_aruaru`：番組の軽いあいさつ（シリーズ名の読み＋今回のタイトル）に続けて、日常あるあるを自然なラジオトーク調で読む。
   - `02_idiom`：故事成語の読みと意味、由来ストーリーをテンポよく紹介する。
   - `03_reading`：「それでは、読み下し文を聴いてみましょう。」と前置きし、引用「」内はほぼ全面ひらがな＋自然な読点で誤読ゼロに朗読。最後に短い読みポイントを添える。
   - `04_modern`：「続いて現代語訳です。」と前置きし、情景が浮かぶように自然に読む。
   - `05_review`：日常あるあるへの振り返り＋キャッチーな一言おさらいでポジティブに締める。"""
    else:
        template_rules = """4. **章の構成テンプレート**：
   - `00_opening`：「（シリーズ名の読み）。（回）、（タイトルの読み）。（副題）。\\n\\nオープニング。\\n（導入本文）」
   - 各本編章（`01_ch1` 以降）：「（章番号）。（見出し）。\\n書き下し文です。\\n「（ひらがな開き＋読点調整済みの書き下し文）」\\n現代語訳です。\\n（現代語訳）\\n（ビジネス実例・解説）」"""

    prompt = f"""あなたは日本語の音声合成（TTS）ディレクター兼・漢文朗読の校正プロフェッショナルです。
以下の「表示用データ」をもとに、**AI音声が漢字を1つも誤読せず、自然な間（ま）とリズムで朗読できる『音声専用台本 (speechText)』**を作成してください。

【エピソード情報】
- シリーズ（読み）: {episode['series']}（読み：{episode.get('seriesReading', episode['series'])}）
- 回・タイトル（読み）: {episode['episodeNumber']} / {episode['title']}（読み：{episode.get('titleReading', episode['title'])}）
- 副題: {episode['subtitle']}
- 総文字数上限: **全章合計で {max_chars} 文字以内（音声ベースで {max_minutes} 分以内）**

【音声専用台本の絶対ルール（最重要）】
1. **表示用テキストと役割を完全に分ける**：ここは耳で聴く専用。画面には表示されないため、見た目よりも「TTSが100%正確に読めること」だけを最優先する。
2. **書き下し文パート（引用「」の中）のルール**：
   - 古典特有の漢語・訓読み・助字（例：`説`→ぜい/とく、`之`→これ、`其`→その、`此`→これ、`故`→ゆえ、`曰く`→いわく、`則ち`→すなわち、`亦`→また、`而るに`→しかるに、`以て`→もって、`謀`→はかりごと/ぼう、等）は、**TTSの誤読を物理的に防ぐため、書き下し文の引用内は思い切ってほぼ全面ひらがな（＋適切な読点「、」による息継ぎ区切り）にひらくこと**。
   - `<ruby>` 内の読み仮名と完全に一致させること。
   - 漢文の原文（白文）は絶対に入れないこと。
3. **現代語訳・ビジネス実例パートのルール**：
   - 自然な日本語イントネーションを保つため、一般的な現代漢字はそのまま残す。
   - ただし、書名・篇名・古典用語・人名・同音異義語（例：`鬼谷子`→きこくし、`荘子`→そうし、`韓非子`→かんぴし、`逍遥遊`→しょうようゆう、`説難`→ぜいなん、`第十篇`→第十へん、`謀`→ぼう、`量る`→はかる、`説く`→とく、など）で誤読リスクが少しでもある語は**必ずひらがな化**する。
{template_rules}
5. **尺の調整**：
   - 全章の `speechText` 合計が {max_chars} 文字を超えそうな場合は、書き下し文は削らず、現代語訳と解説を簡潔・明快に引き締めて必ず {max_chars} 文字以内に収めること。

【入力データ（表示用）】
{json.dumps(chapters_payload, ensure_ascii=False, indent=2)}

【出力JSONスキーマ】
{{
  "scripts": [
    {{
      "id": "00_opening",
      "speechText": "..."
    }}
  ]
}}"""

    raw_json, _ = call_gemini_text(
        api_key=api_key,
        prompt=prompt,
        model=model,
        json_mode=True,
    )
    script_map = {
        item["id"]: item["speechText"].strip()
        for item in parse_json_response(raw_json).get("scripts", [])
    }

    for ch in episode.get("chapters", []):
        if ch["id"] in script_map:
            ch["speechText"] = script_map[ch["id"]]

    total_chars, est_minutes = generate_audio.recalculate_durations(episode, chars_per_minute)
    print(f"  ✅ 音声専用台本完成: 合計 {total_chars} 文字（推定 約{est_minutes}分 / 上限 {max_minutes}分）")

    if est_minutes > max_minutes:
        print(f"  ⚠️  推定時間が上限（{max_minutes}分）を超過しているため、解説を自動調整して収めます...")
        trim_prompt = f"""以下の音声専用台本は現在 {total_chars} 文字（約{est_minutes}分）あり、上限 {max_chars} 文字（{max_minutes}分）を超えています。
書き下し文の引用部分（「」の中）と誤読防止のひらがな表記は一切崩さず、現代語訳とビジネス実例解説だけを簡潔に引き締めて、**全章合計で {int(max_chars * 0.90)} 文字以内** に収めたJSONを返してください。

【現在の台本】
{json.dumps([{"id": c["id"], "speechText": c["speechText"]} for c in episode["chapters"]], ensure_ascii=False, indent=2)}

【出力JSONスキーマ】
{{ "scripts": [ {{ "id": "...", "speechText": "..." }} ] }}"""
        trimmed_raw, _ = call_gemini_text(
            api_key=api_key,
            prompt=trim_prompt,
            model=model,
            json_mode=True,
        )
        trimmed_map = {
            item["id"]: item["speechText"].strip()
            for item in parse_json_response(trimmed_raw).get("scripts", [])
        }
        for ch in episode.get("chapters", []):
            if ch["id"] in trimmed_map:
                ch["speechText"] = trimmed_map[ch["id"]]
        total_chars, est_minutes = generate_audio.recalculate_durations(episode, chars_per_minute)
        print(f"  ✅ 調整完了: 合計 {total_chars} 文字（推定 約{est_minutes}分）")

    return episode


def load_student_guidelines() -> str:
    """docs/student_guidelines.md があれば読み込み、中学生向け生成プロンプトへ反映する。"""
    path = ROOT_DIR / "docs" / "student_guidelines.md"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    return ""


def build_student_episode(
    api_key: str,
    topic: str,
    source_material: str,
    sources: list[dict],
    max_minutes: int,
    chars_per_minute: int,
    voice: str,
    model: str = "",
    fixed_id: str = "",
    fixed_vol: str = "",
    fixed_series: str = "",
    aruaru_hint: str = "",
) -> dict:
    """中学生向け（5ステップ構成・最大10分以内・家庭ガイドライン準拠）のエピソードを作成する。"""
    max_chars = max_minutes * chars_per_minute
    target_chars = int(max_chars * 0.75)
    guidelines = load_student_guidelines()
    print(f"\n🎓 [中学生モード] 5ステップ構成（目標 約{max(5, int(max_minutes*0.75))}分 / 上限 {max_minutes}分）を作成中 ...")
    if guidelines:
        print("  📋 家庭ルール・制作ガイドライン (docs/student_guidelines.md) を適用します")

    hint_block = f"\n【日常あるあるの切り口ヒント】\n{aruaru_hint}\n" if aruaru_hint else ""
    series_rule = f'"{fixed_series}"（厳守）' if fixed_series else '"中学漢文：故事成語スタート（または 中学漢文：論語・名言スタート 等）"'
    vol_rule = f'"{fixed_vol}"（厳守）' if fixed_vol else '"Vol.1 など"'
    id_rule = f'"{fixed_id}"（厳守）' if fixed_id else '"student_英小文字アンダースコアID"'

    prompt = f"""あなたは私立進学校に通う中学1年生（女子）に向けた、通学電車で5〜8分で聴けるおしゃれで知的な「漢文スタート」音声番組の脚本家です。

【家庭ルール・制作ガイドライン（必ず厳守すること）】
{guidelines or "中学生向けにわかりやすく、夜更かしやルール違反を肯定する描写は避けること。"}

【テーマ】
{topic}
{hint_block}
【参考古典素材】
{source_material}

【絶対守る構成（5ステップの順番）】
必ず以下の **5つのパート（chapters）** をこの順番で作ること：
1. `01_aruaru` (`stepType`: "aruaru") — **①日常生活にある故事成語のあるある**
   - ガイドラインの家庭ルール（21時スマホ制限・夜更かし描写NG等）を厳守したうえで、「うわ、それわかる！」と共感できるリアルな日常シーンから軽快に入る。
2. `02_idiom` (`stepType`: "idiom") — **②故事成語（または名句・漢詩）の紹介**
   - `idiom`: `{{"word": "代表語や詩題", "reading": "よみ", "coreMeaning": "核心の意味（1行）"}}`
   - 意味と出典・背景ストーリーを簡潔に紹介。
3. `03_reading` (`stepType`: "reading") — **③読み下し文（＋原文白文＋丁寧な語句＆ドヤ顔ポイント）**
   - `original`: 正確な漢文の原文（白文・句読点付き）
   - `kakikudashi`: 正確な書き下し文
   - `kakikudashiRuby`: 難読語（8〜15箇所程度）に `<ruby>漢字<rt>よみ</rt></ruby>` を付けたHTML（閉じタグ厳守）
   - `glossary`: 中1女子が知らない可能性のある **国名・人名・昔の道具** と **テスト頻出の漢文語句** を 4〜7個リスト化 (`[{{"term": "...", "reading": "...", "meaning": "..."}}]`)。
   - `commentary`: `glossary` の語句を、音声で聴いただけでも情景が浮かぶように丁寧に・テンポよく説明する「ドヤ顔ポイント解説」。
4. `04_modern` (`stepType`: "modern") — **④現代語訳**
   - `modern`: 国語が得意な中1がすっと情景を思い浮かべられる、自然でキレのある現代語訳。
5. `05_review` (`stepType`: "review") — **⑤日常生活のあるあるでもう一度簡単におさらい**
   - `commentary`: 最初の①のあるある場面にもう一度戻って楽しく定着させ、ポジティブに締める。
   - `takeaway`: 1行で覚えられるキャッチーなまとめフレーズ。

【分量】
- 全5パート合計で **約{target_chars}文字（絶対上限 {max_chars}文字＝{max_minutes}分以内）** に収めること。

【出力JSONスキーマ】
{{
  "id": {id_rule},
  "series": {series_rule},
  "seriesReading": "シリーズの読み（例: ちゅうがくかんぶん、こじせいごスタート）",
  "episodeNumber": {vol_rule},
  "title": "題材名（よみ）",
  "titleReading": "よみ",
  "subtitle": "日常あるあるから引き寄せる1行サブタイトル",
  "source": "出典表記（例: 『戦国策』斉策）",
  "chapters": [
    {{
      "id": "01_aruaru",
      "stepType": "aruaru",
      "numberLabel": "STEP 1",
      "title": "思わず笑う日常あるあるタイトル",
      "original": "",
      "kakikudashi": "",
      "kakikudashiRuby": "",
      "modern": "",
      "commentary": "..."
    }},
    {{
      "id": "02_idiom",
      "stepType": "idiom",
      "numberLabel": "STEP 2",
      "title": "今日のことば：〇〇",
      "idiom": {{"word": "...", "reading": "...", "coreMeaning": "..."}},
      "original": "",
      "kakikudashi": "",
      "kakikudashiRuby": "",
      "modern": "",
      "commentary": "..."
    }},
    {{
      "id": "03_reading",
      "stepType": "reading",
      "numberLabel": "STEP 3",
      "title": "原文と読み下し文＆ドヤ顔ポイント",
      "original": "...",
      "kakikudashi": "...",
      "kakikudashiRuby": "...",
      "glossary": [
        {{"term": "...", "reading": "...", "meaning": "..."}}
      ],
      "modern": "",
      "commentary": "..."
    }},
    {{
      "id": "04_modern",
      "stepType": "modern",
      "numberLabel": "STEP 4",
      "title": "現代語訳でストーリーをつかむ",
      "original": "",
      "kakikudashi": "",
      "kakikudashiRuby": "",
      "modern": "...",
      "commentary": ""
    }},
    {{
      "id": "05_review",
      "stepType": "review",
      "numberLabel": "STEP 5",
      "title": "日常あるあるでおさらい！",
      "original": "",
      "kakikudashi": "",
      "kakikudashiRuby": "",
      "modern": "",
      "commentary": "...",
      "takeaway": "..."
    }}
  ]
}}"""

    raw_json, _ = call_gemini_text(api_key=api_key, prompt=prompt, model=model, json_mode=True)
    ep = parse_json_response(raw_json)
    ep_id = fixed_id or re.sub(r"[^a-z0-9_]+", "_", ep.get("id", "student_episode").lower()).strip("_")
    ep["id"] = ep_id
    if fixed_vol:
        ep["episodeNumber"] = fixed_vol
    if fixed_series:
        ep["series"] = fixed_series
    ep["audience"] = "student"
    ep["partIndex"] = 1
    ep["partTotal"] = 1
    ep["defaultVoice"] = voice
    ep["createdAt"] = time.strftime("%Y-%m-%d")
    ep["ttsStylePrompt"] = "warm, bright, natural, friendly radio host, engaging pace"
    if sources:
        ep["groundingSources"] = sources[:5]

    for ch in ep.get("chapters", []):
        ch["kakikudashiRuby"] = sanitize_ruby_html(ch.get("kakikudashiRuby", ""), ch.get("kakikudashi", ""))
        ch["audioFile"] = f"episodes/{ep_id}/audio/{ch['id']}.m4a"

    return ep


def save_and_register_episode(episode: dict) -> tuple[Path, Path]:
    """episode.json と speech_script.txt を保存し、index.json・data.js へ登録する。"""
    ep_id = episode["id"]
    ep_dir = EPISODES_DIR / ep_id
    ep_dir.mkdir(parents=True, exist_ok=True)
    ep_path = ep_dir / "episode.json"
    ep_path.write_text(json.dumps(episode, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    script_path = generate_audio.export_speech_script(episode, ep_dir)

    index_path = EPISODES_DIR / "index.json"
    if index_path.exists():
        index_data = json.loads(index_path.read_text(encoding="utf-8"))
    else:
        index_data = {"episodes": []}

    entry = {
        "id": ep_id,
        "audience": episode.get("audience", "business"),
        "series": episode["series"],
        "episodeNumber": episode["episodeNumber"],
        "title": episode["title"],
        "subtitle": episode["subtitle"],
        "source": episode["source"],
        "partIndex": episode.get("partIndex", 1),
        "partTotal": episode.get("partTotal", 1),
        "estimatedMinutes": episode.get("estimatedMinutes", 10),
        "path": f"episodes/{ep_id}/episode.json",
    }

    episodes_list = index_data.get("episodes", [])
    existing_idx = next((i for i, e in enumerate(episodes_list) if e["id"] == ep_id), None)
    if existing_idx is not None:
        episodes_list[existing_idx] = entry
    else:
        episodes_list.append(entry)
    index_data["episodes"] = episodes_list

    index_path.write_text(json.dumps(index_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    generate_audio.sync_data_js()
    print(f"  📚 本棚へ登録: episodes/{ep_id}/episode.json")
    print(f"  📝 音声台本出力: episodes/{ep_id}/speech_script.txt")
    return ep_path, script_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="中国古典を適正尺（最大20分）に自動分割し、表示用＋音声専用台本＋音声を一括生成"
    )
    parser.add_argument("topic", help="作品名・篇名（例: '鬼谷子 第十篇 謀', '韓非子 矛盾', '李白 静夜思'）")
    parser.add_argument("--mode", choices=["business", "student"], default="business", help="対象モード（business / student）")
    parser.add_argument("--max-minutes", type=int, default=0, help="最大音声分数（未指定時: business=20, student=10）")
    parser.add_argument("--chars-per-minute", type=int, default=300, help="1分あたりの読み上げ文字数目安（既定: 300）")
    parser.add_argument("--part", type=int, default=0, help="特定パートだけ生成（businessモード用）")
    parser.add_argument("--plan-only", action="store_true", help="分割プランだけ表示して終了（businessモード用）")
    parser.add_argument("--voice", default="", help="声の名前（未指定時: business=Charon, student=Aoede）")
    parser.add_argument("--text-model", default="", help="文章生成モデル（既定: gemini-3.5-flash-lite）")
    parser.add_argument("--tts-model", default="", help="音声生成モデル（未指定時は自動選択）")
    parser.add_argument("--from-txt", default="", help="既存の台本txtファイルを読み込んで原文・音声台本を補完する")
    parser.add_argument("--text-only", action="store_true", help="表示用JSONと音声台本のみ作成し、音声生成はスキップ")
    parser.add_argument("--publish", action="store_true", help="生成完了後にそのまま GitHub Pages へ公開する")
    parser.add_argument("--workers", type=int, default=3, help="音声生成の同時並列数（既定: 3）")
    parser.add_argument("--delay", type=float, default=0.0, help="直列(--workers 1)時の章間待機秒数")
    args = parser.parse_args()

    api_key = generate_audio.load_api_key()
    if not api_key:
        print("❌ GEMINI_API_KEY が設定されていません。", file=sys.stderr)
        print('  .env に GEMINI_API_KEY="あなたのキー" と書くか、export GEMINI_API_KEY="..." を実行してください。', file=sys.stderr)
        sys.exit(1)

    existing_txt = ""
    if args.from_txt:
        txt_path = Path(args.from_txt).expanduser()
        if not txt_path.exists():
            print(f"❌ 指定ファイルが見つかりません: {txt_path}", file=sys.stderr)
            sys.exit(1)
        existing_txt = txt_path.read_text(encoding="utf-8")
        print(f"📄 既存原稿を読み込みました: {txt_path}")

    max_minutes = args.max_minutes or (10 if args.mode == "student" else 20)
    voice = args.voice or ("Aoede" if args.mode == "student" else "Charon")

    # ① 素材検索
    source_material, sources = step1_search_source(api_key, args.topic, model=args.text_model)

    if args.mode == "student":
        episode = build_student_episode(
            api_key=api_key,
            topic=args.topic,
            source_material=source_material,
            sources=sources,
            max_minutes=max_minutes,
            chars_per_minute=args.chars_per_minute,
            voice=voice,
            model=args.text_model,
        )
        episode = step2_5_build_speech_script(
            api_key=api_key,
            episode=episode,
            max_minutes=max_minutes,
            chars_per_minute=args.chars_per_minute,
            model=args.text_model,
        )
        save_and_register_episode(episode)
        if not args.text_only:
            generate_audio.generate_for_episode(
                episode_id=episode["id"],
                api_key=api_key,
                voice=voice,
                model=args.tts_model,
                delay=args.delay,
                workers=args.workers,
            )
        print(f"\n🎉 中学生モード（5ステップ）完了！（ID: {episode['id']}）")
        if args.publish and not args.text_only:
            import publish  # noqa: E402
            publish.publish(message=f"Add student episode: {episode['title']}")
        return

    # ①.5 最大分数に基づく自動分割プランニング
    plan = step1_5_plan_parts(
        api_key=api_key,
        topic=args.topic,
        source_material=source_material,
        max_minutes=max_minutes,
        chars_per_minute=args.chars_per_minute,
        model=args.text_model,
    )

    if args.plan_only:
        print("\n📋 --plan-only のため分割プランの確認のみで終了しました。")
        print(f'   第1部だけ作るには: python3 scripts/create_episode.py "{args.topic}" --max-minutes {args.max_minutes} --part 1')
        return

    parts = plan.get("parts", [])
    part_total = len(parts)
    if args.part > 0:
        parts = [p for p in parts if p.get("partIndex") == args.part]
        if not parts:
            print(f"❌ 指定パート {args.part} は存在しません（全{part_total}部）。", file=sys.stderr)
            sys.exit(1)

    created_ids = []
    for part in parts:
        # ② 表示用コンテンツ作成
        episode = step2_build_display_episode(
            api_key=api_key,
            plan=plan,
            part=part,
            part_total=part_total,
            max_minutes=max_minutes,
            chars_per_minute=args.chars_per_minute,
            voice=voice,
            sources=sources,
            existing_txt=existing_txt if part_total == 1 else "",
            model=args.text_model,
        )

        # ②.5 音声専用台本の生成＆読み校正
        episode = step2_5_build_speech_script(
            api_key=api_key,
            episode=episode,
            max_minutes=max_minutes,
            chars_per_minute=args.chars_per_minute,
            model=args.text_model,
        )

        save_and_register_episode(episode)
        created_ids.append(episode["id"])

        # ③ 音声生成
        if not args.text_only:
            generate_audio.generate_for_episode(
                episode_id=episode["id"],
                api_key=api_key,
                voice=voice,
                model=args.tts_model,
                delay=args.delay,
                workers=args.workers,
            )

    if args.text_only:
        print("\n📝 --text-only のためテキスト＋音声台本の生成のみで終了しました。")
        for ep_id in created_ids:
            print(f"   台本確認: episodes/{ep_id}/speech_script.txt")
            print(f"   音声生成: python3 scripts/generate_audio.py --episode {ep_id} --from-script --voice {args.voice}")
        return

    print(f"\n🎉 全ステップ完了！（作成エピソード: {', '.join(created_ids)}）")
    if args.publish:
        import publish  # noqa: E402
        publish.publish(message=f"Add episodes: {args.topic} ({', '.join(created_ids)})")
    else:
        print("   GitHub Pages へ反映するには: python3 scripts/publish.py")


if __name__ == "__main__":
    main()

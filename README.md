# 漢文ポッドキャスト・リーダー

**原文（白文）と読み下し文を眺めながら、高品質なAI音声解説を通勤中のiPhoneで聴く**ための専用Webアプリ（PWA）＆自動生成ツールです。  
鬼谷子・荘子・韓非子・論語など、好きな中国古典を **最大20分などの適正尺に自動分割** し、**表示用（美しい漢字＋ルビ）** と **音声専用台本（TTS誤読ゼロのひらがな読み校正版）** を分けて **並列高速生成** できます。

---

## 初回セットアップ（1回だけ）

### 1. APIキーを `.env` に保存する（Git・公開対象から完全除外）
```bash
cd /Users/kitazume-family/Documents/AntiGravity/kanbun-podcast-reader
echo 'GEMINI_API_KEY="あなたのGemini APIキー"' > .env
```

### 2. GitHub Pages 公開設定（Mac に `git` を入れなくても1コマンドで公開可能！）
1. GitHub で新しい **Public** リポジトリを作成（例：`kanbun-podcast-reader`）
2. GitHub のトークン作成画面（https://github.com/settings/personal-access-tokens/new ）でトークンを発行：
   * **Repository access**：`Only select repositories` → 作成したリポジトリを選択
   * **Repository permissions**：
     * `Contents` → **Read and write**
     * `Pages` → **Read and write**
3. `.env` に以下の2行を追記：
   ```env
   GITHUB_REPO="あなたのGitHubID/kanbun-podcast-reader"
   GITHUB_TOKEN="github_pat_あなたのトークン"
   ```
4. 公開コマンドを実行（変更ファイルのみ自動アップロード＋GitHub Pagesも自動有効化）：
   ```bash
   python3 scripts/publish.py
   ```
5. 1〜2分後に表示されたURL（`https://<あなたのGitHub ID>.github.io/kanbun-podcast-reader/`）を iPhone の Safari で開き、**「共有 → ホーム画面に追加」**

> **セキュリティ**：`.env` や `gemini_api.txt` は公開対象から完全除外され、`publish.py` が公開前に APIキー・トークンの混入チェックを自動実行します。

---

## 普段の使い方

### 1. 新しい古典を検索 → 最大20分へ自動分割 → 音声並列生成 → 公開
```bash
# まず何パートに分かれるかだけ確認する
python3 scripts/create_episode.py "荘子 逍遥遊" --max-minutes 20 --plan-only

# 3並列で高速生成してそのまま GitHub Pages へ公開（第1部だけ作る場合は --part 1）
python3 scripts/create_episode.py "荘子 逍遥遊" --max-minutes 20 --part 1 --voice Charon --publish
```

### 2. 既存エピソードの音声生成・読み手直し（3並列高速版）
```bash
# エピソード全体の音声を3並列で高速生成
python3 scripts/generate_audio.py --episode kikokushi_09_ken --voice Charon --workers 3

# speech_script.txt の読みだけ直して特定章を再生成（画面の原文・読み下し文は崩れません）
python3 scripts/generate_audio.py --episode kikokushi_09_ken --from-script --chapter 02_ch2 --force
python3 scripts/publish.py
```

---

## 通勤中のiPhoneでのオフライン再生

1. 出発前（Wi-Fi環境）に iPhone のホーム画面からアプリを開く
2. 右上の **「本棚」** から聴きたい作品を選び、ツールバーの **「📥 オフライン保存」** をタップ
3. **「✓ オフライン可」** に変われば、地下鉄や機内モードでも途切れず再生できます

---

## ローカル動作確認（自宅Wi-Fi）
```bash
python3 scripts/serve.py
```

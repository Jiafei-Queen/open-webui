<h2>Open WebUI</h2>

<p>Open WebUI は <a href="https://docs.openwebui.com/"><strong>AI のためのホーム</strong></a>です。拡張可能で使いやすく、完全オフラインでの動作に対応したセルフホスト型プラットフォームです。Ollama でローカルモデルに接続するほか、OpenAI 互換 API を通じてローカルやクラウドのモデルを利用したり、<a href="https://docs.openwebui.com/features/open-terminal/agents">Agent Client Protocol (ACP)</a> を通じてエージェントを追加したりできます。</p>

[English](README.md) |
[简体中文](README.zh.md) |
[繁體中文](README.zht.md) |
[한국어](README.ko.md) |
[Deutsch](README.de.md) |
[Español](README.es.md) |
[Français](README.fr.md) |
[Italiano](README.it.md) |
[Dansk](README.da.md) |
[日本語](README.ja.md) |
[Polski](README.pl.md) |
[Русский](README.ru.md) |
[Bosanski](README.bs.md) |
[العربية](README.ar.md) |
[Norsk](README.no.md) |
[Português (Brasil)](README.br.md) |
[ไทย](README.th.md) |
[Türkçe](README.tr.md) |
[Українська](README.uk.md) |
[বাংলা](README.bn.md) |
[Ελληνικά](README.gr.md) |
[Tiếng Việt](README.vi.md)

[![Open WebUI のデモ](https://cdn.openwebui.com/open-webui-demo.gif)](https://docs.openwebui.com/)

![GitHub stars](https://img.shields.io/github/stars/open-webui/open-webui?style=social)
![GitHub forks](https://img.shields.io/github/forks/open-webui/open-webui?style=social)
![GitHub watchers](https://img.shields.io/github/watchers/open-webui/open-webui?style=social)
![GitHub repo size](https://img.shields.io/github/repo-size/open-webui/open-webui)
![GitHub language count](https://img.shields.io/github/languages/count/open-webui/open-webui)
![GitHub top language](https://img.shields.io/github/languages/top/open-webui/open-webui)
![GitHub last commit](https://img.shields.io/github/last-commit/open-webui/open-webui?color=red)
[![Discord](https://img.shields.io/badge/Discord-Open_WebUI-blue?logo=discord&logoColor=white)](https://discord.gg/5rJgQTnV4s)
[![](https://img.shields.io/static/v1?label=Sponsor&message=Support&logo=GitHub&color=%23fe8e86)](https://github.com/sponsors/open-webui)

[Open WebUI をもっと知る →](https://docs.openwebui.com/)

### このフォークについて

このフォークは上流の Open WebUI をベースに、外部モデルサービスを利用する低リソースなセルフホスト向けの機能を少数追加しています。

- **カスタム軽量 Docker イメージ**（`Dockerfile.custom`）：ローカルのモデルランタイム（`torch`、`transformers`、`sentence-transformers`、Whisper、RapidOCR、OpenCV）を含めず、ローカルのドキュメントローダーと Chroma は維持します。埋め込み、リランク、音声認識/合成、画像理解には外部サービスが必要です。**Custom Docker Image** ワークフローでマルチアーキテクチャ（`amd64`/`arm64`）イメージを手動ビルドし、`ghcr.io/<owner>/<repo>:custom` にプッシュできます。詳細は [custom-lightweight-image.md](docs/deployment/custom-lightweight-image.md) を参照してください。
- **スキャン PDF のページ画像 RAG**：取り込み時にビジョンモデルでスキャンページの要約を生成し、検索でヒットしたページ画像をチャット履歴に保存せずビジョンモデルへのリクエストに添付します。`RAG_PAGE_IMAGES_*` 設定で調整できます。
- **送信画像の最適化**：モデルプロバイダーへ送る前にインライン画像を縮小・再エンコードできます。元のファイルとプレビューは変更されません。既定では無効です。詳細は [model-image-optimization.md](docs/features/model-image-optimization.md) を参照してください。
- **メッセージ履歴レール**：チャット左側に表示されるドラッグ可能なユーザーメッセージのレール。プレビューとメッセージへのジャンプに対応し、インターフェース設定で表示切替や自動非表示を設定できます。
- チャットメッセージ内の**コンパクトな画像添付サムネイル**。
- **ユーザーメッセージのカード表示**：インターフェース設定で、自分のメッセージをテキスト・添付・操作をまとめた 1 つの角丸カードとして表示できます（カスタム CSS のパネルと同じ形）。

**対象ユーザー**：NAS、Raspberry Pi、ARM デバイスで外部 AI API を使ってセルフホストする方、スキャン PDF をビジョンモデルで検索したい方、回線が遅く画像の多いチャット履歴を扱う方、長いチャット内でメッセージ間を頻繁に移動するヘビーユーザー。

**制限**：カスタムイメージにはローカルの埋め込み/リランクモデル、Whisper による音声認識/合成、ローカル OCR が含まれません。このイメージでナレッジベース機能を使う前に外部サービスを設定してください。

### インストール

#### Python

Python 3.12 が必要です。

```bash
pip install open-webui
open-webui serve
```

その後、[http://localhost:8080](http://localhost:8080) を開きます。

#### Docker

```bash
docker run -d -p 3000:8080 --add-host=host.docker.internal:host-gateway -v open-webui:/app/backend/data --name open-webui --restart always ghcr.io/open-webui/open-webui:main
```

その後、[http://localhost:3000](http://localhost:3000) を開きます。

| イメージタグ | 内容                                                                 |
| ------------ | -------------------------------------------------------------------- |
| `:main`      | ローカル AI 用の依存パッケージを含む標準イメージ                     |
| `:slim`      | 埋め込み、ドキュメント抽出、音声処理に外部サービスを使う軽量イメージ |
| `:cuda`      | CUDA アクセラレーション対応の Open WebUI                             |
| `:ollama`    | Ollama を同梱した Open WebUI                                         |
| `:dev`       | 最新の開発ビルド                                                     |

必要に応じて、`docker run` のイメージ名の前に以下のオプションを追加してください。

| オプション                                           | 用途                                                                           |
| ---------------------------------------------------- | ------------------------------------------------------------------------------ |
| `-e OLLAMA_BASE_URL=http://your-ollama-server:11434` | 別のサーバー上の Ollama に接続                                                 |
| `-e OPENAI_API_KEY=your_secret_key`                  | OpenAI API キーを設定                                                          |
| `-e HF_HUB_OFFLINE=1`                                | オフライン利用のため Hugging Face のモデルダウンロードを無効化                 |
| `--gpus all`                                         | `:cuda` または `:ollama` で Nvidia GPU を利用。Nvidia Container Toolkit が必要 |

セットアップ手順と設定項目は [Docker インストールガイド](https://docs.openwebui.com/getting-started/quick-start/)をご覧ください。

#### デスクトップアプリ

macOS、Windows、Linux 向けの[ネイティブデスクトップアプリをダウンロード](https://github.com/open-webui/desktop)。

[ドキュメントを読む →](https://docs.openwebui.com/getting-started/)

### エコシステム

- [Open Terminal](https://github.com/open-webui/open-terminal) / [Terminals (Enterprise)](https://github.com/open-webui/terminals): Open WebUI を完全なエージェント実行基盤にするアクション層。ユーザーごとのワークスペースを管理するエンタープライズ向けオーケストレーションにも対応。
- [Knowledge Base Sync (oikb)](https://github.com/open-webui/oikb): フォルダー、リポジトリ、バケット、Wiki を差分同期し、Open WebUI のナレッジベースに反映。
- [Open WebUI Computer](https://github.com/open-webui/computer): 自分のコンピューターをどのブラウザーからでも。ファイル、エディター、ターミナル、Git、任意の AI エージェントが実際のマシン上で動作。

詳しくは[エコシステムのドキュメント](https://docs.openwebui.com/ecosystem/)をご覧ください。

### トラブルシューティングと更新

接続の問題は[トラブルシューティングガイド](https://docs.openwebui.com/troubleshooting/)、インストールの更新は[更新ガイド](https://docs.openwebui.com/getting-started/updating)をご覧ください。

### ドキュメント

設定と使い方は[ドキュメント](https://docs.openwebui.com/)、今後の予定は[ロードマップ](https://docs.openwebui.com/roadmap/)をご覧ください。

Docker Compose、Kubernetes、その他の構成については[インストールドキュメント](https://docs.openwebui.com/getting-started/)をご覧ください。

### サポート

[Issue を作成](https://github.com/open-webui/open-webui/issues)するか、[ディスカッションを開始](https://github.com/open-webui/open-webui/discussions)してください。

[Reddit](https://www.reddit.com/r/OpenWebUI/)、[X](https://x.com/OpenWebUI)、[Discord](https://discord.gg/5rJgQTnV4s)でも発信しています。

### セキュリティ

脆弱性は [GitHub Security Advisories](https://github.com/open-webui/open-webui/security) を通じて非公開で報告してください。セキュリティ報告は GitHub 経由でのみ受け付けています。

### スター数の推移

<a href="https://star-history.com/#open-webui/open-webui&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date" />
    <img alt="スター数の推移グラフ" src="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date" />
  </picture>
</a>

#### ライセンス

Open WebUI のブランド表示の保持を求める Open WebUI License に基づくコードと、それぞれ元のライセンスが適用される過去の貢献が含まれています。条件と履歴は [LICENSE](./LICENSE) と [LICENSE_HISTORY](./LICENSE_HISTORY) をご覧ください。

[エンタープライズ](https://docs.openwebui.com/enterprise) · [採用情報](https://careers.openwebui.com/) · [スポンサー](https://github.com/sponsors/open-webui)

作成者：[Timothy Jaeryang Baek](https://github.com/tjbck)。

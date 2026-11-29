# Discord Bot - Minecraft Server Manager

ConoHa GameでホストされたMinecraftサーバーをDiscordから管理するBotです。
RCONとSSHを活用して、ホワイトリスト・ブラックリスト管理、バックアップ、サーバー制御を行います。

## 機能

### 説明用機能
- `/setsumei` - setsumeiyou.pngを送信
- `/slot` - 3桁スロットを回す（同じ数字3つで当たり）
	- 管理者: 回数制限なし
	- 一般ユーザー: 1日1回（JST基準）

### ホワイトリスト管理
- `/whitelist_list` - 現在のホワイトリストを表示
- `/whitelist_archive` - `whitelist_archive.json` に記録された履歴を表示
- `/whitelist_reset` - whitelist_b.jsonファイルからホワイトリストをリセット
- `/whitelist <プレイヤー名>` - Minecraftホワイトリストにプレイヤーを追加
- `/whitelist` と `/whitelist_apply` は追加成功時に `whitelist_archive.json` へ履歴を追記（重複なし）
- `/whitelist_remove <プレイヤー名>` - Minecraftホワイトリストからプレイヤーを除去
- `/whitelist_apply <プレイヤー名>` - 一般ユーザが申請し、管理者の許可ボタンでホワイトリストに追加
	- フロー: 申請 -> 管理者が「許可」ボタン押下 -> 追加実行
	- 申請メッセージは15分でタイムアウト

### ブラックリスト管理
- `/blacklist <プレイヤー名>` - プレイヤーをブラックリスト（ban）に追加
- `/blacklist_list` - 現在のブラックリストを表示

### バックアップ管理
- `/backup` - `/opt/minecraft_server` を圧縮して ConoHaバックアップを作成
- `/backup_list` - ConoHa自動バックアップの一覧を表示（新しい順・最大20件）
- `/backup_restore <ファイル名>` - ConoHa自動バックアップから復元（確認あり）
	- 復元前にサーバーが起動中の場合: 停止 -> 復元 -> 起動
	- 復元前にサーバーが停止中の場合: 復元のみ

### サーバー制御
- `/server_start` - マイクラサーバーを起動
- `/server_stop` - マイクラサーバーを停止
- `/server_restart` - マイクラサーバーを再起動

## セキュリティ機能

- **チャンネル制限**: 指定されたチャンネルでのみコマンド実行可能
- **管理者権限**: サーバー管理者権限を持つユーザーのみ実行可能
- **例外**: `/whitelist_apply` は誰でも申請可能で、許可ボタンのみ管理者実行
- **バックアップ復元確認**: 危険な復元操作前にユーザー確認を要求

## 環境変数設定

`.env`ファイルに以下の環境変数を設定してください：

```env
# Discord Bot設定
OTAMARBOT_DISCORD_TOKEN=your_discord_bot_token
OTAMARBOT_CHANNEL_IDS=[123456789012345678,987654321098765432]  # 全てのコマンドで許可されるチャンネル
# もしくは OTAMARBOT_CHANNEL_IDS=123456789012345678,987654321098765432
OTAMARBOT_USER_CHANNEL_IDS=[123456789012345678]  # /slot が許可されるチャンネル
# もしくは OTAMARBOT_USER_CHANNEL_IDS=123456789012345678
OTAMARBOT_MC_CHANNEL_IDS=[987654321098765432]  # /whitelist 系コマンドが許可されるチャンネル
# もしくは OTAMARBOT_MC_CHANNEL_IDS=987654321098765432
OTAMARBOT_SLOT_MENTION_USER_ID=123456789012345678  # /slot 当たり時にメンションするユーザーID
OTAMARBOT_SLOT_DAILY_USAGE_FILE=slot_daily_usage.json # /slot の日次利用記録ファイル

# RCON接続設定（Minecraftサーバー）
OTAMARBOT_RCON_HOST=your_server_ip
OTAMARBOT_RCON_PORT=25575
OTAMARBOT_RCON_PASSWORD=your_rcon_password

# SSH接続設定（ConoHa Gameサーバー）
OTAMARBOT_SSH_HOST=your_ssh_host
OTAMARBOT_SSH_PORT=2222
OTAMARBOT_SSH_USER=your_ssh_username
OTAMARBOT_SSH_KEY=/path/to/private/key  # SSH秘密鍵ファイルパス（パスワード認証の場合は不要）
OTAMARBOT_SSH_PASS=your_ssh_password   # SSHパスワード（鍵認証の場合は不要）

# ConoHa Game上の実際の配置に合わせて設定
OTAMARBOT_SSH_BASE_DIR=/home/your-user/your-minecraft-dir
OTAMARBOT_CONOHA_AUTO_BACKUP_DIR=/opt/minecraft-manager/backup/<UUID>/auto
OTAMARBOT_MC_SERVER_WORKDIR=/opt/minecraft_server
OTAMARBOT_MC_SERVER_JAR_PATH=/opt/minecraft_server/minecraft_server.26.1.1.jar
OTAMARBOT_MC_SYSTEMD_SERVICE=minecraft-server.service
OTAMARBOT_WHITELIST_ARCHIVE_FILE=/opt/minecraft_server/whitelist_archive.json
OTAMARBOT_WHITELIST_RESET_FILE=whitelist_b.json

```

## Railwayデプロイ

1. このリポジトリをGitHubにプッシュ
2. Railway.appでアカウント作成
3. 「New Project」→「Deploy from GitHub repo」
4. このリポジトリを選択
5. 環境変数を設定（上記参照）
6. 自動デプロイ完了

## ローカル開発

```bash
# 依存関係のインストール
pip install -r requirements.txt

# Botの実行
python otamarBot.py
```

## 必要ファイル

- `otamarBot.py` - メインのBotプログラム
- `requirements.txt` - Python依存パッケージ
- `.env` - 環境変数設定ファイル
- `whitelist_b.json` - ホワイトリストリセット用JSONファイル（オプション）

## ConoHa Game設定

ConoHa自動バックアップの保管先を `OTAMARBOT_CONOHA_AUTO_BACKUP_DIR` に設定してください。
例: `/opt/minecraft-manager/backup/<UUID>/auto`

## 注意事項

- バックアップ復元は現在のワールドデータを上書きします
- サーバー制御コマンドはConoHa Gameのコントロールパネルでも確認してください
- SSH接続には鍵認証を推奨します
- 定期的なバックアップを推奨します
- Minecraftのプレイヤー名表示は大文字/小文字が入力時と異なる見た目になる場合があります（サーバー応答側の表記による）。通常は同一プレイヤーとして扱われます
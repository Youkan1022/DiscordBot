import json
import os

from dotenv import load_dotenv

load_dotenv()


REMOTE_BASE_DIR = os.getenv('OTAMARBOT_SSH_BASE_DIR') or '/home/minecraft'


def _remote_path(env_name: str, default_name: str) -> str:
	return os.getenv(f'OTAMARBOT_{env_name}', f'{REMOTE_BASE_DIR}/{default_name}')

TOKEN = os.getenv('OTAMARBOT_DISCORD_TOKEN')

RCON_HOST = os.getenv('OTAMARBOT_RCON_HOST')
RCON_PORT = int(os.getenv('OTAMARBOT_RCON_PORT', 25575))
RCON_PASSWORD = os.getenv('OTAMARBOT_RCON_PASSWORD')

SSH_HOST = os.getenv('OTAMARBOT_SSH_HOST')
SSH_PORT = int(os.getenv('OTAMARBOT_SSH_PORT', 22))
SSH_USER = os.getenv('OTAMARBOT_SSH_USER')
SSH_KEY = os.getenv('OTAMARBOT_SSH_KEY')
SSH_PASS = os.getenv('OTAMARBOT_SSH_PASS')

CONOHA_AUTO_BACKUP_DIR = os.getenv('OTAMARBOT_CONOHA_AUTO_BACKUP_DIR', '/opt/minecraft-manager/backup/ebbd35dc-d281-4629-8311-9388072fbe87/auto')
MC_SERVER_WORKDIR = os.getenv('OTAMARBOT_MC_SERVER_WORKDIR', '/opt/minecraft_server')
MC_SERVER_JAR_PATH = os.getenv('OTAMARBOT_MC_SERVER_JAR_PATH', f'{MC_SERVER_WORKDIR}/minecraft_server.26.1.1.jar')
MC_SYSTEMD_SERVICE = os.getenv('OTAMARBOT_MC_SYSTEMD_SERVICE', 'minecraft-server.service')
WHITELIST_ARCHIVE_FILE = os.getenv('OTAMARBOT_WHITELIST_ARCHIVE_FILE', f'{MC_SERVER_WORKDIR}/whitelist_archive.json')

def _parse_channel_ids(env_key: str) -> tuple[int, ...]:
	raw_ids = (os.getenv(env_key) or '').strip()
	if raw_ids:
		# Accept JSON array style: [123, 456]
		try:
			parsed = json.loads(raw_ids)
			if isinstance(parsed, list):
				ids = tuple(int(x) for x in parsed)
				if ids:
					return ids
		except Exception:
			pass

		# Accept comma separated style: 123,456
		ids = tuple(int(x.strip()) for x in raw_ids.split(',') if x.strip())
		if ids:
			return ids

	# 未設定時はチャンネル制限なしとして扱う。
	return tuple()


def _parse_allowed_channel_ids() -> tuple[int, ...]:
	"""OTAMARBOT_CHANNEL_IDS（全コマンド対応）を解析する。後方互換性のためOTAMARBOT_CHANNEL_IDも確認。"""
	raw_ids = (os.getenv('OTAMARBOT_CHANNEL_IDS') or '').strip()
	if not raw_ids:
		# 後方互換: 単数キーのみ設定されている既存環境を許容する。
		raw_ids = (os.getenv('OTAMARBOT_CHANNEL_ID') or '').strip()
	return _parse_channel_ids('OTAMARBOT_CHANNEL_IDS') if not raw_ids else _parse_channel_ids('OTAMARBOT_CHANNEL_IDS')


# チャンネルID設定（用途別）
CHANNEL_IDS = _parse_channel_ids('OTAMARBOT_CHANNEL_IDS')
USER_CHANNEL_IDS = _parse_channel_ids('OTAMARBOT_USER_CHANNEL_IDS')
MC_CHANNEL_IDS = _parse_channel_ids('OTAMARBOT_MC_CHANNEL_IDS')

# 統合されたチャンネルセット（各機能で使用）
# slot: OTAMARBOT_USER_CHANNEL_IDS も含む
USER_ALLOWED_CHANNEL_IDS = tuple(set(USER_CHANNEL_IDS) | set(CHANNEL_IDS))
# ホワイトリスト関連: OTAMARBOT_MC_CHANNEL_IDS も含む
MC_ALLOWED_CHANNEL_IDS = tuple(set(MC_CHANNEL_IDS) | set(CHANNEL_IDS))
# その他（デフォルト）: OTAMARBOT_CHANNEL_IDS のみ
ALLOWED_CHANNEL_IDS = CHANNEL_IDS
WHITELIST_RESET_FILE = os.getenv('OTAMARBOT_WHITELIST_RESET_FILE', 'whitelist_b.json')

_slot_mention_user_id_raw = (os.getenv('OTAMARBOT_SLOT_MENTION_USER_ID') or '').strip()
SLOT_MENTION_USER_ID = int(_slot_mention_user_id_raw) if _slot_mention_user_id_raw.isdigit() else None
SLOT_DAILY_USAGE_FILE = os.getenv('OTAMARBOT_SLOT_DAILY_USAGE_FILE', 'slot_daily_usage.json')
DIGIT_EMOJI_IDS = [1544655317294514207,1544655339088248832,1544656845212487813,1544655314400579664,1544655369903677490,1544655345203417128,1544655328283594814,1544655273111855154,1544656833308786738]
SLOT_DISPLAY_MODE = 'guild'  # 'guild' or 'dm' or 'unicode'
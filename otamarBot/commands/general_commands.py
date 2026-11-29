import hashlib
import json
import logging
import os
import random
import io
import asyncio
from datetime import datetime, timedelta, timezone
from threading import Lock
import urllib.request

import discord
from discord.utils import get
import core.settings as settings
# paramiko and MCRcon are not used in this module; leave imports to modules that need them

from core.guards import ensure_command_access, is_allowed_channel
from core.settings import (
    ALLOWED_CHANNEL_IDS,
    MC_ALLOWED_CHANNEL_IDS,
    RCON_HOST,
    RCON_PASSWORD,
    RCON_PORT,
    USER_ALLOWED_CHANNEL_IDS,
    SLOT_DAILY_USAGE_FILE,
    SLOT_MENTION_USER_ID,
    SSH_HOST,
    SSH_KEY,
    SSH_PASS,
    SSH_PORT,
    SSH_USER,
)
from services.ssh_service import check_tcp_port, connect_ssh_client, run_ssh_command

try:
    from PIL import Image
    PIL_AVAILABLE = True
except Exception:
    PIL_AVAILABLE = False


logger = logging.getLogger(__name__)
SLOT_USAGE_LOCK = Lock()


def resolve_setsumei_image_path() -> str:
    # commands/ 配下からプロジェクトルートへ戻って画像パスを解決する。
    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(current_dir)
    return os.path.join(project_root, 'setsumeiyou.png')


def resolve_slot_usage_file_path() -> str:
    if os.path.isabs(SLOT_DAILY_USAGE_FILE):
        return SLOT_DAILY_USAGE_FILE
    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(current_dir)
    return os.path.join(project_root, SLOT_DAILY_USAGE_FILE)


def current_jst_date() -> str:
    jst = timezone(timedelta(hours=9))
    return datetime.now(jst).strftime('%Y-%m-%d')


def load_slot_usage() -> dict[str, str]:
    path = resolve_slot_usage_file_path()
    if not os.path.exists(path):
        return {}

    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {}

    if not isinstance(data, dict):
        return {}

    # JSON汚染に備えて文字列キー・値のみを採用する。
    return {str(k): str(v) for k, v in data.items()}


def save_slot_usage(data: dict[str, str]) -> None:
    path = resolve_slot_usage_file_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

# 画像キャッシュ（読み込みとリサイズ結果を保持して高速化する）
SLOT_IMAGE_ORIG: dict[int, 'Image'] = {}
SLOT_IMAGE_RESIZED: dict[int, dict[int, 'Image']] = {}


def resolve_slot_image_asset_path(idx: int) -> str:
    """プロジェクトルートの `image/{idx}.png` への絶対パスを返す。"""
    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(current_dir)
    return os.path.join(project_root, 'image', f'{idx}.png')


def create_slot_composite_image(grid_nums: list[list[int]], max_cell: int = 32) -> bytes:
    """grid_nums (3x3 int grid 1..9) を受け取り合成画像のPNGバイトを返す。
    Pillow が利用できない場合は FileNotFoundError を投げる。
    内部で画像をキャッシュし、同じ `max_cell` を再利用することで高速化します。
    """
    if not PIL_AVAILABLE:
        raise FileNotFoundError('Pillow not available')

    # 元画像をロードしてキャッシュ
    for i in range(1, 10):
        if i not in SLOT_IMAGE_ORIG:
            path = resolve_slot_image_asset_path(i)
            if not os.path.exists(path):
                raise FileNotFoundError(f'image asset not found: {path}')
            SLOT_IMAGE_ORIG[i] = Image.open(path).convert('RGBA')

    # 指定サイズ向けにリサイズキャッシュを用意
    resized_map = SLOT_IMAGE_RESIZED.get(max_cell)
    if resized_map is None:
        # 元画像からセルサイズを決める（最初の画像基準）
        orig_w, orig_h = next(iter(SLOT_IMAGE_ORIG.values())).size
        cell_w, cell_h = orig_w, orig_h
        if orig_w > max_cell or orig_h > max_cell:
            ratio = min(max_cell / orig_w, max_cell / orig_h)
            cell_w = max(1, int(orig_w * ratio))
            cell_h = max(1, int(orig_h * ratio))
        resample = getattr(Image, 'LANCZOS', Image.BICUBIC)
        resized_map = {}
        for idx, img in SLOT_IMAGE_ORIG.items():
            # 既に同サイズならそのまま使う
            if img.size == (cell_w, cell_h):
                resized_map[idx] = img
            else:
                resized_map[idx] = img.resize((cell_w, cell_h), resample)
        SLOT_IMAGE_RESIZED[max_cell] = resized_map
    else:
        # 既にキャッシュがある
        pass

    # 合成
    sample = next(iter(resized_map.values()))
    cell_w, cell_h = sample.size
    out_img = Image.new('RGBA', (cell_w * 3, cell_h * 3), (255, 255, 255, 0))
    for r in range(3):
        for c in range(3):
            n = grid_nums[r][c]
            img = resized_map.get(n)
            if img is None:
                img = resized_map.get(1)
            out_img.paste(img, (c * cell_w, r * cell_h), img)

    bio = io.BytesIO()
    out_img.save(bio, format='PNG')
    bio.seek(0)
    return bio.read()


def register_general_commands(client):
    # インフラ依存のない軽量な汎用コマンド群。

    def _get_digit_emojis_from_guild(guild: discord.Guild) -> list[str]:
        unicode_digits = ['1️⃣', '2️⃣', '3️⃣', '4️⃣', '5️⃣', '6️⃣', '7️⃣', '8️⃣', '9️⃣']
        # 設定で明示された絵文字IDを使う（順序は設定順）。未設定ならギルド内の絵文字を探索してUnicodeにフォールバック。
        ids = getattr(settings, 'DIGIT_EMOJI_IDS', None)
        emojis: list[str] = []
        if ids:
            # 設定がカンマ区切り文字列でも配列でも受け付ける
            if isinstance(ids, str):
                ids_list = [s.strip() for s in ids.split(',') if s.strip()]
            else:
                ids_list = list(ids)
            # IDsの数が9未満でも対応する位置はUnicodeにフォールバック
            for idx in range(9):
                try:
                    raw = ids_list[idx]
                except IndexError:
                    emojis.append(unicode_digits[idx])
                    continue
                try:
                    eid = int(raw)
                except Exception:
                    emojis.append(unicode_digits[idx])
                    continue
                found = get(guild.emojis, id=eid) if guild else None
                if found:
                    # 明示的なフォーマットで絵文字文字列を作る（アニメ絵文字は<a:...>）
                    if getattr(found, 'animated', False):
                        emojis.append(f"<a:{found.name}:{found.id}>")
                    else:
                        emojis.append(f"<:{found.name}:{found.id}>")
                else:
                    emojis.append(unicode_digits[idx])
            return emojis

        # 設定が無ければギルド内で名前候補を探す（従来の互換性）
        if not guild:
            return unicode_digits
        for i in range(1, 10):
            candidates = [str(i), f'num{i}', f'digit{i}']
            found = None
            for name in candidates:
                found = get(guild.emojis, name=name)
                if found:
                    break
            if found:
                if getattr(found, 'animated', False):
                    emojis.append(f"<a:{found.name}:{found.id}>")
                else:
                    emojis.append(f"<:{found.name}:{found.id}>")
            else:
                emojis.append(unicode_digits[i - 1])
        return emojis

    def _compute_hit_lines(grid: list[list]) -> list[str]:
        """3x3 のグリッド（要素は比較可能）を受け取り、成立ラインの説明を返す。"""
        hit_lines: list[str] = []
        for row_index in range(3):
            if grid[row_index][0] == grid[row_index][1] == grid[row_index][2]:
                hit_lines.append(f'横{row_index + 1}')
        if grid[0][0] == grid[1][1] == grid[2][2]:
            hit_lines.append('斜め(左上→右下)')
        if grid[0][2] == grid[1][1] == grid[2][0]:
            hit_lines.append('斜め(右上→左下)')
        return hit_lines

    # --- slot display mode handlers -------------------------------------------------
    async def run_slot_image(interaction: discord.Interaction, guild: discord.Guild) -> bool:
        """画像合成モード: 合成成功なら画像を送信して True を返す。失敗時は False を返してフォールバックを許す。"""
        try:
            grid_nums = [[random.randint(1, 9) for _ in range(3)] for _ in range(3)]
            # 重いPillow処理はスレッドで実行してイベントループをブロックしない
            image_bytes = await asyncio.to_thread(
                create_slot_composite_image, grid_nums, getattr(settings, 'SLOT_IMAGE_MAX_CELL', 96)
            )

            # 当たり判定
            hit_lines = _compute_hit_lines(grid_nums)
            is_jackpot = len(hit_lines) > 0
            if is_jackpot:
                lines = ['🎰', 'ｷﾀ━(ﾟ∀ﾟ)━!!!', 'あたりやでっ！🎉', f'成立ライン: {", ".join(hit_lines)}']
                if SLOT_MENTION_USER_ID:
                    lines.append(f'<@{SLOT_MENTION_USER_ID}>')
                else:
                    lines.append('当たり通知先が未設定です（OTAMARBOT_SLOT_MENTION_USER_ID）。')
                content = '\n'.join(lines)
            else:
                content = '🎰\nハズレやで...\nまたチャレンジしてなっ🐸🎵'

            fp = io.BytesIO(image_bytes)
            fp.seek(0)
            discord_file = discord.File(fp, filename='slot.png')
            if interaction.response.is_done():
                await interaction.followup.send(content, file=discord_file)
            else:
                await interaction.response.send_message(content, file=discord_file)
            return True
        except Exception:
            logger.exception('run_slot_image failed')
            return False


    async def run_slot_custom(interaction: discord.Interaction, guild: discord.Guild) -> bool:
        """カスタム絵文字モード: ギルド内カスタム絵文字や設定IDを使って送信する。常に True を返す。"""
        try:
            digit_emojis = _get_digit_emojis_from_guild(guild)
            grid = [[random.choice(digit_emojis) for _ in range(3)] for _ in range(3)]

            hit_lines = _compute_hit_lines(grid)

            board = '\n'.join(' '.join(row) for row in grid)
            if len(hit_lines) > 0:
                lines = [f'🎰\n{board}', 'ｷﾀ━(ﾟ∀ﾟ)━!!!', 'あたりやでっ！🎉', f'成立ライン: {", ".join(hit_lines)}']
                if SLOT_MENTION_USER_ID:
                    lines.append(f'<@{SLOT_MENTION_USER_ID}>')
                else:
                    lines.append('当たり通知先が未設定です（OTAMARBOT_SLOT_MENTION_USER_ID）。')
                await interaction.response.send_message('\n'.join(lines))
            else:
                await interaction.response.send_message(f'🎰\n{board}\nハズレやで...\nまたチャレンジしてなっ🐸🎵')
            return True
        except Exception:
            logger.exception('run_slot_custom failed')
            return False


    async def run_slot_unicode(interaction: discord.Interaction) -> bool:
        """ユニコード絵文字モード: 常にユニコードで表示する。常に True を返す。"""
        try:
            unicode_digits = ['1️⃣', '2️⃣', '3️⃣', '4️⃣', '5️⃣', '6️⃣', '7️⃣', '8️⃣', '9️⃣']
            grid = [[random.choice(unicode_digits) for _ in range(3)] for _ in range(3)]

            hit_lines = _compute_hit_lines(grid)

            board = '\n'.join(' '.join(row) for row in grid)
            if len(hit_lines) > 0:
                lines = [f'🎰\n{board}', 'ｷﾀ━(ﾟ∀ﾟ)━!!!', 'あたりやでっ！🎉', f'成立ライン: {", ".join(hit_lines)}']
                if SLOT_MENTION_USER_ID:
                    lines.append(f'<@{SLOT_MENTION_USER_ID}>')
                else:
                    lines.append('当たり通知先が未設定です（OTAMARBOT_SLOT_MENTION_USER_ID）。')
                await interaction.response.send_message('\n'.join(lines))
            else:
                await interaction.response.send_message(f'🎰\n{board}\nハズレやで...\nまたチャレンジしてなっ🐸🎵')
            return True
        except Exception:
            logger.exception('run_slot_unicode failed')
            return False

    @client.tree.command(name='slot', description='あたりを引くとぴょこち🐸からお祝いがあるで🎵')
    async def slot(interaction: discord.Interaction):
        try:
            if not is_allowed_channel(interaction, USER_ALLOWED_CHANNEL_IDS):
                await interaction.response.send_message('このチャンネルでは実行できません。', ephemeral=True)
                return

            permissions = getattr(interaction.user, 'guild_permissions', None)
            is_admin = bool(permissions and permissions.administrator)

            if not is_admin:
                user_id = str(interaction.user.id)
                today = current_jst_date()
                with SLOT_USAGE_LOCK:
                    usage = load_slot_usage()
                    if usage.get(user_id) == today:
                        await interaction.response.send_message(
                            'slotは1日1回までです。明日また挑戦してな🐸',
                            ephemeral=True,
                        )
                        return
                    usage[user_id] = today
                    save_slot_usage(usage)

            # 元のUnicode絵文字（将来戻す可能性があるためコメントアウト）
            # digit_emojis = ['1️⃣', '2️⃣', '3️⃣', '4️⃣', '5️⃣', '6️⃣', '7️⃣', '8️⃣', '9️⃣']

            # 表示モード制御: settings.SLOT_DISPLAY_MODE を参照します。
            # 値:
            #  - 'image'  : 画像合成のみ試み、失敗したらカスタム->ユニコードへフォールバック
            #  - 'custom' : カスタム絵文字 (DIGIT_EMOJI_IDS / ギルド内絵文字) を優先
            #  - 'unicode': 常にユニコード絵文字を使用
            #  - 'auto'   : image -> custom -> unicode の順で試す（デフォルト）
            display_mode = getattr(settings, 'SLOT_DISPLAY_MODE', 'auto')
            display_mode = (display_mode or 'auto').lower()

            guild = interaction.guild if hasattr(interaction, 'guild') else None

            # それぞれのモード用ヘルパを呼び出す
            if display_mode in ('auto', 'image') and PIL_AVAILABLE:
                handled = await run_slot_image(interaction, guild)
                if handled:
                    return

            if display_mode == 'image':
                # 画像限定モードでここまで来たら失敗扱い（フォールバックしない）
                return

            if display_mode == 'unicode':
                await run_slot_unicode(interaction)
                return

            if display_mode == 'custom':
                handled = await run_slot_custom(interaction, guild)
                if handled:
                    return
                # フォールバックでユニコードへ
                await run_slot_unicode(interaction)
                return

            # display_mode == 'auto' の場合: 画像→カスタム→ユニコード
            handled = await run_slot_custom(interaction, guild)
            if handled:
                return
            await run_slot_unicode(interaction)
            return
            
        except Exception:
            logger.exception('slot command failed: user_id=%s channel_id=%s', getattr(interaction.user, 'id', None), getattr(interaction.channel, 'id', None))
            raise

    @client.tree.command(name='setsumei', description='説明用画像を送信')
    async def setsumei(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, MC_ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        image_path = resolve_setsumei_image_path()
        if not os.path.exists(image_path):
            await interaction.followup.send(f'画像ファイルが見つかりません: {image_path}')
            return

        try:
            message = '①参加用チャネポを使う\n②Minecraft Launcherの右下に書いてあるアカウント名をコピーする\n③コピーしたアカウント名を使ってオタマーbotを操作する(/whitelist_apply <アカウント名>)\n④わからなかったようかんDに聞いてな🐸'
            await interaction.followup.send(content=message, file=discord.File(image_path))
        except Exception as e:
            await interaction.followup.send(f'画像送信エラー: {e}')
    

    # インフラの疎通確認・接続診断を総合的に行うコマンド。
    @client.tree.command(name='infocheck', description='インフラの総合ヘルスチェック')
    async def infocheck(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        lines: list[str] = []

        # === 送信元IP確認 ===
        lines.append('📡 **送信元IP確認**')
        try:
            with urllib.request.urlopen('https://ifconfig.me/ip', timeout=5) as resp:
                outbound_ip = resp.read().decode().strip()
            lines.append(f'✓ 送信元IP: {outbound_ip}')
        except Exception as e:
            lines.append(f'✗ 送信元IP取得失敗: {e}')

        # === RCON設定確認 ===
        lines.append('\n🔧 **RCON設定確認**')
        if RCON_HOST and RCON_PORT:
            lines.append(f'✓ ホスト: {RCON_HOST}:{RCON_PORT}')
            if RCON_PASSWORD:
                pw_hash = hashlib.sha256(RCON_PASSWORD.encode('utf-8')).hexdigest()[:12]
                lines.append(f'✓ パスワード: {len(RCON_PASSWORD)}文字 (SHA256先頭: {pw_hash})')
            else:
                lines.append('⚠ パスワード: 未設定')
        else:
            lines.append('✗ RCON設定: 不足')

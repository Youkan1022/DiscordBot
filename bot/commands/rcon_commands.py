import asyncio
import hashlib
import json
import os
import re
import shlex

import discord
from discord import app_commands
from mcrcon import MCRcon

from core.guards import ensure_command_access, is_allowed_channel
from core.settings import (
    ALLOWED_CHANNEL_IDS,
    RCON_HOST,
    RCON_PASSWORD,
    RCON_PORT,
    MC_ALLOWED_CHANNEL_IDS,
    WHITELIST_ARCHIVE_FILE,
    WHITELIST_RESET_FILE,
)
from services.ssh_service import run_ssh_command_with_new_client


def resolve_whitelist_file_path() -> str:
    # 実行環境のカレントディレクトリ差異を吸収してJSONパスを解決する。
    if os.path.isabs(WHITELIST_RESET_FILE):
        return WHITELIST_RESET_FILE
    base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(base_dir), WHITELIST_RESET_FILE)


def parse_whitelist_players(data) -> list[str]:
    # 文字列配列/辞書配列の両形式に対応してプレイヤー名を抽出する。
    players: list[str] = []
    if not isinstance(data, list):
        return players

    for entry in data:
        if isinstance(entry, str):
            name = entry.strip()
            if name:
                players.append(name)
            continue

        if isinstance(entry, dict):
            name = entry.get('name') or entry.get('player') or entry.get('username')
            if isinstance(name, str) and name.strip():
                players.append(name.strip())

    return list(dict.fromkeys(players))


def parse_current_whitelist_from_rcon(response: str) -> list[str]:
    # `whitelist list` のテキスト応答から名前部分だけを安全に抽出する。
    if not response:
        return []

    text = response.strip()
    if ':' not in text:
        return []

    names_part = text.split(':', 1)[1].strip()
    if not names_part:
        return []

    names: list[str] = []
    for raw in names_part.split(','):
        name = re.sub(r'[^0-9A-Za-z_\\-]', '', raw.strip())
        if name:
            names.append(name)

    return list(dict.fromkeys(names))


def is_valid_player_name(player: str) -> bool:
    return bool(re.fullmatch(r'[0-9A-Za-z_]{3,16}', player))


def append_whitelist_archive_player(player: str) -> tuple[bool, str]:
    # ConoHa上の whitelist_archive.json に重複なしで名前を保存する。
    script = (
        'python3 - <<\'PY\'\n'
        'import json\n'
        'from pathlib import Path\n'
        f'player = {player!r}\n'
        f'archive_path = Path({WHITELIST_ARCHIVE_FILE!r})\n'
        'archive_path.parent.mkdir(parents=True, exist_ok=True)\n'
        'if archive_path.exists():\n'
        '    data = json.loads(archive_path.read_text(encoding="utf-8"))\n'
        'else:\n'
        '    data = []\n'
        'if not isinstance(data, list):\n'
        '    data = []\n'
        'if player not in data:\n'
        '    data.append(player)\n'
        '    archive_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")\n'
        '    print("ARCHIVE_ADDED")\n'
        'else:\n'
        '    print("ARCHIVE_EXISTS")\n'
        'PY'
    )
    cmd = 'bash -lc ' + shlex.quote(script)
    out, err = run_ssh_command_with_new_client(cmd, connect_timeout=20, exec_timeout=20)
    if err:
        return False, f'archive更新失敗: {err}'
    if 'ARCHIVE_ADDED' in out:
        return True, 'added'
    if 'ARCHIVE_EXISTS' in out:
        return True, 'exists'
    return False, f'archive更新失敗: {out or "応答なし"}'


def load_whitelist_archive_players() -> tuple[bool, list[str], str]:
    # ConoHa上の whitelist_archive.json からプレイヤー名一覧を取得する。
    script = (
        'python3 - <<\'PY\'\n'
        'import json\n'
        'from pathlib import Path\n'
        f'archive_path = Path({WHITELIST_ARCHIVE_FILE!r})\n'
        'if not archive_path.exists():\n'
        '    print("ARCHIVE_MISSING")\n'
        '    raise SystemExit(0)\n'
        'data = json.loads(archive_path.read_text(encoding="utf-8"))\n'
        'if not isinstance(data, list):\n'
        '    print("ARCHIVE_INVALID")\n'
        '    raise SystemExit(0)\n'
        'players = [str(x).strip() for x in data if str(x).strip()]\n'
        'print(json.dumps(list(dict.fromkeys(players)), ensure_ascii=False))\n'
        'PY'
    )
    cmd = 'bash -lc ' + shlex.quote(script)
    out, err = run_ssh_command_with_new_client(cmd, connect_timeout=20, exec_timeout=20)
    if err:
        return False, [], f'archive読み込み失敗: {err}'

    text = (out or '').strip()
    if text == 'ARCHIVE_MISSING':
        return True, [], 'missing'
    if text == 'ARCHIVE_INVALID':
        return False, [], 'archive読み込み失敗: JSON形式が不正です'

    try:
        data = json.loads(text)
    except Exception:
        return False, [], f'archive読み込み失敗: 想定外の応答です ({text or "応答なし"})'
    if not isinstance(data, list):
        return False, [], 'archive読み込み失敗: JSON配列ではありません'
    return True, [str(x) for x in data], 'ok'


class WhitelistApplyApprovalView(discord.ui.View):
    def __init__(self, player: str, requester: discord.abc.User):
        super().__init__(timeout=900)
        self.player = player
        self.requester = requester
        self.message: discord.Message | None = None
        self.completed = False

    async def on_timeout(self):
        if self.completed:
            return

        for item in self.children:
            item.disabled = True

        if self.message is not None:
            await self.message.edit(
                content=(
                    f'ホワイトリスト追加申請はタイムアウトしました。\n'
                    f'プレイヤー名: `{self.player}`\n'
                    f'申請者: {self.requester.mention}'
                ),
                view=self,
            )

    def _build_approved_message(self, approver_mention: str, archive_note: str = '') -> str:
        return (
            f'ホワイトリストに追加しました: {self.player}\n'
            f'申請者: {self.requester.mention}\n'
            f'承認者: {approver_mention}'
            f'{archive_note}'
        )

    async def _append_archive_and_refresh_message(self, approver_mention: str):
        archive_ok, archive_state = await asyncio.to_thread(append_whitelist_archive_player, self.player)

        archive_note = ''
        if archive_ok and archive_state == 'added':
            archive_note = '\narchiveに追記しました。'
        elif archive_ok and archive_state == 'exists':
            archive_note = '\narchiveには既に登録済みです。'
        else:
            archive_note = f'\n警告: {archive_state}'

        if self.message is not None:
            try:
                await self.message.edit(
                    content=self._build_approved_message(approver_mention, archive_note),
                    view=self,
                )
            except Exception:
                # ここで失敗しても whitelist 追加自体は完了しているため握りつぶす。
                pass

    @discord.ui.button(label='許可', style=discord.ButtonStyle.success)
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        permissions = getattr(interaction.user, 'guild_permissions', None)
        if permissions is None or not permissions.administrator:
            await interaction.response.send_message('このボタンは管理者のみ実行できます。', ephemeral=True)
            return

        if self.completed:
            await interaction.response.send_message('この申請は既に処理済みです。', ephemeral=True)
            return

        try:
            # RCON + SSH処理が3秒を超える可能性があるため、先にACKして期限切れを防ぐ。
            await interaction.response.defer(thinking=False)

            with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=5) as mcr:
                mcr.command(f'whitelist add {self.player}')

            self.completed = True
            for item in self.children:
                item.disabled = True

            await interaction.edit_original_response(
                content=self._build_approved_message(interaction.user.mention, '\narchiveを更新中...'),
                view=self,
            )
            asyncio.create_task(self._append_archive_and_refresh_message(interaction.user.mention))
        except Exception as e:
            if interaction.response.is_done():
                await interaction.followup.send(f'ホワイトリスト追加エラー: {e}', ephemeral=True)
            else:
                await interaction.response.send_message(f'ホワイトリスト追加エラー: {e}', ephemeral=True)


def register_rcon_commands(client):
    # RCON関連の管理コマンド群。
    # 現在のホワイトリスト内容を一覧表示する。
    @client.tree.command(name='whitelist_list', description='ホワイトリストを表示')
    async def whitelist_list(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, MC_ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        try:
            with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=5) as mcr:
                response = mcr.command('whitelist list')
            display = response if len(response) <= 1800 else response[:1800] + '...'
            await interaction.followup.send(f'ホワイトリスト:\n```{display}```')
        except Exception as e:
            await interaction.followup.send(f'エラー: {e}')

    # 履歴用 whitelist_archive.json のプレイヤー一覧を表示する。
    @client.tree.command(name='whitelist_archive', description='ホワイトリスト履歴を表示')
    async def whitelist_archive(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, MC_ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        ok, players, state = load_whitelist_archive_players()
        if not ok:
            await interaction.followup.send(f'エラー: {state}')
            return

        if state == 'missing':
            await interaction.followup.send(
                f'archiveファイルが見つかりません: `{WHITELIST_ARCHIVE_FILE}`\n'
                'まだ一度も履歴が作成されていない可能性があります。'
            )
            return

        if not players:
            await interaction.followup.send('whitelist_archive.json は空です。')
            return

        display = '\n'.join(players)
        if len(display) > 1800:
            display = display[:1800] + '\n...'
        await interaction.followup.send(f'```{display}```')

    # 指定プレイヤーをホワイトリストへ追加する。
    @client.tree.command(name='whitelist', description='ホワイトリストにプレイヤーを追加')
    @app_commands.describe(player='プレイヤー名')
    async def whitelist_add(interaction: discord.Interaction, player: str):
        if not await ensure_command_access(interaction, MC_ALLOWED_CHANNEL_IDS, defer_thinking=False):
            return

        try:
            with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=5) as mcr:
                mcr.command(f'whitelist add {player}')
            archive_ok, archive_state = append_whitelist_archive_player(player)
            if archive_ok and archive_state == 'added':
                archive_note = '\narchiveに追記しました。'
            elif archive_ok and archive_state == 'exists':
                archive_note = '\narchiveには既に登録済みです。'
            else:
                archive_note = f'\n警告: {archive_state}'
            await interaction.followup.send(f'ホワイトリストに追加しました: {player}{archive_note}')
        except Exception as e:
            await interaction.followup.send(f'エラー: {e}')

    # 指定プレイヤーをホワイトリストから除去した。
    @client.tree.command(name='whitelist_remove', description='ホワイトリストからプレイヤーを除去')
    @app_commands.describe(player='プレイヤー名')
    async def whitelist_remove(interaction: discord.Interaction, player: str):
        if not await ensure_command_access(interaction, MC_ALLOWED_CHANNEL_IDS, defer_thinking=False):
            return

        if not is_valid_player_name(player):
            await interaction.followup.send('プレイヤー名の形式が正しくありません。英数字とアンダースコアのみ、3〜16文字で入力してください。')
            return

        try:
            with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=5) as mcr:
                mcr.command(f'whitelist remove {player}')
            await interaction.followup.send(f'ホワイトリストから除去しました: {player}')
        except Exception as e:
            await interaction.followup.send(f'エラー: {e}')

    # プレイヤーからのホワァイトリスト追加申櫋を受け付ける。管理者が承認すると追加される。
    @client.tree.command(name='whitelist_apply', description='ホワァイトリスト追加を申櫋')
    @app_commands.describe(player='プレイヤー名')
    async def whitelist_apply(interaction: discord.Interaction, player: str):
        if not is_allowed_channel(interaction, MC_ALLOWED_CHANNEL_IDS):
            await interaction.response.send_message('このチャンネルでは実行できません。', ephemeral=True)
            return

        if not is_valid_player_name(player):
            await interaction.response.send_message(
                'プレイヤー名の形式が正しくありません。英数字とアンダースコアのみ、3〜16文字で入力してください。',
                ephemeral=True,
            )
            return

        view = WhitelistApplyApprovalView(player, interaction.user)
        await interaction.response.send_message(
            (
                f'{interaction.user.mention} がホワイトリスト追加を申請しました。\n'
                f'プレイヤー名: `{player}`\n'
                '管理者は下の「許可」ボタンを押してください。'
            ),
            view=view,
        )
        view.message = await interaction.original_response()

    # JSONファイルを元にホワイトリストを再構築した。
    @client.tree.command(name='whitelist_reset', description='ホワァイトリストを初機化')
    async def whitelist_reset(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, MC_ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        try:
            file_path = resolve_whitelist_file_path()
            with open(file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)

            players = parse_whitelist_players(data)
            if not players:
                await interaction.followup.send(f'JSONにプレイヤーが見つかりません: {file_path}')
                return

            with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=5) as mcr:
                list_resp = mcr.command('whitelist list')
                current_players = parse_current_whitelist_from_rcon(list_resp)

                # バージョン差異で `whitelist clear` が使えないため個別削除する。
                removed = 0
                for current in current_players:
                    try:
                        mcr.command(f'whitelist remove {current}')
                        removed += 1
                    except Exception:
                        pass

                added = 0
                failed: list[str] = []
                for player in players:
                    try:
                        mcr.command(f'whitelist add {player}')
                        added += 1
                    except Exception:
                        failed.append(player)

            await interaction.followup.send(
                f'ホワイトリストを再設定しました。読み込み={len(players)} 削除={removed} 追加={added} 失敗={len(failed)}'
            )
        except FileNotFoundError:
            await interaction.followup.send(f'ホワイトリストファイルが見つかりません: {resolve_whitelist_file_path()}')
        except json.JSONDecodeError:
            await interaction.followup.send(f'JSONの形式が不正です: {resolve_whitelist_file_path()}')
        except Exception as e:
            await interaction.followup.send(f'エラー: {e}')

    # 指定プレイヤーをBAN（ブラックリスト追加）する。
    @client.tree.command(name='blacklist', description='プレイヤーをBANする')
    @app_commands.describe(player='プレイヤー名')
    async def blacklist_add(interaction: discord.Interaction, player: str):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        try:
            with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=5) as mcr:
                response = mcr.command(f'ban {player}')
            await interaction.followup.send(f'BANしました: {player}\n```{response}```')
        except Exception as e:
            await interaction.followup.send(f'エラー: {e}')

    # 現在のBANリストを表示する。
    @client.tree.command(name='blacklist_list', description='BANリストを表示')
    async def blacklist_list(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        try:
            with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=5) as mcr:
                response = mcr.command('banlist')
            display = response if len(response) <= 1800 else response[:1800] + '...'
            await interaction.followup.send(f'BANリスト:\n```{display}```')
        except Exception as e:
            await interaction.followup.send(f'エラー: {e}')



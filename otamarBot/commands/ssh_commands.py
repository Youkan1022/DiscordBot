import asyncio
import shlex
import time

import discord
from discord import app_commands
from mcrcon import MCRcon

from core.guards import ensure_command_access
from core.settings import (
    ALLOWED_CHANNEL_IDS,
    CONOHA_AUTO_BACKUP_DIR,
    MC_SERVER_JAR_PATH,
    MC_SERVER_WORKDIR,
    MC_SYSTEMD_SERVICE,
    RCON_HOST,
    RCON_PASSWORD,
    RCON_PORT,
)
from services.ssh_service import (
    run_ssh_command_with_new_client,
)



def build_remote_path_check(path: str, label: str) -> str:
    quoted_path = shlex.quote(path)
    quoted_label = shlex.quote(label)
    return (
        f"if [ -e {quoted_path} ]; then echo __PATH_OK__:{quoted_label}; "
        f"else echo __PATH_MISSING__:{quoted_label}:{quoted_path}; fi"
    )


def verify_remote_path(path: str, label: str) -> str | None:
    out, err = run_ssh_command_with_new_client(build_remote_path_check(path, label), connect_timeout=20, exec_timeout=15)
    if err:
        raise RuntimeError(err)
    if out.startswith('__PATH_OK__'):
        return None
    if out.startswith('__PATH_MISSING__'):
        return f'{label} が見つかりません: {path}'
    return f'{label} の確認に失敗しました: {out or "応答なし"}'


def get_server_process_state() -> tuple[bool, str]:
    script = (
        f'if ps -eo pid,args | grep -F -- {shlex.quote(MC_SERVER_JAR_PATH)} | grep -v grep >/dev/null; '
        'then echo RUNNING; '
        'else echo STOPPED; '
        'fi; '
        + f'(ps -eo pid,args | grep -F -- {shlex.quote(MC_SERVER_JAR_PATH)} | grep -v grep || true) | head -n 5'
    )
    cmd = 'bash -lc ' + shlex.quote(script)
    out, err = run_ssh_command_with_new_client(cmd, connect_timeout=20, exec_timeout=15)
    if err:
        raise RuntimeError(err)

    lines = [line for line in (out or '').splitlines() if line.strip()]
    if not lines:
        return False, '状態不明（応答なし）'

    running = lines[0].strip() == 'RUNNING'
    detail = '\n'.join(lines[1:]) if len(lines) > 1 else '(該当プロセスなし)'
    return running, detail


def start_server_via_ssh() -> str:
    # ConoHa管理画面のトグル状態と整合させるため、systemdサービス起動を使う。
    cmd = (
        'bash -lc '
        + shlex.quote(
            f'sudo systemctl start {shlex.quote(MC_SYSTEMD_SERVICE)}; '
            f'systemctl is-active {shlex.quote(MC_SYSTEMD_SERVICE)} || true'
        )
    )
    out, err = run_ssh_command_with_new_client(cmd, connect_timeout=20, exec_timeout=20)
    if err:
        raise RuntimeError(err)
    return out or '(service state unknown)'


def stop_server_via_rcon() -> str:
    with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=8) as mcr:
        return mcr.command('stop')


def prepare_live_backup_via_rcon() -> tuple[str, str]:
    # 起動中バックアップの整合性を高めるため、自動保存停止とフラッシュ保存を行う。
    with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=8) as mcr:
        save_off = mcr.command('save-off')
        save_all = mcr.command('save-all flush')
    return save_off, save_all


def resume_auto_save_via_rcon() -> str:
    with MCRcon(RCON_HOST, RCON_PASSWORD, port=RCON_PORT, timeout=8) as mcr:
        return mcr.command('save-on')


def create_conoha_backup_via_ssh() -> str:
    source_dir = MC_SERVER_WORKDIR.rstrip('/')
    source_parent = source_dir.rsplit('/', 1)[0] or '/'
    source_name = source_dir.rsplit('/', 1)[-1]

    script = (
        'set -e; '
        + f'mkdir -p {shlex.quote(CONOHA_AUTO_BACKUP_DIR)}; '
        + f'backup_file={shlex.quote(CONOHA_AUTO_BACKUP_DIR)}/auto_$(date +%Y%m%d_%H%M%S).tar.gz; '
        + f'tar -czf "$backup_file" -C {shlex.quote(source_parent)} {shlex.quote(source_name)}; '
        + 'echo "$backup_file"'
    )
    cmd = 'bash -lc ' + shlex.quote(script)
    out, err = run_ssh_command_with_new_client(cmd, connect_timeout=20, exec_timeout=180)
    if err:
        raise RuntimeError(err)
    return (out or '').strip()


def stop_server_service_via_ssh() -> str:
    cmd = (
        'bash -lc '
        + shlex.quote(
            f'sudo systemctl stop {shlex.quote(MC_SYSTEMD_SERVICE)}; '
            f'systemctl is-active {shlex.quote(MC_SYSTEMD_SERVICE)} || true'
        )
    )
    out, err = run_ssh_command_with_new_client(cmd, connect_timeout=20, exec_timeout=20)
    if err:
        raise RuntimeError(err)
    return out or '(service state unknown)'


def get_server_service_state() -> str:
    cmd = 'bash -lc ' + shlex.quote(f'systemctl is-active {shlex.quote(MC_SYSTEMD_SERVICE)} || true')
    out, err = run_ssh_command_with_new_client(cmd, connect_timeout=20, exec_timeout=10)
    if err:
        raise RuntimeError(err)
    return (out or 'unknown').strip()


def wait_for_server_state(should_run: bool, timeout_sec: int = 90, interval_sec: int = 3) -> tuple[bool, str]:
    deadline = time.time() + timeout_sec
    last_running = False
    last_detail = '状態未取得'

    while time.time() < deadline:
        last_running, last_detail = get_server_process_state()
        if last_running == should_run:
            return last_running, last_detail
        time.sleep(interval_sec)

    return last_running, last_detail


def register_ssh_commands(client):
    # バックアップ・サーバー制御コマンド群。

    @client.tree.command(name='backup', description='バックアップを作成')
    async def backup(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        if not CONOHA_AUTO_BACKUP_DIR:
            await interaction.followup.send('OTAMARBOT_CONOHA_AUTO_BACKUP_DIR が設定されていません。')
            return

        running = False
        save_off_response = ''
        save_all_response = ''

        try:
            running, _ = await asyncio.to_thread(get_server_process_state)
            if running:
                try:
                    # mcrconはシグナル処理を使うため、メインスレッドで実行する。
                    save_off_response, save_all_response = prepare_live_backup_via_rcon()
                except Exception as e:
                    await interaction.followup.send(
                        '起動中バックアップの事前処理（save-off/save-all flush）に失敗したため中止しました。\n'
                        f'エラー: {e}'
                    )
                    return

            backup_file = await asyncio.to_thread(create_conoha_backup_via_ssh)
            lines = ['バックアップを作成しました。']
            # if backup_file:
            #     lines.append(f'ファイル: {backup_file}')
            # if running:
            #     lines.append(f'RCON応答(save-off)={save_off_response or "(出力なし)"}')
            #     lines.append(f'RCON応答(save-all flush)={save_all_response or "(出力なし)"}')
            await interaction.followup.send('\n'.join(lines))
        except Exception as e:
            await interaction.followup.send(f'バックアップ作成エラー: {e}')
        finally:
            if running:
                try:
                    # mcrconはシグナル処理を使うため、メインスレッドで実行する。
                    resume_auto_save_via_rcon()
                except Exception as e:
                    await interaction.followup.send(
                        '警告: バックアップ後の save-on に失敗しました。\n'
                        f'エラー: {e}\n'
                        'RCONで save-on を手動実行してください。'
                    )

    @client.tree.command(name='backup_list', description='バックアップ一覧を表示')
    async def backup_list(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        if not CONOHA_AUTO_BACKUP_DIR:
            await interaction.followup.send('OTAMARBOT_CONOHA_AUTO_BACKUP_DIR が設定されていません。')
            return

        try:
            missing_message = await asyncio.to_thread(verify_remote_path, CONOHA_AUTO_BACKUP_DIR, '自動バックアップディレクトリ')
            if missing_message:
                await interaction.followup.send(missing_message)
                return

            out, err = await asyncio.to_thread(
                run_ssh_command_with_new_client,
                f'ls -1t {shlex.quote(CONOHA_AUTO_BACKUP_DIR)}/*.tar.gz 2>/dev/null | head -20',
                20,
                20,
            )
            if err:
                await interaction.followup.send(f'一覧の取得に失敗しました: {err}')
                return

            if not out.strip():
                await interaction.followup.send('バックアップファイルが見つかりませんでした。')
                return

            # ファイルパスからファイル名だけ抽出して表示する。
            names = [line.rsplit('/', 1)[-1] for line in out.strip().splitlines() if line.strip()]
            display = '\n'.join(names)
            if len(display) > 1800:
                display = display[:1800] + '\n...'
            await interaction.followup.send(f'自動バックアップ一覧（新しい順）:\n```\n{display}\n```')
        except Exception as e:
            await interaction.followup.send(f'一覧取得エラー: {e}')

    @client.tree.command(name='backup_restore', description='自動バックアップから復元')
    @app_commands.describe(backup_file='バックアップファイル名（例: auto_20260410_030013.tar.gz）')
    async def backup_restore(interaction: discord.Interaction, backup_file: str):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        if not CONOHA_AUTO_BACKUP_DIR:
            await interaction.followup.send('OTAMARBOT_CONOHA_AUTO_BACKUP_DIR が設定されていません。')
            return

        # ファイル名形式（auto_日付.tar.gz）を検証してパストラバーサルを防ぐ。
        import re
        if not re.fullmatch(r'auto_\d{8}_\d{6}\.tar\.gz', backup_file):
            await interaction.followup.send(
                'ファイル名の形式が正しくありません。\n'
                '例: `auto_20260410_030013.tar.gz`'
            )
            return

        full_path = f'{CONOHA_AUTO_BACKUP_DIR}/{backup_file}'

        await interaction.followup.send(
            f'注意⚠️: `{backup_file}` から復元します。\n'
            'この操作は後戻りできません！\n'
            '続行する場合は30秒以内に `yes` と入力してください。'
        )

        def check(message: discord.Message):
            return message.author == interaction.user and message.channel == interaction.channel

        try:
            msg = await client.wait_for('message', check=check, timeout=30.0)
            if msg.content.lower() not in ['yes', 'y', 'はい']:
                await interaction.followup.send('復元をキャンセルしました。')
                return
        except Exception:
            await interaction.followup.send('時間切れのため、復元をキャンセルしました。')
            return

        await interaction.followup.send('復元を開始します...')

        try:
            # --- サーバー停止 ---
            running, _ = await asyncio.to_thread(get_server_process_state)
            if running:
                await interaction.followup.send('サーバーを停止しています...')
                # mcrconはシグナル処理を使うため、メインスレッドで実行する。
                stop_response = stop_server_via_rcon()
                await asyncio.sleep(4)
                await asyncio.to_thread(stop_server_service_via_ssh)
                stopped, _ = await asyncio.to_thread(wait_for_server_state, False, 60, 3)
                if not stopped:
                    await interaction.followup.send('サーバーの停止を確認できませんでした。復元を中止します。')
                    return
                await interaction.followup.send('サーバーを停止しました。')

            # --- 復元 ---
            missing_message = await asyncio.to_thread(verify_remote_path, full_path, 'バックアップファイル')
            if missing_message:
                await interaction.followup.send(missing_message)
                return

            # tar.gz は /opt 直下の minecraft_server ディレクトリを含む前提で展開する。
            source_dir = MC_SERVER_WORKDIR.rstrip('/')
            source_parent = source_dir.rsplit('/', 1)[0] or '/'
            restore_cmd = (
                f'tar -xzf {shlex.quote(full_path)} -C {shlex.quote(source_parent)}'
            )
            out, err = await asyncio.to_thread(
                run_ssh_command_with_new_client,
                restore_cmd,
                20,
                120,
            )
            if err:
                await interaction.followup.send(f'復元に失敗しました: {err}')
                return

            await interaction.followup.send(f'復元が完了しました。ファイル: `{backup_file}`')

            # --- サーバー起動（復元前に起動中だった場合のみ） ---
            if running:
                await interaction.followup.send('サーバーを起動しています...')
                start_result = await asyncio.to_thread(start_server_via_ssh)
                running_after, _ = await asyncio.to_thread(wait_for_server_state, True, 90, 3)
                if running_after:
                    await interaction.followup.send('サーバーを起動しました。')
                else:
                    await interaction.followup.send(
                        '起動コマンドは送信しましたが、起動状態を確認できませんでした。\n'
                        f'応答={start_result}'
                    )
        except Exception as e:
            await interaction.followup.send(f'復元エラー: {e}')

    @client.tree.command(name='server_start', description='マイクラサーバー起動')
    async def server_start(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        try:
            running, detail = await asyncio.to_thread(get_server_process_state)
            if running:
                await interaction.followup.send(
                    'サーバーは既に起動中のため、起動処理を中止しました。\n'
                )
                return

            start_result = await asyncio.to_thread(start_server_via_ssh)
            running_after, detail_after = await asyncio.to_thread(wait_for_server_state, True, 90, 3)
            if running_after:
                await interaction.followup.send(
                    'サーバーを起動しました。\n'
                    f'応答={start_result}\n'
                )
            else:
                await interaction.followup.send(
                    '起動コマンドは送信しましたが、起動状態を確認できませんでした。\n'
                    f'応答={start_result}\n'
                )
        except Exception as e:
            await interaction.followup.send(f'サーバー起動エラー: {e}')

    @client.tree.command(name='server_stop', description='マイクラサーバー停止')
    async def server_stop(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        try:
            running, detail = await asyncio.to_thread(get_server_process_state)
            if not running:
                await interaction.followup.send('サーバーは既に停止中のため、停止処理を中止しました。')
                return

            # mcrconはシグナル処理を使うため、メインスレッドで実行する。
            stop_response = stop_server_via_rcon()
            await asyncio.sleep(4)
            service_state = await asyncio.to_thread(stop_server_service_via_ssh)
            running_after, detail_after = await asyncio.to_thread(wait_for_server_state, False, 60, 3)
            if not running_after:
                await interaction.followup.send(
                    'サーバーを停止しました。\n'
                    f'RCON応答={stop_response or "(出力なし)"}\n'
                    f'応答={service_state}'
                )
            else:
                await interaction.followup.send(
                    'サーバーの停止を試みましたが、停止状態を確認できませんでした。\n'
                    f'RCON応答={stop_response or "(出力なし)"}\n'
                    f'応答={service_state}\n'
                )
        except Exception as e:
            await interaction.followup.send(f'サーバー停止エラー: {e}')

    @client.tree.command(name='server_restart', description='マイクラサーバー再起動')
    async def server_restart(interaction: discord.Interaction):
        if not await ensure_command_access(interaction, ALLOWED_CHANNEL_IDS, defer_thinking=True):
            return

        try:
            running, _ = await asyncio.to_thread(get_server_process_state)

            # 停止中なら起動のみ実施する。
            if not running:
                start_result = await asyncio.to_thread(start_server_via_ssh)
                running_after, detail_after = await asyncio.to_thread(wait_for_server_state, True, 90, 3)
                if running_after:
                    await interaction.followup.send(
                        'サーバーは停止中だったため、起動のみ実施しました。\n'
                        f'応答={start_result}\n'
                    )
                else:
                    await interaction.followup.send(
                        '停止中だったため起動を実施しましたが、起動状態を確認できませんでした。\n'
                        f'応答={start_result}\n'
                    )
                return

            stop_response = stop_server_via_rcon()
            await asyncio.sleep(4)
            service_state = await asyncio.to_thread(stop_server_service_via_ssh)
            current_service_state = await asyncio.to_thread(get_server_service_state)
            if current_service_state not in ('inactive', 'failed'):
                await interaction.followup.send(
                    '再起動を中止しました。停止状態を確認できませんでした。\n'
                    f'RCON応答={stop_response or "(出力なし)"}\n'
                    f'応答={service_state} (現在={current_service_state})'
                )
                return

            start_result = await asyncio.to_thread(start_server_via_ssh)
            running_after, detail_after = await asyncio.to_thread(wait_for_server_state, True, 90, 3)
            if running_after:
                await interaction.followup.send(
                    'サーバーを再起動しました（停止→起動）。\n'
                    f'停止応答={stop_response or "(出力なし)"}\n'
                    f'起動応答={start_result}\n'
                )
            else:
                await interaction.followup.send(
                    '停止後に起動を実施しましたが、起動状態を確認できませんでした。\n'
                    f'停止応答={stop_response or "(出力なし)"}\n'
                    f'起動応答={start_result}\n'
                )
        except Exception as e:
            await interaction.followup.send(f'サーバー再起動エラー: {e}')
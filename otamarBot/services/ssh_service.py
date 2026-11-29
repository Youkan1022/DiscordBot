import io
import os
import shlex
import socket

import paramiko

from core.settings import SSH_HOST, SSH_PORT, SSH_USER, SSH_KEY, SSH_PASS


def load_ssh_private_key(ssh_key_value: str):
    """SSH_KEY から秘密鍵を読み込む（ファイルパス or 秘密鍵本文）。"""
    key_value = (ssh_key_value or '').strip()
    if not key_value:
        return None

    key_classes = (
        paramiko.RSAKey,
        paramiko.Ed25519Key,
        paramiko.ECDSAKey,
        paramiko.DSSKey,
    )

    if os.path.isfile(key_value):
        for key_class in key_classes:
            try:
                return key_class.from_private_key_file(key_value)
            except Exception:
                continue
        raise ValueError('OTAMARBOT_SSH_KEY のファイルは見つかりましたが、秘密鍵として読み込めません。')

    if 'BEGIN' in key_value:
        normalized_key = key_value.replace('\\n', '\n')
        for key_class in key_classes:
            try:
                return key_class.from_private_key(io.StringIO(normalized_key))
            except Exception:
                continue
        raise ValueError('OTAMARBOT_SSH_KEY は秘密鍵として解析できません。公開鍵ではなく秘密鍵を設定してください。')
    raise ValueError('OTAMARBOT_SSH_KEY は秘密鍵ファイルパス、または秘密鍵本文を設定してください。')


def connect_ssh_client(timeout: int = 20):
    """SSH接続を確立して (client, auth_mode) を返す。"""
    if not SSH_HOST or not SSH_USER:
        raise ValueError('SSH接続情報が不足しています。OTAMARBOT_SSH_HOST / OTAMARBOT_SSH_USER を確認してください。')

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    connect_kwargs = {
        'hostname': SSH_HOST,
        'port': SSH_PORT,
        'username': SSH_USER,
        'timeout': timeout,
        'banner_timeout': timeout,
        'auth_timeout': timeout,
        'look_for_keys': False,
        'allow_agent': False,
    }

    key_error = None
    if SSH_KEY:
        try:
            key = load_ssh_private_key(SSH_KEY)
            ssh.connect(pkey=key, **connect_kwargs)
            return ssh, 'key'
        except Exception as e:
            key_error = e
            if not SSH_PASS:
                raise ValueError(f'OTAMARBOT_SSH_KEY での認証に失敗しました: {e}')

    if SSH_PASS:
        ssh.connect(password=SSH_PASS, **connect_kwargs)
        return ssh, 'password'

    if key_error:
        raise ValueError(f'SSH認証に失敗しました: {key_error}')
    raise ValueError('OTAMARBOT_SSH_KEY または OTAMARBOT_SSH_PASSが未設定です。')


def run_ssh_command(ssh: paramiko.SSHClient, command: str, timeout: int = 15):
    """SSHコマンドを実行して標準出力・標準エラーを返す。"""
    _, stdout, stderr = ssh.exec_command(command, timeout=timeout)
    out = stdout.read().decode('utf-8', errors='ignore').strip()
    err = stderr.read().decode('utf-8', errors='ignore').strip()
    return out, err


def run_ssh_command_with_new_client(
    command: str,
    connect_timeout: int = 20,
    exec_timeout: int = 30,
):
    """SSH接続の作成からコマンド実行、クローズまでを一括実行する。"""
    ssh, _ = connect_ssh_client(timeout=connect_timeout)
    try:
        return run_ssh_command(ssh, command, timeout=exec_timeout)
    finally:
        ssh.close()


def check_tcp_port(host: str, port: int, timeout: int = 5):
    """対象ホストのTCP到達性を確認する。"""
    with socket.create_connection((host, port), timeout=timeout):
        return True


def start_background_ssh_command(ssh: paramiko.SSHClient, command: str, log_path: str):
    """長時間かかる処理をバックグラウンドで開始し、即時に制御を返す。"""
    # ユーザー指定コマンドを bash -lc で評価してから nohup 実行する。
    # これにより $(...) / ; / クォートを含むコマンドでも意図通り解釈される。
    log_dir = os.path.dirname(log_path) or '/tmp'
    launcher_script = (
        f'mkdir -p {shlex.quote(log_dir)}; '
        f': > {shlex.quote(log_path)}; '
        f'nohup bash -lc {shlex.quote(command)} >> {shlex.quote(log_path)} 2>&1 < /dev/null & '
        f'echo started pid=$! log={shlex.quote(log_path)}'
    )
    launcher = f'bash -lc {shlex.quote(launcher_script)}'
    return run_ssh_command(ssh, launcher, timeout=10)


def run_background_ssh_job(
    command: str,
    log_path: str,
    connect_timeout: int = 20,
):
    """SSHバックグラウンドジョブを開始して即時応答を返す。"""
    ssh, _ = connect_ssh_client(timeout=connect_timeout)
    try:
        return start_background_ssh_command(ssh, command, log_path)
    finally:
        ssh.close()

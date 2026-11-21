from commands.general_commands import register_general_commands
from commands.rcon_commands import register_rcon_commands
from commands.ssh_commands import register_ssh_commands


def register_commands(client):
    # 機能ごとに分割した登録関数をここで束ねる。
    register_general_commands(client)
    register_rcon_commands(client)
    register_ssh_commands(client)

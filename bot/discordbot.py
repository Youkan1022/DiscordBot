import logging
import sys

import discord
from discord import app_commands
from discord.ext import commands

from commands.bot_commands import register_commands
from core.settings import TOKEN

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    stream=sys.stdout,
    force=True,
)

# Bot本体の起動設定（メッセージ本文読み取りを有効化）
intents = discord.Intents.default()
intents.message_content = True

client = commands.Bot(command_prefix=[], intents=intents)
logger = logging.getLogger('discord')

# コマンド実装は commands 配下で定義し、ここで一括登録する。
register_commands(client)


@client.event
async def on_ready():
    try:
        total_synced = 0
        for guild in client.guilds:
            try:
                # ギルド同期を先に行うことで、スラッシュコマンド反映を即時化する。
                client.tree.clear_commands(guild=guild)
                client.tree.copy_global_to(guild=guild)
                guild_synced = await client.tree.sync(guild=guild)
                total_synced += len(guild_synced)
            except Exception as guild_error:
                print(f'Guild sync error: {guild_error}')

        logger.info('Logged in as %s; synced %d application commands', client.user, total_synced)
    except Exception as e:
        print(f'Command sync error: {e}')


@client.event
async def on_guild_join(guild: discord.Guild):
    # 稼働中に新規サーバーへ招待された場合も即座にコマンドを反映する。
    try:
        client.tree.clear_commands(guild=guild)
        client.tree.copy_global_to(guild=guild)
        synced = await client.tree.sync(guild=guild)
        logger.info('Guild joined and synced: guild_id=%s command_count=%s', guild.id, len(synced))
    except Exception as e:
        logger.exception('Guild join sync error: guild_id=%s error=%s', guild.id, e)


@client.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    # 各コマンドで拾えなかった例外をここで一括処理する。
    logger.exception('App command error: %s', error)
    message = 'コマンド実行中にエラーが発生しました。Railwayのログを確認してください。'
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except Exception as send_error:
        logger.exception('Failed to send command error: %s', send_error)


client.run(TOKEN, log_handler=None)

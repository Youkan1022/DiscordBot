import discord


def is_allowed_channel(interaction: discord.Interaction, allowed_channel_ids) -> bool:
    if interaction.channel is None:
        return False

    if isinstance(allowed_channel_ids, int):
        ids = {allowed_channel_ids}
    else:
        ids = {int(x) for x in allowed_channel_ids}

    # 未設定時は制限をかけない。
    if not ids:
        return True

    return interaction.channel.id in ids


async def ensure_command_access(
    interaction: discord.Interaction,
    allowed_channel_ids,
    defer_thinking=None,
) -> bool:
    if not is_allowed_channel(interaction, allowed_channel_ids):
        await interaction.response.send_message('このチャンネルでは実行できません。', ephemeral=True)
        return False
    if not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message('管理者のみ実行できます。', ephemeral=True)
        return False

    if defer_thinking is not None:
        await interaction.response.defer(thinking=defer_thinking)
    return True

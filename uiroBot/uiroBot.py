import logging
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import discord
import yaml
from discord.ext import commands, tasks
from dotenv import load_dotenv


class IgnoreUnusedDiscordWarnings(logging.Filter):
    _messages = {
        (
            "discord.client",
            "PyNaCl is not installed, voice will NOT be supported",
        ),
        (
            "discord.client",
            "davey is not installed, voice will NOT be supported",
        ),
        (
            "discord.ext.commands.bot",
            "Privileged message content intent is missing, commands may not work as expected.",
        ),
    }

    def filter(self, record: logging.LogRecord) -> bool:
        return (record.name, record.getMessage()) not in self._messages


logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
for handler in logging.getLogger().handlers:
    handler.addFilter(IgnoreUnusedDiscordWarnings())

log = logging.getLogger("uiroBot")

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.yaml"

load_dotenv(BASE_DIR / ".env")
TOKEN = os.getenv("UIROBOT_DISCORD_TOKEN")

JST = timezone(timedelta(hours=9), "JST")


def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


CONFIG = load_config()


def load_channel_role_map(data: dict) -> dict[int, set[int]]:
    mapping: dict[int, set[int]] = defaultdict(set)
    for entry in data.get("role_assignments", []):
        channel_id = entry.get("voice_channel_id")
        role_id = entry.get("role_id")
        if channel_id is None or role_id is None:
            log.warning("role_assignments に不正なエントリがあります: %s", entry)
            continue
        mapping[int(channel_id)].add(int(role_id))
    return mapping


@dataclass(frozen=True)
class TimeSignal:
    channel_id: int
    at: time
    message: str
    weekdays: frozenset[int]  # datetime.weekday() の値 (月=0 ... 日=6)


def parse_time(value) -> time:
    # YAML 1.1 では引用符なしの "12:00" が60進数の整数 720 として読まれるため、それも受け付ける
    if isinstance(value, int):
        hour, minute = divmod(value, 60)
    else:
        hour, minute = (int(part) for part in str(value).split(":"))
    return time(hour=hour, minute=minute, tzinfo=JST)


WEEKDAY_NAMES = {
    **{name: i for i, name in enumerate("月火水木金土日")},
    **{name: i for i, name in enumerate(["mon", "tue", "wed", "thu", "fri", "sat", "sun"])},
}
ALL_WEEKDAYS = frozenset(range(7))


def parse_weekday(value) -> int:
    # "月" / "月曜" / "月曜日" / "Mon" / "monday" のいずれも受け付ける
    name = str(value).strip().lower()
    key = name[0] if name[:1] in "月火水木金土日" else name[:3]
    if key not in WEEKDAY_NAMES:
        raise ValueError(value)
    return WEEKDAY_NAMES[key]


def load_time_signals(data: dict) -> list[TimeSignal]:
    signals: list[TimeSignal] = []
    for entry in data.get("time_signals") or []:
        channel_id = entry.get("channel_id")
        times = entry.get("times")
        message = entry.get("message")
        if channel_id is None or not times or not message:
            log.warning("time_signals に不正なエントリがあります: %s", entry)
            continue
        if not isinstance(times, list):
            times = [times]

        weekdays_value = entry.get("weekdays")
        if weekdays_value is None:
            weekdays = ALL_WEEKDAYS
        else:
            if not isinstance(weekdays_value, list):
                weekdays_value = [weekdays_value]
            try:
                weekdays = frozenset(parse_weekday(w) for w in weekdays_value)
            except ValueError as e:
                log.warning("time_signals の曜日が不正です (月〜日 で指定してください): %s", e)
                continue
            if not weekdays:
                log.warning("time_signals の曜日が空です: %s", entry)
                continue

        for t in times:
            try:
                at = parse_time(t)
            except ValueError:
                log.warning("time_signals の時刻が不正です (HH:MM 形式で指定してください): %s", t)
                continue
            signals.append(TimeSignal(int(channel_id), at, str(message).rstrip("\n"), weekdays))
    return signals


CHANNEL_ROLE_MAP = load_channel_role_map(CONFIG)
ALL_MANAGED_ROLE_IDS = {rid for roles in CHANNEL_ROLE_MAP.values() for rid in roles}
TIME_SIGNALS = load_time_signals(CONFIG)

intents = discord.Intents.default()
intents.voice_states = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)


def roles_for_channel(channel_id: int | None) -> set[int]:
    if channel_id is None:
        return set()
    return CHANNEL_ROLE_MAP.get(channel_id, set())


async def apply_role_diff(member: discord.Member, to_add: set[int], to_remove: set[int]) -> None:
    guild = member.guild

    add_roles = [r for rid in to_add if (r := guild.get_role(rid)) is not None]
    remove_roles = [r for rid in to_remove if (r := guild.get_role(rid)) is not None]

    try:
        if add_roles:
            await member.add_roles(*add_roles, reason="VC入室によるロール自動付与")
            log.info("付与: %s に %s", member, [r.name for r in add_roles])
        if remove_roles:
            await member.remove_roles(*remove_roles, reason="VC退室によるロール自動剥奪")
            log.info("剥奪: %s から %s", member, [r.name for r in remove_roles])
    except discord.Forbidden:
        log.error(
            "権限不足のため %s のロールを変更できません。"
            "Botのロール位置が対象ロールより上にあるか確認してください。",
            member,
        )


# tasks.loop は空の time リストを受け付けないため、時報が無い場合はループ自体を起動しない
@tasks.loop(time=sorted({s.at for s in TIME_SIGNALS}) or [time(tzinfo=JST)])
async def send_time_signals():
    now = datetime.now(JST)
    for signal in TIME_SIGNALS:
        if (signal.at.hour, signal.at.minute) != (now.hour, now.minute):
            continue
        if now.weekday() not in signal.weekdays:
            continue
        channel = bot.get_channel(signal.channel_id)
        if channel is None:
            log.error("時報の送信先チャンネル %s が見つかりません。", signal.channel_id)
            continue
        try:
            await channel.send(signal.message)
            log.info("時報送信: #%s (%s)", channel, signal.at.strftime("%H:%M"))
        except discord.Forbidden:
            log.error("権限不足のため #%s に時報を送信できません。", channel)


@send_time_signals.before_loop
async def before_send_time_signals():
    await bot.wait_until_ready()


@bot.event
async def setup_hook():
    if TIME_SIGNALS:
        send_time_signals.start()
        log.info("時報を %d 件登録しました。", len(TIME_SIGNALS))


@bot.event
async def on_ready():
    log.info("ログイン完了: %s", bot.user)

    if not ALL_MANAGED_ROLE_IDS:
        log.warning("config.yaml に role_assignments が設定されていません。")

    # 再起動中のVC入退室を取りこぼしている可能性があるため、起動時に全ギルドを整合させる
    for guild in bot.guilds:
        managed_roles = {rid: guild.get_role(rid) for rid in ALL_MANAGED_ROLE_IDS}
        for member in guild.members:
            if member.bot:
                continue
            should_have = roles_for_channel(member.voice.channel.id if member.voice else None)
            currently_has = {r.id for r in member.roles} & ALL_MANAGED_ROLE_IDS

            to_add = should_have - currently_has
            to_remove = currently_has - should_have
            if to_add or to_remove:
                await apply_role_diff(member, to_add, to_remove)

    log.info("起動時の同期が完了しました。")


@bot.event
async def on_voice_state_update(
    member: discord.Member,
    before: discord.VoiceState,
    after: discord.VoiceState,
):
    if member.bot:
        return
    if before.channel == after.channel:
        return

    before_roles = roles_for_channel(before.channel.id if before.channel else None)
    after_roles = roles_for_channel(after.channel.id if after.channel else None)

    to_remove = before_roles - after_roles
    to_add = after_roles - before_roles

    if to_add or to_remove:
        await apply_role_diff(member, to_add, to_remove)


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit(
            ".env に UIROBOT_DISCORD_TOKEN が設定されていません。.env.example を参考に .env を作成してください。"
        )
    bot.run(TOKEN, log_handler=None)

# Discord Bots

This repository contains two Discord bots and a launcher that starts both:

- `otamarBot/` - Minecraft server management bot
- `uiroBot/` - voice-channel role and scheduled-message bot

## Run both bots

Install each bot's dependencies into its own virtual environment:

```powershell
python -m venv otamarBot/.venv
otamarBot/.venv/Scripts/python -m pip install -r otamarBot/requirements.txt

python -m venv uiroBot/.venv
uiroBot/.venv/Scripts/python -m pip install -r uiroBot/requirements.txt
```

Create a `.env` file in each bot directory with that bot's required settings.
For deployments that run both bots with one shared environment, use
`OTAMARBOT_DISCORD_TOKEN` for otamarBot and `UIROBOT_DISCORD_TOKEN` for uiroBot.
Then run from the repository root:

```powershell
python run_bot.py
```

Press `Ctrl+C` to stop both bots. Use `python run_bot.py --check` to verify the
scripts and Python interpreters without connecting to Discord.

See [otamarBot/README.md](otamarBot/README.md) for the Minecraft bot's settings and features.

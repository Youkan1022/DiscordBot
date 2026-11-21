# Discord Bots

This repository contains two Discord bots and a launcher that starts both:

- `bot/` - Minecraft server management bot
- `uiroBot/` - voice-channel role and scheduled-message bot

## Run both bots

Install each bot's dependencies into its own virtual environment:

```powershell
python -m venv bot/.venv
bot/.venv/Scripts/python -m pip install -r bot/requirements.txt

python -m venv uiroBot/.venv
uiroBot/.venv/Scripts/python -m pip install -r uiroBot/requirements.txt
```

Create a `.env` file in each bot directory with that bot's required settings.
Then run from the repository root:

```powershell
python run_bot.py
```

Press `Ctrl+C` to stop both bots. Use `python run_bot.py --check` to verify the
scripts and Python interpreters without connecting to Discord.

See [bot/README.md](bot/README.md) for the Minecraft bot's settings and features.

import argparse
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Iterable


ROOT_DIR = Path(__file__).resolve().parent
BOTS = (
    ("otamarBot", ROOT_DIR / "otamarBot" / "otamarBot.py"),
    ("uiroBot", ROOT_DIR / "uiroBot" / "uiroBot.py"),
)


def find_python(directory: Path, override: str | None = None) -> str:
    if override:
        override_path = Path(override)
        if override_path.is_file():
            return str(override_path.resolve())
        resolved = shutil.which(override)
        if resolved:
            return str(Path(resolved).resolve())
        return override

    if sys.platform == "win32":
        venv_python = directory / ".venv" / "Scripts" / "python.exe"
    else:
        venv_python = directory / ".venv" / "bin" / "python"

    if venv_python.is_file():
        return str(venv_python)

    # Avoid borrowing an unrelated project's active virtual environment.
    base_python = Path(getattr(sys, "_base_executable", sys.executable))
    return str(base_python.resolve() if base_python.is_file() else Path(sys.executable).resolve())


def child_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    return environment


def should_suppress_output(name: str, line: str) -> bool:
    if "logging in using static token" in line:
        return True
    if name == "otamarBot":
        return (
            "davey is not installed, voice will NOT be supported" in line
            or ("Logged in as " in line and "; synced " in line)
        )
    if name == "uiroBot":
        return (
            ("時報を " in line and " 件登録しました。" in line)
            or "ログイン完了: " in line
        )
    return False


def pipe_output(name: str, stream, stop_event: threading.Event) -> None:
    assert stream is not None
    for raw_line in iter(stream.readline, ""):
        if stop_event.is_set():
            break
        line = raw_line.rstrip("\r\n")
        if "has connected to Gateway (Session ID:" in line:
            print(f"[{name}] Discordに接続しました。", flush=True)
            continue
        if should_suppress_output(name, line):
            continue
        print(f"[{name}] {line}", flush=True)
    stream.close()


def stop_processes(processes: Iterable[tuple[str, subprocess.Popen]]) -> None:
    for name, process in processes:
        if process.poll() is None:
            print(f"[launcher] Stopping {name}...", flush=True)
            process.terminate()

    for name, process in processes:
        if process.poll() is None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                print(f"[launcher] Force stopping {name}...", flush=True)
                process.kill()
                process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description="Discord Botを一括起動します。")
    parser.add_argument(
        "--python",
        help="全Botで使用するPythonインタープリター（未指定時は各Botフォルダーの.venvを優先）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="起動せず、スクリプトとPythonインタープリターの存在だけを確認",
    )
    args = parser.parse_args()

    missing = [str(script) for _, script in BOTS if not script.is_file()]
    if missing:
        for path in missing:
            print(f"[launcher] Bot script not found: {path}", file=sys.stderr)
        return 1

    processes: list[tuple[str, subprocess.Popen[str]]] = []
    stop_event = threading.Event()
    readers: list[threading.Thread] = []

    try:
        for name, script in BOTS:
            python = find_python(script.parent, args.python)
            if not Path(python).is_file():
                print(f"[launcher] Python interpreter not found: {python}", file=sys.stderr)
                return 1

            if args.check:
                print(f"[launcher] {name}: {python} -u {script}", flush=True)
                continue

            if not processes:
                print("[launcher] Starting bot + uiroBot (Ctrl+C to stop).", flush=True)

            process = subprocess.Popen(
                [python, "-u", str(script)],
                cwd=str(script.parent),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=child_environment(),
            )
            processes.append((name, process))

            reader = threading.Thread(
                target=pipe_output,
                args=(name, process.stdout, stop_event),
                daemon=True,
            )
            reader.start()
            readers.append(reader)

        if args.check:
            print("[launcher] Check completed.", flush=True)
            return 0

        while True:
            for name, process in processes:
                exit_code = process.poll()
                if exit_code is not None:
                    print(
                        f"[launcher] {name} exited with code {exit_code}.",
                        file=sys.stderr,
                        flush=True,
                    )
                    stop_event.set()
                    stop_processes(processes)
                    return exit_code if exit_code != 0 else 1

            threading.Event().wait(0.25)
    except KeyboardInterrupt:
        print("\n[launcher] Ctrl+C received.", flush=True)
        stop_event.set()
        stop_processes(processes)
        return 0
    finally:
        stop_event.set()
        for _, process in processes:
            if process.poll() is None:
                process.terminate()


if __name__ == "__main__":
    raise SystemExit(main())

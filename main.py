"""Run the shared salon dashboard and the configured unified Telegram bot."""
import argparse
import errno
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import webbrowser


def use_project_environment():
    """Use this project's dependencies even when launched by a different Python."""
    environment = Path(__file__).resolve().parent / '.venv'
    interpreter = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if interpreter.is_file() and Path(sys.prefix).resolve() != environment.resolve():
        try:
            code = subprocess.call([str(interpreter), str(Path(__file__).resolve()), *sys.argv[1:]])
        except KeyboardInterrupt:
            code = 130
        raise SystemExit(code)


def main():
    use_project_environment()
    parser = argparse.ArgumentParser(description='Persian salon manager dashboard and unified receptionist')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--panel', choices=('manager', 'receptionist'), default='manager', help='Choose which operator workspace to open')
    bot_mode = parser.add_mutually_exclusive_group()
    bot_mode.add_argument('--with-bot', action='store_true')
    bot_mode.add_argument('--without-bot', action='store_true', help='Run only the dashboard for this launch')
    parser.add_argument('--offline', action='store_true', help='Disable external services for isolated local validation')
    parser.add_argument('--data-dir', type=Path)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('port must be between 1024 and 65535')
    import uvicorn
    from salon.api import create_app
    from salon.config import load_config
    from salon.launcher import existing_dashboard, reserve_listener
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    config = load_config(args.data_dir, args.offline)
    url = f'http://127.0.0.1:{args.port}' + ('/receptionist/' if args.panel == 'receptionist' else '')
    try:
        listener = reserve_listener(args.port)
    except OSError as error:
        occupied = error.errno in {errno.EADDRINUSE, errno.EACCES} or getattr(error, 'winerror', None) in {10048, 10013}
        if occupied and existing_dashboard(args.port, config.data_dir, offline=args.offline, without_bot=args.without_bot):
            print(f'Salon manager is already running: {url}')
            print('Using the existing instance; no second Telegram bot was started.')
            if not args.no_browser:
                webbrowser.open(url)
            return
        print(f'Port {args.port} is occupied or unavailable. No second server or Telegram bot was started.', file=sys.stderr)
        print('Wait for the current startup to finish, or close the program using this port before trying again.', file=sys.stderr)
        raise SystemExit(1) from None

    # Own the socket BEFORE app creation/lifespan, which may start Telegram.
    # Holding it through Server.run also prevents simultaneous launch races.
    with listener:
        app = create_app(config, start_bot=not args.without_bot and (args.with_bot or config.telegram_auto_start))
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port, log_level='warning', access_log=False, workers=1, reload=False))
        finished = threading.Event()
        if not args.no_browser:
            def open_when_ready():
                while not finished.wait(0.1):
                    if server.started:
                        webbrowser.open(url)
                        return
            threading.Thread(target=open_when_ready, daemon=True).start()
        print(f'Salon manager: {url}')
        try:
            server.run(sockets=[listener])
        except KeyboardInterrupt:
            # Ctrl+C is a normal shutdown, including on Windows/Python 3.11.
            pass
        finally:
            finished.set()


if __name__ == '__main__':
    main()

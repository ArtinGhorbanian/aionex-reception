"""Run the isolated demo on loopback or behind an explicitly configured proxy."""
import os
import uvicorn
from public_demo.app import create_app
from public_demo.config import demo_port, from_environment
from public_demo.ai import configure_app


def build_app():
    config = from_environment()
    polling = os.getenv('DEMO_TELEGRAM_ENABLED', '').lower() == 'true'
    token = os.getenv('DEMO_TELEGRAM_TOKEN', '').strip() if polling else ''
    if polling and not (config.telegram_username and token):
        raise ValueError('Telegram polling requires DEMO_TELEGRAM_USERNAME and DEMO_TELEGRAM_TOKEN')
    # Hosted deployments already use a dedicated key. A local checkout must opt in.
    use_model = os.getenv('DEMO_OPENAI_ENABLED', str(config.secure_cookies)).lower() == 'true'
    key = os.getenv('DEMO_OPENAI_API_KEY', '').strip() if use_model else ''
    return configure_app(create_app(config), api_key=key, telegram_token=token, enable_telegram=polling)


def main():
    app = build_app()
    config = app.state.config
    print(f'Open {config.public_origin}{config.base_path}/', flush=True)
    uvicorn.run(app, host='127.0.0.1', port=demo_port(), workers=1, access_log=False,
                proxy_headers=config.secure_cookies, forwarded_allow_ips='127.0.0.1')


if __name__ == '__main__':
    main()

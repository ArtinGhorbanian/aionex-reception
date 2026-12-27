"""Reserve the local server address before starting any background services."""
import http.client
import json
import os
from pathlib import Path
import socket
import sqlite3


def reserve_listener(port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == 'nt':
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', port))
        listener.listen(128)
        return listener
    except BaseException:
        listener.close()
        raise


def existing_dashboard(port, data_dir, *, offline=False, without_bot=False):
    """Recognize only this data directory's dashboard; never read or print keys."""
    database = Path(data_dir).resolve() / 'salon.db'
    if not database.is_file():
        return False
    try:
        connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=1)
        try:
            row = connection.execute("SELECT value FROM settings WHERE key='instance_id'").fetchone()
            expected = json.loads(row[0]) if row else None
        finally:
            connection.close()
        if not isinstance(expected, str) or not expected:
            return False
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return False

    # HTTPConnection bypasses proxy environment variables and does not follow
    # redirects. Read only the existing bootstrap contract, including older apps.
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        client.request('GET', '/api/bootstrap', headers={'Accept': 'application/json'})
        response = client.getresponse()
        if response.status != 200:
            return False
        payload = response.read(512 * 1024 + 1)
        if len(payload) > 512 * 1024:
            return False
        data = json.loads(payload)
        if not isinstance(data, dict):
            return False
        if isinstance(data.get('auth'), dict):
            runtime = data.get('runtime', {})
            if data.get('instance_id') != expected or not isinstance(runtime, dict):
                return False
            if not all(isinstance(runtime.get(key), bool) for key in ('offline', 'telegram_running')):
                return False
            return not ((offline and not runtime['offline']) or (without_bot and runtime['telegram_running']))
        if not isinstance(data.get('settings'), dict):
            return False
        integrations = data.get('integrations')
        if not isinstance(data.get('services'), list) or not isinstance(integrations, dict):
            return False
        if data['settings'].get('instance_id') != expected:
            return False
        if not all(isinstance(integrations.get(key), dict) for key in ('telegram', 'openai', 'voice')):
            return False
        if offline and any(integrations[key].get('configured') for key in ('telegram', 'openai', 'voice')):
            return False
        if without_bot and integrations['telegram'].get('running'):
            return False
        return True
    except (OSError, http.client.HTTPException, ValueError, TypeError):
        return False
    finally:
        client.close()

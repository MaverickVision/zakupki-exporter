"""One persistent, visible Chromium browser session, owned by a single worker thread."""
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
import re
import time
import os

_worker = ThreadPoolExecutor(max_workers=1)
_context = None
_engine = None
active = False

_CHROMIUM_EXE_CHANNELS = {
    'msedge.exe': ('msedge', 'msedge'),
    'chrome.exe': ('chrome', 'chrome'),
}

_CHROMIUM_EXE_SLUGS = {
    'browser.exe': 'yandex',
    'brave.exe': 'brave',
    'vivaldi.exe': 'vivaldi',
    'opera.exe': 'opera',
    'chromium.exe': 'chromium',
}


def _extract_command_executable(command: str) -> str | None:
    text = (command or '').strip()
    if not text:
        return None
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            return text[1:end]
    match = re.match(r'^([^\s]+\.exe)\b', text, flags=re.IGNORECASE)
    if match:
        return match.group(1)
    return text.split()[0]


def _detect_windows_default_browser_exe() -> str | None:
    if os.name != 'nt':
        return None
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice',
        ) as key:
            prog_id, _ = winreg.QueryValueEx(key, 'ProgId')
        if not prog_id:
            return None
        with winreg.OpenKey(
            winreg.HKEY_CLASSES_ROOT,
            rf'{prog_id}\shell\open\command',
        ) as key:
            command, _ = winreg.QueryValueEx(key, '')
        return _extract_command_executable(command)
    except Exception:
        return None


def _candidate_from_executable(exe_path: str | None) -> tuple[str, dict] | None:
    if not exe_path:
        return None
    path = Path(exe_path)
    if not path.is_file():
        return None
    name = path.name.casefold()
    if name in _CHROMIUM_EXE_CHANNELS:
        slug, channel = _CHROMIUM_EXE_CHANNELS[name]
        return (slug, {'channel': channel})
    if name in _CHROMIUM_EXE_SLUGS:
        return (_CHROMIUM_EXE_SLUGS[name], {'executable_path': str(path)})
    return None


def _common_windows_chromium_paths() -> list[str]:
    if os.name != 'nt':
        return []
    local = os.environ.get('LOCALAPPDATA', '')
    prog = os.environ.get('PROGRAMFILES', r'C:\Program Files')
    prog86 = os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')
    paths = []
    if local:
        paths.extend([
            os.path.join(local, 'Yandex', 'YandexBrowser', 'Application', 'browser.exe'),
            os.path.join(local, 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
            os.path.join(local, 'Vivaldi', 'Application', 'vivaldi.exe'),
            os.path.join(local, 'Programs', 'Opera', 'opera.exe'),
        ])
    paths.extend([
        os.path.join(prog, 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
        os.path.join(prog86, 'BraveSoftware', 'Brave-Browser', 'Application', 'brave.exe'),
        os.path.join(prog, 'Vivaldi', 'Application', 'vivaldi.exe'),
    ])
    return paths


def _browser_launch_candidates() -> list[tuple[str, dict]]:
    candidates: list[tuple[str, dict]] = []
    seen: set[tuple[str, str]] = set()

    def add(item: tuple[str, dict] | None) -> None:
        if not item:
            return
        slug, kwargs = item
        key = (slug, kwargs.get('channel') or kwargs.get('executable_path') or 'bundled')
        if key not in seen:
            seen.add(key)
            candidates.append((slug, kwargs))

    override = os.environ.get('ZAKUPKI_BROWSER_PATH', '').strip()
    if override and Path(override).is_file():
        add(('custom', {'executable_path': override}))

    add(_candidate_from_executable(_detect_windows_default_browser_exe()))
    add(('msedge', {'channel': 'msedge'}))
    add(('chrome', {'channel': 'chrome'}))

    for path in _common_windows_chromium_paths():
        add(_candidate_from_executable(path))

    add(('chromium', {}))
    return candidates


def _profile_dir_for(slug: str) -> str:
    state_dir = Path(__file__).resolve().parents[2] / 'state'
    folder = 'browser-profile' if slug == 'msedge' else f'browser-profile-{slug}'
    return str(state_dir / folder)


def _launch_browser_context(engine):
    last_exc = None
    for slug, kwargs in _browser_launch_candidates():
        try:
            return engine.chromium.launch_persistent_context(
                _profile_dir_for(slug),
                headless=False,
                **kwargs,
            )
        except Exception as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    raise RuntimeError('Не найден совместимый Chromium-браузер (Edge, Chrome, Яндекс.Браузер и др.).')

_CLOSED_ERROR_MARKERS = (
    'target page, context or browser has been closed',
    'browser has been closed',
    'context has been closed',
    'target closed',
    'connection closed while reading from the driver',
)

_TRANSIENT_ERROR_MARKERS = (
    'econnreset',
    'etimedout',
    'econnrefused',
    'epipe',
    'enotfound',
    'eai_again',
    'socket hang up',
    'err_connection_',
    'err_timed_out',
    'err_network_',
    'err_internet_disconnected',
    'err_socket_',
    'timed out',
    'timeout',
    'connection reset',
)


class _BrowserRequestError(RuntimeError):
    """Per-request failure in browser mode that should not tear down Edge."""


def _is_browser_closed_error(exc: BaseException) -> bool:
    message = str(exc).casefold()
    return any(marker in message for marker in _CLOSED_ERROR_MARKERS)


def _is_transient_network_error(exc: BaseException) -> bool:
    if _is_browser_closed_error(exc):
        return False
    if isinstance(exc, TimeoutError):
        return True
    message = str(exc).casefold()
    return any(marker in message for marker in _TRANSIENT_ERROR_MARKERS)


def fetch(url, client, html=False):
    from .client import GATE
    GATE.acquire(client)
    try:
        return _worker.submit(_fetch, url, client, html).result()
    finally:
        GATE.slots.release()


def _fetch(url, client, html=False):
    global _context, _engine, active
    from .client import CancelledError, GATE, PausedError, retry_delay
    from .parser import search_page_kind
    client.check_cancel()
    client.waited = 0
    attempts = max(1, int(getattr(client, 'retries', 4) or 4))
    on_progress = getattr(client, 'on_progress', lambda message: None)
    try:
        for attempt in range(attempts):
            client.check_cancel()
            if _context is None:
                from playwright.sync_api import sync_playwright
                # Match Edge's trust in the OS certificate store (e.g. corporate CA).
                # TLS verification remains enabled.
                os.environ.setdefault('NODE_USE_SYSTEM_CA', '1')
                _engine = sync_playwright().start()
                _context = _launch_browser_context(_engine)
            active = True
            if html:
                page = _context.pages[0] if _context.pages else _context.new_page()
                try:
                    page.goto(url, wait_until='domcontentloaded', timeout=45000)
                except Exception as exc:
                    if not _is_transient_network_error(exc):
                        raise
                    if attempt + 1 == attempts:
                        raise _BrowserRequestError(f'Сетевая ошибка при загрузке страницы в ЕИС: {str(exc)[:180]}') from exc
                    delay = 15 * 2 ** attempt
                    on_progress(f'Сетевой сбой ЕИС, повтор {attempt + 2}/{attempts} через {delay} сек…')
                    client.wait_delay(delay)
                    continue
                deadline = time.monotonic() + 600
                try:
                    while True:
                        client.check_cancel()
                        if page.is_closed():
                            raise PausedError('Окно проверки закрыто. Позиция сохранена.')
                        try:
                            markup = page.content()
                        except Exception:
                            if page.is_closed() or time.monotonic() >= deadline:
                                raise PausedError('Проверка прервана. Позиция сохранена.')
                            page.wait_for_timeout(1000)
                            continue
                        if search_page_kind(markup) != 'blocked':
                            headers = Message()
                            headers['Content-Type'] = 'text/html; charset=utf-8'
                            return markup.encode('utf-8'), headers
                        client.on_wait(time.time() + max(0, deadline - time.monotonic()))
                        if time.monotonic() >= deadline:
                            raise PausedError('Пройдите проверку в открывшемся окне браузера и нажмите «Продолжить». Позиция сохранена.')
                        page.wait_for_timeout(1000)
                finally:
                    client.on_wait(0)
            try:
                response = _context.request.get(url, timeout=client.timeout_seconds * 1000)
                data = response.body()
            except Exception as exc:
                if not _is_transient_network_error(exc):
                    raise
                if attempt + 1 == attempts:
                    raise _BrowserRequestError(f'Сетевой обрыв при скачивании с ЕИС: {str(exc)[:180]}') from exc
                delay = 15 * 2 ** attempt
                on_progress(f'Сетевой обрыв при скачивании, повтор {attempt + 2}/{attempts} через {delay} сек…')
                client.wait_delay(delay)
                continue
            if search_page_kind(data.decode('utf-8', errors='replace')) == 'blocked':
                page = _context.new_page()
                try:
                    page.goto(url, wait_until='domcontentloaded', timeout=45000)
                    client.on_wait(time.time() + 600)
                    deadline = time.monotonic() + 600
                    while True:
                        client.check_cancel()
                        if page.is_closed():
                            raise PausedError('Окно проверки закрыто. Позиция сохранена.')
                        markup = page.content()
                        if search_page_kind(markup) != 'blocked':
                            response = _context.request.get(url, timeout=45000)
                            data = response.body()
                            if search_page_kind(data.decode('utf-8', errors='replace')) != 'blocked':
                                break
                        if time.monotonic() >= deadline:
                            raise PausedError('Проверка не завершена за 10 минут. Пройдите её и нажмите «Продолжить».')
                        client.cancel_event.wait(1)
                finally:
                    client.on_wait(0)
            if response.status == 429 or 500 <= response.status <= 599:
                delay = retry_delay(response.headers.get('retry-after'), 15 * 2 ** attempt)
                limited = response.status == 429
                if limited:
                    with GATE.lock:
                        GATE.cooldown = max(GATE.cooldown, time.time() + delay)
                if attempt + 1 == attempts:
                    if limited:
                        raise PausedError(f'ЕИС в браузере: HTTP {response.status}. Позиция сохранена.', time.time() + delay)
                    raise _BrowserRequestError(f'ЕИС в браузере: HTTP {response.status}')
                on_progress(f'ЕИС вернул HTTP {response.status}, повтор {attempt + 2}/{attempts} через {int(round(delay))} сек…')
                client.wait_delay(delay)
                continue
            if response.status >= 400:
                raise _BrowserRequestError(f'ЕИС в браузере: HTTP {response.status}')
            headers = Message()
            for key, value in response.headers.items():
                headers[key] = value
            return data, headers
        raise _BrowserRequestError('Не удалось загрузить данные через браузер')
    except ImportError as exc:
        raise PausedError('Для браузерного режима установите playwright в Python приложения.') from exc
    except (PausedError, CancelledError, _BrowserRequestError):
        raise
    except Exception as exc:
        client.check_cancel()
        _context = None
        active = False
        if _engine is not None:
            try:
                _engine.stop()
            except Exception:
                pass
            _engine = None
        raise PausedError('Браузер ЕИС недоступен. Закройте его окно и нажмите «Продолжить». ' + str(exc)[:180]) from exc

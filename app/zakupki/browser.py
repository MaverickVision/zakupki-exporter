"""One persistent, visible Edge session, owned by a single worker thread."""
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
import time
import os

_worker = ThreadPoolExecutor(max_workers=1)
_context = None
_engine = None
active = False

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
                _context = _engine.chromium.launch_persistent_context(
                    str(Path(__file__).resolve().parents[2] / 'state' / 'browser-profile'),
                    channel='msedge', headless=False)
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
                            raise PausedError('Пройдите проверку в Edge и нажмите «Продолжить». Позиция сохранена.')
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

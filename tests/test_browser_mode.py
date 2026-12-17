import unittest
from email.message import Message
from unittest.mock import patch, Mock
from app.zakupki.client import ZakupkiClient


class BrowserModeTests(unittest.TestCase):
    def test_navigation_during_challenge_keeps_same_request(self):
        from app.zakupki import browser
        page = Mock()
        page.is_closed.return_value = False
        page.content.side_effect = [RuntimeError('page navigating'),
                                   'Проверяем, что вы не робот', '<html>results</html>']
        context = Mock(pages=[page])
        client = ZakupkiClient()
        with patch.object(browser, '_context', context), patch.object(browser, 'active', False):
            data, _ = browser._fetch('https://zakupki.gov.ru/test', client, html=True)
        self.assertEqual(data, b'<html>results</html>')
        page.goto.assert_called_once()
        context.request.get.assert_not_called()

    def test_challenge_retries_same_url_in_browser(self):
        client = ZakupkiClient()
        headers = Message()
        with patch.object(client, 'fetch_bytes', return_value=(
                'Проверяем, что вы не робот'.encode(), headers)), patch(
                'app.zakupki.browser.fetch', return_value=(b'<html>results</html>', headers)) as fetch:
            self.assertEqual(client.fetch_text('https://zakupki.gov.ru/test'), '<html>results</html>')
            fetch.assert_called_once_with('https://zakupki.gov.ru/test', client, html=True)
            self.assertTrue(client.browser_mode)

    def test_documents_share_active_browser_session(self):
        client = ZakupkiClient()
        with patch('app.zakupki.browser.active', True), patch(
                'app.zakupki.browser.fetch', return_value=(b'document', Message())) as fetch:
            self.assertEqual(client.fetch_bytes('https://zakupki.gov.ru/file')[0], b'document')
            fetch.assert_called_once()

    def test_transient_econnreset_retries_without_closing_browser(self):
        from app.zakupki import browser
        ok_response = Mock(status=200, headers={'content-type': 'application/pdf'})
        ok_response.body.return_value = b'%PDF-1.4'
        context = Mock()
        context.request.get.side_effect = [
            Exception('APIRequestContext.get: socket hang up (ECONNRESET)'),
            ok_response,
        ]
        engine = Mock()
        client = ZakupkiClient(retries=3)
        messages = []
        client.on_progress = messages.append
        with patch.object(browser, '_context', context), patch.object(browser, '_engine', engine), patch.object(
                browser, 'active', True), patch.object(client, 'wait_delay') as wait:
            data, _ = browser._fetch('https://zakupki.gov.ru/file', client, html=False)
            self.assertEqual(data, b'%PDF-1.4')
            self.assertIs(browser._context, context)
            engine.stop.assert_not_called()
            wait.assert_called_once_with(15)
            self.assertTrue(any('повтор 2/3' in msg for msg in messages))

    def test_transient_error_exhausted_raises_runtime_error_not_paused(self):
        from app.zakupki import browser
        from app.zakupki.client import PausedError
        context = Mock()
        context.request.get.side_effect = Exception('APIRequestContext.get: socket hang up (ECONNRESET)')
        engine = Mock()
        client = ZakupkiClient(retries=2)
        with patch.object(browser, '_context', context), patch.object(browser, '_engine', engine), patch.object(
                browser, 'active', True), patch.object(client, 'wait_delay') as wait:
            with self.assertRaises(RuntimeError) as ctx:
                browser._fetch('https://zakupki.gov.ru/file', client, html=False)
            self.assertNotIsInstance(ctx.exception, PausedError)
            self.assertIs(browser._context, context)
            engine.stop.assert_not_called()
            wait.assert_called_once_with(15)

    def test_closed_browser_resets_context_and_pauses(self):
        from app.zakupki import browser
        from app.zakupki.client import PausedError
        context = Mock()
        context.request.get.side_effect = Exception('Target page, context or browser has been closed')
        engine = Mock()
        client = ZakupkiClient(retries=3)
        with patch.object(browser, '_context', context), patch.object(browser, '_engine', engine), patch.object(
                browser, 'active', True):
            with self.assertRaises(PausedError):
                browser._fetch('https://zakupki.gov.ru/file', client, html=False)
            self.assertIsNone(browser._context)
            engine.stop.assert_called_once()

    def test_extract_command_executable_handles_quoted_and_unquoted_paths(self):
        from app.zakupki import browser
        self.assertEqual(
            browser._extract_command_executable(r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --single-argument %1'),
            r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        )
        self.assertEqual(
            browser._extract_command_executable(r'C:\Yandex\browser.exe "%1"'),
            r'C:\Yandex\browser.exe',
        )

    def test_launch_prefers_default_chromium_browser_and_falls_back(self):
        from app.zakupki import browser
        engine = Mock()
        fake_ctx = Mock()
        engine.chromium.launch_persistent_context.side_effect = [
            RuntimeError('chrome missing'),
            fake_ctx,
        ]
        with patch.object(browser, '_browser_launch_candidates', return_value=[
            ('chrome', {'channel': 'chrome'}),
            ('msedge', {'channel': 'msedge'}),
        ]):
            ctx = browser._launch_browser_context(engine)
        self.assertIs(ctx, fake_ctx)
        self.assertEqual(engine.chromium.launch_persistent_context.call_count, 2)
        first_call = engine.chromium.launch_persistent_context.call_args_list[0]
        second_call = engine.chromium.launch_persistent_context.call_args_list[1]
        self.assertEqual(first_call.kwargs, {'headless': False, 'channel': 'chrome'})
        self.assertTrue(first_call.args[0].endswith('browser-profile-chrome'))
        self.assertEqual(second_call.kwargs, {'headless': False, 'channel': 'msedge'})
        self.assertTrue(second_call.args[0].endswith('browser-profile'))

    def test_non_chromium_default_browser_is_skipped(self):
        from app.zakupki import browser
        with patch('pathlib.Path.is_file', return_value=True):
            self.assertIsNone(browser._candidate_from_executable(r'C:\Program Files\Mozilla Firefox\firefox.exe'))
            self.assertEqual(
                browser._candidate_from_executable(r'C:\Users\User\AppData\Local\Yandex\YandexBrowser\Application\browser.exe'),
                ('yandex', {'executable_path': r'C:\Users\User\AppData\Local\Yandex\YandexBrowser\Application\browser.exe'}),
            )

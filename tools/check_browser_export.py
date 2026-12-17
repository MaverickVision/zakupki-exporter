"""Run one real procurement using the saved cursor and browser session."""
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from app.zakupki.client import ZakupkiClient
from app.zakupki.models import SearchFilters
from app.zakupki.scraper import ZakupkiScraper
from app.zakupki import browser

settings = json.loads((root / 'state/settings.json').read_text(encoding='utf-8'))
settings.update(max_results=1, search_mode='continue')
if '--sample' in sys.argv:
    settings['keywords'] = 'расчет режимов работы светофорных объектов'
client = ZakupkiClient()
client.browser_mode = True
scraper = ZakupkiScraper(root, client)
scraper.notify = lambda **values: print(values, flush=True)
try:
    result = scraper.run(SearchFilters.from_dict(settings), lambda text: print(text, flush=True))
    print('REPORT:', result.workbook_path, flush=True)
    print('ENTRIES:', len(result.entries), flush=True)
finally:
    def close():
        if browser._context:
            browser._context.close()
        if browser._engine:
            browser._engine.stop()
    browser._worker.submit(close).result()
    browser._worker.shutdown()

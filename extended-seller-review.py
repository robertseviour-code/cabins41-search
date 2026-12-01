"""Read-only seller review. Each invocation checks one seller and writes JSON evidence."""
import concurrent.futures
import datetime as dt
import json
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urljoin, urlsplit
from pathlib import Path
from lxml import html

SOURCES = {
    'aquotic': ('https://www.aquotic.com/es-es/', r'/es-es/.*(?:crucer|oferta)'),
    'seereisen': ('https://www.seereisen.de/kreuzfahrt-themen/singles-alleinreisende', r'^/kreuzfahrt-routen/'),
    'ehoi': ('https://www.e-hoi.de/single-kreuzfahrten.html?personen=1&theme=23', r'^/(?:fluss)?kreuzfahrt/'),
    'kreuzfahrtberater': ('https://www.kreuzfahrtberater.de/single-kreuzfahrt', r'kreuzfahrt'),
    'cruise118': ('https://www.cruise118.com/cruise-deals/single-passengers', r'^/cruise/'),
}
WORDS = re.compile(r'solo|single supplement|einzelkabine|einzelzuschlag|alleinbenutzung|suplemento individual', re.I)
def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(request, timeout=16) as result:
        return result.url, html.fromstring(result.read(), parser=html.HTMLParser(encoding='utf-8'))

def clean(node):
    return ' '.join(node.text_content().split())

def price(text):
    match = re.search(r'£\s*([\d,]+)(?![\d.])', text)
    return int(match[1].replace(',', '')) if match else None

def cruise_pairs(doc):
    pairs = []
    for section in doc.xpath('//*[contains(@class,"pricing-segment") and @id]'):
        segment = section.get('id')
        if not segment.endswith('Solo'):
            continue
        doubles = section.getparent().xpath('./*[@id=$tier]', tier=segment[:-4]+'2P')
        if len(doubles) != 1:
            continue
        def fares(node, kind):
            values = {}
            for box in node.xpath('.//div[@class="cabin-box"]'):
                prices = box.xpath('.//div[@class=$kind]//*[contains(@class,"cabin-current-price")]', kind=kind)
                label = clean(box).split()[0].casefold()
                if len(prices) == 1 and (amount := price(clean(prices[0]))):
                    values[label] = amount
            return values
        singles = fares(section, 'totalPrice')
        shared = fares(doubles[0], 'perPersonPrice')
        pairs.extend((segment, cabin, amount, shared[cabin]) for cabin, amount in singles.items() if cabin in shared)
    return pairs

def check(url, source):
    report = {'url': url}
    try:
        final, doc = fetch(url)
        report['resolved_url'] = final
        report['outcome'] = 'insufficient comparable fare evidence'
        report['title'] = doc.xpath('string(//h1)').strip()
        if source == 'cruise118':
            header = doc.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," banner-caption ")]')
            summary = clean(header[0]) if header else ''
            match = re.search(r'\b(\d{1,2} [A-Za-z]{3} 20\d{2})\b', summary)
            # The displayed ship sits between the itinerary and region in the banner.
            ship = ''
            for node in (header[0].xpath('.//*') if header else []):
                direct = ' '.join(' '.join(node.xpath('./text()')).split()).strip()
                if direct.endswith('|') and len(direct) < 70:
                    ship = direct.rstrip('| ').strip()
            report['banner'] = summary[:450]
            if not match or not ship or 'solo' not in summary.casefold():
                report['outcome'] = 'ship, departure or solo wording unresolved'
            else:
                date = dt.datetime.strptime(match[1], '%d %b %Y').date().isoformat()
                report.update(ship=ship, date=date)
                pairs = cruise_pairs(doc)
                eligible = [p for p in pairs if p[0]=='CoSolo' and 2*p[2]<=3*p[3]]
                if eligible:
                    tier, cabin, solo, shared = min(eligible, key=lambda p:p[2])
                    report.update(outcome='qualifies', currency='GBP', tier=tier, cabin=cabin, solo=solo, sharing=shared)
                elif any(p[0]=='CoSolo' for p in pairs):
                    report['outcome'] = 'supplement above 50%'
        else:
            report['solo_evidence'] = [clean(n)[:350] for n in doc.xpath('//main//p | //main//tr | //article//p') if WORDS.search(clean(n))][:8]
    except (urllib.error.URLError, ValueError, OSError) as exc:
        report.update(outcome='access failure', error=str(exc))
        if isinstance(exc, urllib.error.HTTPError):
            report['http_status'] = exc.code
    return report

def main(source):
    seed, pattern = SOURCES[source]
    report = {'source': source, 'seed': seed, 'entries': []}
    target = Path(source + '-seller-review.json')
    try:
        base, doc = fetch(seed)
        links = {}
        for value in doc.xpath('//a[@href]/@href'):
            url = urljoin(base, value).split('#')[0]
            parts = urlsplit(url)
            if parts.hostname != urlsplit(base).hostname or url == base or not re.search(pattern, parts.path, re.I):
                continue
            query = parse_qs(parts.query)
            if source == 'cruise118' and query.get('passengers') != ['1']:
                continue
            if source == 'seereisen' and query.get('adults') != ['1']:
                continue
            links[url] = None
        report['discovered'] = len(links)
        # Process in small batches and preserve progress after each batch.
        urls = list(links)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            for index in range(0, len(urls), 6):
                batch = list(executor.map(lambda url: check(url, source), urls[index:index+6]))
                report['entries'].extend(batch)
                target.write_text(json.dumps(report, ensure_ascii=False, indent=2))
                if any(row.get('http_status') in (403, 429) for row in batch):
                    report['unchecked_after_access_failure'] = urls[index+6:]
                    break
                time.sleep(1)
    except (urllib.error.URLError, ValueError, OSError) as exc:
        report['seed_failure'] = str(exc)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    from collections import Counter
    print(source, report.get('discovered', 0), Counter(x['outcome'] for x in report['entries']), report.get('seed_failure',''), flush=True)
if __name__ == '__main__':
    main(sys.argv[1])

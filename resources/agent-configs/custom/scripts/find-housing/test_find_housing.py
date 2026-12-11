import asyncio
import builtins
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import types
from dataclasses import asdict
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import aiohttp
import pytest
from aiohttp import web

import find_housing as fh

FIXTURE = Path(__file__).parent / 'fixtures' / 'search_sf.html'
STATIC_FIXTURE = Path(__file__).parent / 'fixtures' / 'search_sf_static.html'
POSTING_FIXTURE = Path(__file__).parent / 'fixtures' / 'posting_sf.html'
REALTOR_FIXTURE = Path(__file__).parent / 'fixtures' / 'realtor_search_sf.json'
ZILLOW_FIXTURE = Path(__file__).parent / 'fixtures' / 'zillow_search_sf.html'
EMPTY_PAGE = '<html><body><ul class="cl-static-search-results"></ul></body></html>'
BLOCKED_PAGE = (
    '<html><head><title>blocked</title></head><body>'
    '<h1>This IP has been automatically blocked</h1><p>Please complete the challenge to continue.</p>'
    '</body></html>'
)


NO_BODY_PAGE = '<html><body><p>This posting has been deleted.</p></body></html>'
DETAIL_SEARCH_PAGE = (
    '<html><body><ul class="cl-static-search-results">'
    '<li class="cl-static-search-result"><a href="/post/1"><span class="title">Sunny 2br 1ba</span></a>'
    '<span class="price">$2,850</span></li>'
    '<li class="cl-static-search-result"><a href="/post/2"><span class="title">Studio near park</span></a>'
    '<span class="price">$1,900</span></li>'
    '<li class="cl-static-search-result"><a href="/post/3"><span class="title">Loft 1bd</span></a>'
    '<span class="price">$2,100</span></li>'
    '<li class="cl-static-search-result"><span class="price">$1,000</span></li>'
    '</ul></body></html>'
)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv('XDG_CACHE_HOME', raising=False)
    monkeypatch.delenv('XDG_DATA_HOME', raising=False)
    return home


@pytest.fixture
def real_default() -> tuple[str, ...]:
    """Request this to keep the script's real default source."""
    return fh.DEFAULT_SOURCES


@pytest.fixture(autouse=True)
def craigslist_default(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Craigslist tests below predate --source and search through the default source."""
    if 'real_default' not in request.fixturenames:
        monkeypatch.setattr(fh, 'DEFAULT_SOURCES', ('craigslist',))


@pytest.fixture
def sf_html() -> str:
    return FIXTURE.read_text(encoding='utf-8')


@pytest.fixture
def static_html() -> str:
    return STATIC_FIXTURE.read_text(encoding='utf-8')


@pytest.fixture
def serve_html():
    servers = []

    def serve(html: str) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = html.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f'http://127.0.0.1:{server.server_address[1]}/search/apa'

    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def serve_routes():
    servers = []

    def serve(routes: dict[str, tuple]) -> tuple[str, list[str]]:
        hits: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                status, html, *rest = routes.get(self.path, (404, 'not found'))
                if rest:
                    time.sleep(rest[0])
                body = html.encode('utf-8')
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f'http://127.0.0.1:{server.server_address[1]}', hits

    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def fake_search(monkeypatch: pytest.MonkeyPatch, sf_html: str) -> None:
    async def fake_fetch(session, url):
        return sf_html

    monkeypatch.setattr(fh, 'fetch_search_page', fake_fetch)


def _fake_html(monkeypatch: pytest.MonkeyPatch, html: str) -> None:
    async def fake_fetch(session, url):
        return html

    monkeypatch.setattr(fh, 'fetch_search_page', fake_fetch)


def _free_local_url() -> str:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    return f'http://127.0.0.1:{port}/search/apa'


def _fetch_from_server(handler, timeout: float = 5) -> str:
    async def go() -> str:
        app = web.Application()
        app.router.add_get('/search/apa', handler)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        port = runner.addresses[0][1]
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
                return await fh.fetch_search_page(session, f'http://127.0.0.1:{port}/search/apa')
        finally:
            await runner.cleanup()

    return asyncio.run(go())


# URL building

def test_build_search_url_with_all_filters():
    url = fh.build_search_url(
        'san francisco',
        max_rent=3000,
        min_bedrooms=1,
        max_bedrooms=2,
        min_bathrooms=1,
        max_bathrooms=2,
        query='dog friendly',
    )
    assert url == (
        'https://sfbay.craigslist.org/search/apa?max_price=3000&min_bedrooms=1&max_bedrooms=2'
        '&min_bathrooms=1&max_bathrooms=2&query=dog+friendly&availabilityMode=0&sale_date=all+dates&sort=date'
    )


def test_build_search_url_without_filters_has_only_defaults():
    url = fh.build_search_url('san francisco')
    assert url == 'https://sfbay.craigslist.org/search/apa?availabilityMode=0&sale_date=all+dates&sort=date'


def test_build_search_url_formats_fractional_bathrooms():
    url = fh.build_search_url('boston', min_bathrooms=1.5)
    assert parse_qs(urlparse(url).query)['min_bathrooms'] == ['1.5']


@pytest.mark.parametrize(
    'filters',
    [{'max_rent': 0}, {'min_bedrooms': 0}, {'max_bedrooms': -1}, {'min_bathrooms': 0}, {'max_bathrooms': 0}],
)
def test_build_search_url_ignores_non_positive_filters(filters):
    url = fh.build_search_url('boston', **filters)
    assert url == 'https://boston.craigslist.org/search/apa?availabilityMode=0&sale_date=all+dates&sort=date'


def test_query_is_url_encoded_and_cannot_inject_parameters():
    url = fh.build_search_url('san francisco', query='cats&max_price=1 pets')
    params = parse_qs(urlparse(url).query)
    assert params['query'] == ['cats&max_price=1 pets']
    assert 'max_price' not in params


@pytest.mark.parametrize(
    ('city', 'subdomain'),
    [
        ('san francisco', 'sfbay'),
        ('San Francisco', 'sfbay'),
        ('  new   york ', 'newyork'),
        ('st. louis', 'stlouis'),
        ('Smallville', 'smallville'),
        ('Big   Town', 'bigtown'),
        ('weird/../city', 'weirdcity'),
    ],
)
def test_city_mapping_and_fallback(city, subdomain):
    assert fh.craigslist_subdomain(city) == subdomain


# Parsing

def test_parse_returns_structured_listings(sf_html):
    listings = fh.parse_search_results(sf_html, limit=5)

    assert len(listings) == 5
    assert listings[0] == fh.Listing(
        source='craigslist',
        title='Sunny 1BR in the Mission, dog friendly',
        url='https://sfbay.craigslist.org/sfc/apa/d/san-francisco-sunny-1br-in-the-mission/7701234567.html',
        rent=2850,
        location='Mission District',
        bedrooms=1,
        bathrooms=None,
        sqft=700,
        body=None,
    )


def test_parse_extracts_bedrooms_and_fractional_bathrooms(sf_html):
    listings = fh.parse_search_results(sf_html, limit=10)
    by_title = {listing.title: listing for listing in listings}

    bright = by_title['Bright 2 bed/1 bath near Golden Gate Park']
    assert (bright.rent, bright.bedrooms, bright.bathrooms, bright.location) == (3400, 2, 1.0, 'Inner Sunset')

    top_floor = by_title['Top-floor 2BR with views']
    assert (top_floor.bedrooms, top_floor.bathrooms, top_floor.rent) == (2, 1.5, 2600)

    spacious = by_title['Spacious 3br house with yard, 2.5 baths']
    assert (spacious.bedrooms, spacious.bathrooms, spacious.location) == (3, 2.5, 'Daly City')


def test_parse_studio_counts_as_zero_bedrooms(sf_html):
    listings = fh.parse_search_results(sf_html, limit=10)
    studio = next(listing for listing in listings if listing.title == 'Cozy studio, pets ok')
    assert (studio.bedrooms, studio.bathrooms, studio.rent) == (0, None, 1995)


def test_parse_malformed_card_keeps_listing_with_none_fields(sf_html):
    listings = fh.parse_search_results(sf_html, limit=10)
    malformed = next(listing for listing in listings if listing.title.startswith('Malformed card'))
    assert malformed.url is None
    assert malformed.rent is None
    assert malformed.location is None


@pytest.mark.parametrize(('limit', 'expected'), [(3, 3), (50, 8)])
def test_parse_respects_limit_and_returns_all_when_limit_is_larger(sf_html, limit, expected):
    assert len(fh.parse_search_results(sf_html, limit=limit)) == expected


def test_parse_page_without_cards_returns_empty_list():
    assert fh.parse_search_results(EMPTY_PAGE, limit=10) == []


def test_static_markup_parses_every_field(static_html):
    listings = fh.parse_search_results(static_html, limit=10)
    assert len(listings) == 8
    assert listings[0] == fh.Listing(
        source='craigslist',
        title='Modern 2bd/1ba loft in SoMa',
        url='https://sfbay.craigslist.org/sfc/apa/d/san-francisco-modern-2bd-loft/7711000001.html',
        rent=3600,
        location='Hayes Valley',
        bedrooms=2,
        bathrooms=1.0,
        body=None,
    )


def test_static_markup_location_from_multiline_block(static_html):
    listings = fh.parse_search_results(static_html, limit=10)
    bright = next(listing for listing in listings if listing.title.startswith('Bright 2 bed'))
    assert bright.location == 'Inner Sunset'


def test_static_markup_malformed_card_has_none_fields(static_html):
    listings = fh.parse_search_results(static_html, limit=10)
    malformed = next(listing for listing in listings if listing.title.startswith('Malformed card'))
    assert malformed.url is None
    assert malformed.rent is None
    assert malformed.location is None
    assert malformed.bedrooms is None
    assert malformed.bathrooms is None


@pytest.mark.parametrize(
    ('title', 'bedrooms', 'bathrooms'),
    [
        ('Modern 2bd/1ba loft in SoMa', 2, 1.0),
        ('Bright 2 bed/1 bath near Golden Gate Park', 2, 1.0),
        ('Charming 3 bedroom house, 2.5 baths', 3, 2.5),
        ('Top-floor 2BR with views, 1.5 ba', 2, 1.5),
        ('Airy 1 bedroom apt, 1 bath', 1, 1.0),
        ('Cozy studio, pets ok', 0, None),
        ('Sunny unit near BART, shared bath', None, None),
    ],
)
def test_static_markup_title_fallback_parses_bedroom_and_bathroom_variants(static_html, title, bedrooms, bathrooms):
    listings = fh.parse_search_results(static_html, limit=10)
    listing = next(item for item in listings if item.title == title)
    assert (listing.bedrooms, listing.bathrooms) == (bedrooms, bathrooms)


@pytest.mark.parametrize(
    ('title', 'bedrooms', 'bathrooms'),
    [
        ('Sunny 1-bedroom apt', 1, None),
        ('2-bed 2-bath condo', 2, 2.0),
        ('2 bdrm 1 bth', 2, 1.0),
        ('4bdrm', 4, None),
        ('1BR1BA', 1, 1.0),
        ('2bd2ba', 2, 2.0),
    ],
)
def test_title_fallback_parses_hyphenated_and_run_together_tokens(title, bedrooms, bathrooms):
    html = (
        '<ul class="cl-static-search-results"><li class="cl-static-search-result">'
        f'<a href="https://example.com/listing"><div class="title">{title}</div></a>'
        '</li></ul>'
    )
    listing = fh.parse_search_results(html, limit=1)[0]
    assert (listing.bedrooms, listing.bathrooms) == (bedrooms, bathrooms)


def test_title_fallback_does_not_parse_studio_city_location_as_studio():
    html = (
        '<ul class="cl-static-search-results"><li class="cl-static-search-result">'
        '<a href="https://example.com/listing"><div class="title">Nice apartment</div>'
        '<div class="location">Studio City</div></a>'
        '</li></ul>'
    )
    listing = fh.parse_search_results(html, limit=1)[0]
    assert (listing.bedrooms, listing.bathrooms, listing.location) == (None, None, 'Studio City')


# Output formats

def test_format_table_has_header_and_rows(sf_html):
    table = fh.format_table(fh.parse_search_results(sf_html, limit=2))
    lines = table.splitlines()
    assert lines[0].startswith('#')
    assert 'RENT' in lines[0]
    assert '$2,850' in lines[1]
    assert len(lines) == 3


def test_format_table_empty_message():
    assert fh.format_table([]) == 'No listings found.'


def test_format_json_top_level_shape(sf_html):
    listings = fh.parse_search_results(sf_html, limit=2)
    payload = json.loads(fh.format_json('san francisco', listings))
    assert payload['city'] == 'san francisco'
    assert payload['count'] == 2
    assert set(payload['listings'][0]) == LISTING_KEYS


# CLI

def test_check_args_prints_namespace_without_network(monkeypatch, capsys):
    async def no_network(args):
        raise AssertionError('network access attempted')

    monkeypatch.setattr(fh, 'run_search', no_network)
    assert fh.main(['--city', 'san francisco', '--max-rent', '3000', '--check-args']) == 0

    namespace = json.loads(capsys.readouterr().out)
    assert namespace['city'] == 'san francisco'
    assert namespace['max_rent'] == 3000
    assert namespace['limit'] == 1000
    assert namespace['format'] == 'table'
    assert namespace['check_args'] is True


def test_json_output_parses_and_count_matches_listings(fake_search, capsys):
    assert fh.main(['--city', 'san francisco', '--limit', '5', '--format', 'json']) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload['count'] == len(payload['listings']) == 5
    assert payload['listings'][0]['rent'] == 2850


def test_table_output_is_default(fake_search, capsys):
    assert fh.main(['--city', 'san francisco']) == 0

    out = capsys.readouterr().out
    assert 'RENT' in out
    assert '$2,850' in out
    assert not out.lstrip().startswith('{')


def test_limit_larger_than_results_returns_all(fake_search, capsys):
    assert fh.main(['--city', 'san francisco', '--limit', '50', '--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out)['count'] == 8


def test_zero_results_exits_zero_with_empty_json(monkeypatch, capsys):
    _fake_html(monkeypatch, EMPTY_PAGE)
    assert fh.main(['--city', 'san francisco', '--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out) == {
        'city': 'san francisco', 'page': 1, 'next_page': None, 'count': 0, 'listings': [],
    }


def test_zero_results_table_message(monkeypatch, capsys):
    _fake_html(monkeypatch, EMPTY_PAGE)
    assert fh.main(['--city', 'san francisco']) == 0
    assert capsys.readouterr().out.strip() == 'No listings found.'


def test_missing_city_exits_2(capsys):
    with pytest.raises(SystemExit) as exc:
        fh.main([])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    'argv',
    [
        ['--city', 'x', '--limit', '-1'],
        ['--city', 'x', '--page', '0'],
        ['--city', 'x', '--limit', '0', '--page', '2'],
        ['--city', 'x', '--max-listings', '5'],
        ['--city', 'x', '--min-bedrooms', '3', '--max-bedrooms', '1'],
        ['--city', 'x', '--min-bathrooms', '3', '--max-bathrooms', '1'],
        ['--city', '   ', '--check-args'],
        ['--city', '///', '--check-args'],
        ['--city', 'x', '--format', 'xml'],
        ['--city', 'x', '--max-rent', 'abc'],
    ],
)
def test_invalid_arguments_exit_2(argv):
    with pytest.raises(SystemExit) as exc:
        fh.main(argv)
    assert exc.value.code == 2


def test_connection_refused_exits_1_with_empty_stdout(monkeypatch, capsys):
    url = _free_local_url()
    monkeypatch.setattr(fh, 'build_search_url', lambda *args, **kwargs: url)

    assert fh.main(['--city', 'san francisco']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'error:' in captured.err


# Network failure handling

def test_connection_refused_raises_fetch_error():
    async def go():
        async with aiohttp.ClientSession() as session:
            await fh.fetch_search_page(session, _free_local_url())

    with pytest.raises(fh.FetchError):
        asyncio.run(go())


def test_http_500_raises_fetch_error():
    async def server_error(request):
        return web.Response(status=500, text='boom')

    with pytest.raises(fh.FetchError):
        _fetch_from_server(server_error)


def test_empty_response_raises_fetch_error():
    async def empty(request):
        return web.Response(text='   ')

    with pytest.raises(fh.FetchError, match='empty response'):
        _fetch_from_server(empty)


def test_invalid_response_encoding_raises_fetch_error():
    async def invalid_encoding(request):
        return web.Response(body=b'\xff', content_type='text/html', charset='utf-8')

    with pytest.raises(fh.FetchError, match='decode'):
        _fetch_from_server(invalid_encoding)


def test_timeout_raises_fetch_error():
    async def slow(request):
        await asyncio.sleep(1)
        return web.Response(text=EMPTY_PAGE)

    with pytest.raises(fh.FetchError):
        _fetch_from_server(slow, timeout=0.2)


def test_successful_fetch_returns_html(sf_html):
    async def ok(request):
        return web.Response(text=sf_html)

    assert _fetch_from_server(ok) == sf_html


def test_blocked_page_raises_fetch_error():
    async def blocked(request):
        return web.Response(text=BLOCKED_PAGE, content_type='text/html')

    with pytest.raises(fh.FetchError, match='unexpected page markup'):
        _fetch_from_server(blocked)


def test_empty_results_container_is_a_valid_page():
    async def empty(request):
        return web.Response(text=EMPTY_PAGE, content_type='text/html')

    assert fh.parse_search_results(_fetch_from_server(empty), limit=10) == []


def test_blocked_page_cli_exits_1_with_empty_stdout(serve_html, monkeypatch, capsys):
    url = serve_html(BLOCKED_PAGE)
    monkeypatch.setattr(fh, 'build_search_url', lambda *args, **kwargs: url)

    assert fh.main(['--city', 'san francisco', '--format', 'json']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'unexpected page markup' in captured.err


def test_empty_results_container_cli_exits_0_with_count_zero(serve_html, monkeypatch, capsys):
    url = serve_html(EMPTY_PAGE)
    monkeypatch.setattr(fh, 'build_search_url', lambda *args, **kwargs: url)

    assert fh.main(['--city', 'san francisco', '--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out)['count'] == 0


# Posting details utilities and validation

SEARCH_URL = 'https://sfbay.craigslist.org/search/apa'


@pytest.mark.parametrize(
    'url',
    [
        'https://sfbay.craigslist.org/sfc/apa/1.html',
        'https://SFBAY.CRAIGSLIST.ORG/sfc/apa/1.html',
        'https://sfbay.craigslist.org:443/sfc/apa/1.html',
        'https://other.craigslist.org/apa/1.html',
        'https://craigslist.org/apa/1.html',
    ],
)
def test_is_valid_detail_url_accepts_craigslist_hosts(url):
    assert fh.is_valid_detail_url(url, SEARCH_URL)


@pytest.mark.parametrize(
    'url',
    [
        'https://evil.com/apa/1.html',
        'https://evilcraigslist.org/apa/1.html',
        'https://sfbay.craigslist.org.evil.com/apa/1.html',
        'http://169.254.169.254/latest/meta-data',
        'http://127.0.0.1:1234/post/1',
        'file:///etc/passwd',
        'javascript:alert(1)',
        'https://sfbay.craigslist.org:8443/apa/1.html',
        'https://sfbay.craigslist.org:99999/apa/1.html',
        'https://user:pw@sfbay.craigslist.org/apa/1.html',
        'https://sfbay.craigslist.org@evil.com/apa/1.html',
        'https://evil.com\\@sfbay.craigslist.org/apa/1.html',
        'https://[::1/apa/1.html',
        '',
    ],
)
def test_is_valid_detail_url_rejects_unsafe_urls(url):
    assert not fh.is_valid_detail_url(url, SEARCH_URL)


def test_is_valid_detail_url_allows_only_search_origin_for_local_server():
    search_url = 'http://127.0.0.1:1234/search/apa'
    assert fh.is_valid_detail_url('http://127.0.0.1:1234/post/1', search_url)
    assert not fh.is_valid_detail_url('http://127.0.0.1:4321/post/1', search_url)
    assert not fh.is_valid_detail_url('http://localhost:1234/post/1', search_url)


@pytest.mark.parametrize(
    ('posting', 'expected'),
    [
        ('Sentence 1. <b>Bold</b> and <i>italic</i>.<br>Line 2.', 'Sentence 1. Bold and italic.\nLine 2.'),
        ('Intro text<p>Para one</p>tail', 'Intro text\nPara one\ntail'),
        ('Rent is\n  <b>$2,850</b>   per\nmonth.', 'Rent is $2,850 per month.'),
    ],
)
def test_fetch_posting_body_formats_inline_and_block_text(serve_routes, posting, expected):
    base, _ = serve_routes({'/post/1': (200, f'<section id="postingbody">{posting}</section>')})
    assert _fetch_body(base, '/post/1') == expected


# Posting details

def _fetch_body(base_url: str, path: str, timeout: float = 5) -> str | None:
    async def go():
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            return await fh.fetch_posting_body(session, base_url + path)

    return asyncio.run(go())


def _run_details(monkeypatch, serve_routes, routes, argv, search_html=DETAIL_SEARCH_PAGE):
    base, hits = serve_routes({'/search/apa': (200, search_html), **routes})
    monkeypatch.setattr(fh, 'build_search_url', lambda *args, **kwargs: f'{base}/search/apa')
    return fh.main(['--city', 'san francisco', *argv]), hits


def _post_hits(hits: list[str]) -> list[str]:
    return sorted(hit for hit in hits if hit.startswith('/post/'))


def _search_page(hrefs: list[str]) -> str:
    cards = ''.join(
        f'<li class="cl-static-search-result"><a href="{href}"><span class="title">Listing {index}</span></a>'
        f'<span class="price">${1000 + index}</span></li>'
        for index, href in enumerate(hrefs, start=1)
    )
    return f'<html><body><ul class="cl-static-search-results">{cards}</ul></body></html>'


def _record_gets(monkeypatch) -> list[str]:
    requested: list[str] = []
    original = fh._get_text

    async def recording(session, url):
        requested.append(url)
        return await original(session, url)

    monkeypatch.setattr(fh, '_get_text', recording)
    return requested


def test_fetch_posting_body_returns_clean_text(serve_routes):
    base, _ = serve_routes({'/post/1': (200, POSTING_FIXTURE.read_text(encoding='utf-8'))})
    assert _fetch_body(base, '/post/1') == (
        'Bright top-floor unit with hardwood floors and a renovated kitchen.\n'
        'Laundry in building. Dog friendly, cats welcome with deposit.\n'
        'Available November 1. Street parking only.'
    )


def test_fetch_posting_body_missing_element_is_none(serve_routes):
    base, _ = serve_routes({'/post/1': (200, NO_BODY_PAGE)})
    assert _fetch_body(base, '/post/1') is None


def test_fetch_posting_body_empty_element_is_none(serve_routes):
    base, _ = serve_routes({'/post/1': (200, '<section id="postingbody">   </section>')})
    assert _fetch_body(base, '/post/1') is None


def test_fetch_posting_body_http_error_raises_fetch_error(serve_routes):
    base, _ = serve_routes({'/post/1': (500, 'boom')})
    with pytest.raises(fh.FetchError, match='failed'):
        _fetch_body(base, '/post/1')


def test_fetch_posting_body_timeout_raises_fetch_error(serve_routes):
    base, _ = serve_routes({'/post/1': (200, POSTING_FIXTURE.read_text(encoding='utf-8'), 1)})
    with pytest.raises(fh.FetchError):
        _fetch_body(base, '/post/1', timeout=0.2)


def test_details_json_adds_body_per_listing(monkeypatch, serve_routes, capsys):
    posting = POSTING_FIXTURE.read_text(encoding='utf-8')
    code, hits = _run_details(
        monkeypatch,
        serve_routes,
        {'/post/1': (200, posting), '/post/2': (200, NO_BODY_PAGE), '/post/3': (200, posting)},
        ['--details', '--format', 'json'],
    )

    assert code == 0
    listings = json.loads(capsys.readouterr().out)['listings']
    assert len(listings) == 4
    assert listings[0]['body'].startswith('Bright top-floor unit')
    assert listings[1]['body'] is None
    assert listings[2]['body'].startswith('Bright top-floor unit')
    assert listings[3]['body'] is None
    assert _post_hits(hits) == ['/post/1', '/post/2', '/post/3']


def test_details_limit_caps_detail_requests(monkeypatch, serve_routes, capsys):
    posting = POSTING_FIXTURE.read_text(encoding='utf-8')
    code, hits = _run_details(
        monkeypatch,
        serve_routes,
        {'/post/1': (200, posting), '/post/2': (200, posting), '/post/3': (200, posting)},
        ['--details', '--limit', '2', '--format', 'json'],
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload['count'], payload['next_page']) == (2, 2)
    assert _post_hits(hits) == ['/post/1', '/post/2', '/post/3']


def test_without_details_flag_no_posting_requests(monkeypatch, serve_routes, capsys):
    code, hits = _run_details(
        monkeypatch,
        serve_routes,
        {'/post/1': (200, POSTING_FIXTURE.read_text(encoding='utf-8'))},
        ['--format', 'json'],
    )

    assert code == 0
    assert _post_hits(hits) == []
    assert all(listing['body'] is None for listing in json.loads(capsys.readouterr().out)['listings'])


def test_details_table_prints_bodies_below_table(monkeypatch, serve_routes, capsys):
    code, _ = _run_details(
        monkeypatch,
        serve_routes,
        {
            '/post/1': (200, POSTING_FIXTURE.read_text(encoding='utf-8')),
            '/post/2': (200, NO_BODY_PAGE),
            '/post/3': (200, POSTING_FIXTURE.read_text(encoding='utf-8')),
        },
        ['--details'],
    )

    out = capsys.readouterr().out
    assert code == 0
    assert out.startswith('#')
    assert '[1] Sunny 2br 1ba' in out
    assert 'Dog friendly, cats welcome with deposit.' in out
    assert '[2] Studio near park\n(no posting body found)' in out


def test_details_http_error_exits_1_with_empty_stdout(monkeypatch, serve_routes, capsys):
    code, _ = _run_details(
        monkeypatch,
        serve_routes,
        {'/post/1': (200, POSTING_FIXTURE.read_text(encoding='utf-8')), '/post/2': (500, 'boom')},
        ['--details', '--format', 'json'],
    )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ''
    assert 'error:' in captured.err


def test_details_timeout_exits_1_with_empty_stdout(monkeypatch, serve_routes, capsys):
    monkeypatch.setattr(fh, 'REQUEST_TIMEOUT_SECONDS', 0.2)
    posting = POSTING_FIXTURE.read_text(encoding='utf-8')
    code, _ = _run_details(
        monkeypatch,
        serve_routes,
        {f'/post/{index}': (200, posting, 1) for index in range(1, 4)},
        ['--details', '--format', 'json'],
    )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ''
    assert 'error:' in captured.err
    assert 'TimeoutError' in captured.err


def test_details_concurrency_is_bounded(monkeypatch, fake_search, capsys):
    in_flight = 0
    peak = 0

    async def fake_body(session, url):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return 'body'

    monkeypatch.setattr(fh, 'fetch_posting_body', fake_body)

    assert fh.main(['--city', 'san francisco', '--details', '--format', 'json']) == 0
    listings = json.loads(capsys.readouterr().out)['listings']
    assert peak == fh.DETAIL_CONCURRENCY
    assert {listing['body'] for listing in listings} <= {'body', None}
    assert any(listing['body'] == 'body' for listing in listings)


def test_details_skips_off_domain_hrefs_without_any_request(monkeypatch, serve_routes, capsys):
    posting = POSTING_FIXTURE.read_text(encoding='utf-8')
    search_html = _search_page(
        [
            '/post/1',
            'https://evil.example/p',
            '//evil.example/p',
            'http://169.254.169.254/latest/meta-data',
            'https://evil.example\\@sfbay.craigslist.org/p',
        ]
    )
    base, hits = serve_routes({'/search/apa': (200, search_html), '/post/1': (200, posting)})
    monkeypatch.setattr(fh, 'build_search_url', lambda *args, **kwargs: f'{base}/search/apa')
    requested = _record_gets(monkeypatch)

    assert fh.main(['--city', 'san francisco', '--details', '--format', 'json']) == 0

    captured = capsys.readouterr()
    listings = json.loads(captured.out)['listings']
    assert [listing['body'] is not None for listing in listings] == [True, False, False, False, False]
    assert _post_hits(hits) == ['/post/1']
    assert requested == [f'{base}/search/apa', f'{base}/post/1']
    assert captured.err.count('skipping invalid detail URL') == 4


def test_details_queued_postings_are_not_requested_after_first_failure(monkeypatch, serve_routes, capsys):
    posting = POSTING_FIXTURE.read_text(encoding='utf-8')
    search_html = _search_page([f'/post/{index}' for index in range(1, 8)])
    routes = {'/post/1': (500, 'boom'), **{f'/post/{index}': (200, posting, 1) for index in range(2, 8)}}
    code, hits = _run_details(monkeypatch, serve_routes, routes, ['--details', '--format', 'json'], search_html)

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ''
    assert 'error:' in captured.err
    assert set(_post_hits(hits)) <= {'/post/1', '/post/2', '/post/3', '/post/4'}
    assert '/post/1' in hits


def test_details_unexpected_error_exits_1_without_traceback(monkeypatch, fake_search, capsys):
    async def broken_body(session, url):
        raise RuntimeError('parser exploded')

    monkeypatch.setattr(fh, 'fetch_posting_body', broken_body)

    assert fh.main(['--city', 'san francisco', '--details', '--format', 'json']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'unexpected error while fetching postings' in captured.err
    assert 'Traceback' not in captured.err


# Bootstrap: deps-free entry points and uv re-exec

SCRIPT = Path(fh.__file__).resolve()


def _run_without_deps(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, '-I', '-S', str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_check_args_works_without_third_party_deps():
    result = _run_without_deps('--city', 'san francisco', '--max-rent', '3000', '--check-args')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['max_rent'] == 3000


def test_no_args_without_third_party_deps_exits_2_with_usage():
    result = _run_without_deps()
    assert result.returncode == 2
    assert result.stdout == ''
    assert 'usage:' in result.stderr
    assert '--city' in result.stderr


@pytest.fixture
def no_deps(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fh, 'aiohttp', None)
    monkeypatch.delenv(fh.UV_REEXEC_ENV, raising=False)


class _Completed:
    def __init__(self, returncode: int):
        self.returncode = returncode


def test_reexec_runs_script_under_uv_with_forwarded_argv(monkeypatch, no_deps):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return _Completed(0)

    monkeypatch.setattr(fh.subprocess, 'run', fake_run)

    argv = ['--city', 'austin', '--format', 'json']
    assert fh.main(argv) == 0

    cmd, kwargs = calls[0]
    assert cmd == ['uv', 'run', '--quiet', str(SCRIPT), *argv]
    assert kwargs['env'][fh.UV_REEXEC_ENV] == '1'


@pytest.mark.parametrize(('child_code', 'expected'), [(0, 0), (1, 1), (2, 1), (-9, 1)])
def test_reexec_maps_child_exit_codes(monkeypatch, no_deps, capsys, child_code, expected):
    monkeypatch.setattr(fh.subprocess, 'run', lambda cmd, **kwargs: _Completed(child_code))

    assert fh.reexec_with_uv(['--city', 'austin']) == expected
    captured = capsys.readouterr()
    assert captured.out == ''
    if child_code == 2:
        assert 'could not resolve aiohttp and beautifulsoup4 via uv run' in captured.err


def test_reexec_missing_uv_binary_exits_1(monkeypatch, no_deps, capsys):
    def missing_uv(cmd, **kwargs):
        raise FileNotFoundError(2, 'No such file or directory', 'uv')

    monkeypatch.setattr(fh.subprocess, 'run', missing_uv)

    assert fh.main(['--city', 'austin']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'uv could not start' in captured.err


def test_reexec_guard_prevents_loop(monkeypatch, no_deps, capsys):
    def must_not_run(cmd, **kwargs):
        raise AssertionError('uv must not be re-invoked when the guard is set')

    monkeypatch.setattr(fh.subprocess, 'run', must_not_run)
    monkeypatch.setenv(fh.UV_REEXEC_ENV, '1')

    assert fh.main(['--city', 'austin']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'unavailable even under uv run' in captured.err


def test_check_args_does_not_reexec(monkeypatch, no_deps, capsys):
    def must_not_run(cmd, **kwargs):
        raise AssertionError('--check-args must not invoke uv')

    monkeypatch.setattr(fh.subprocess, 'run', must_not_run)

    assert fh.main(['--city', 'austin', '--check-args']) == 0
    assert json.loads(capsys.readouterr().out)['city'] == 'austin'


def test_main_without_argv_forwards_sys_argv(monkeypatch, no_deps):
    calls = []
    monkeypatch.setattr(fh.subprocess, 'run', lambda cmd, **kwargs: calls.append(cmd) or _Completed(0))
    monkeypatch.setattr(sys, 'argv', ['find_housing.py', '--city', 'boston', '--format', 'json'])

    assert fh.main() == 0
    assert calls[0][-4:] == ['--city', 'boston', '--format', 'json']


# Config file: ~/.config/find_housing.cfg

CONFIG_SAMPLE = (
    '[find_housing]\n'
    'city = san francisco\n'
    'max_rent = 3000\n'
    'min_bedrooms = 1\n'
    'max_bedrooms = 3\n'
    'min_bathrooms = 1\n'
    'max_bathrooms = 2.5\n'
    'query = dog friendly\n'
    'limit = 4\n'
    'details = no\n'
    'format = json\n'
)


def _write_config(home: Path, text: str) -> Path:
    path = home / '.config' / 'find_housing.cfg'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def _check_args(capsys, *argv: str) -> dict:
    assert fh.main([*argv, '--check-args']) == 0
    return json.loads(capsys.readouterr().out)


def _run_malformed(capsys, *argv: str) -> str:
    with pytest.raises(SystemExit) as exc:
        fh.main(list(argv))
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'Traceback' not in captured.err
    return captured.err


def test_config_path_is_under_home(isolated_home):
    assert fh.config_path() == str(isolated_home / '.config' / 'find_housing.cfg')


def test_missing_config_keeps_builtin_defaults(capsys):
    namespace = _check_args(capsys, '--city', 'austin')
    assert namespace['limit'] == 1000
    assert namespace['format'] == 'table'
    assert namespace['details'] is False
    assert namespace['max_rent'] is None
    assert namespace['query'] is None


def test_config_file_supplies_every_option(isolated_home, capsys):
    _write_config(isolated_home, CONFIG_SAMPLE)
    namespace = _check_args(capsys)
    expected = {
        'city': 'san francisco',
        'max_rent': 3000,
        'min_bedrooms': 1,
        'max_bedrooms': 3,
        'min_bathrooms': 1.0,
        'max_bathrooms': 2.5,
        'query': 'dog friendly',
        'limit': 4,
        'details': False,
        'format': 'json',
    }
    assert {key: namespace[key] for key in expected} == expected


def test_cli_options_override_config(isolated_home, capsys):
    _write_config(isolated_home, CONFIG_SAMPLE)
    namespace = _check_args(
        capsys, '--city', 'austin', '--max-rent', '2000', '--details', '--format', 'table',
        '--limit', '7', '--query', 'quiet street',
    )
    assert namespace['city'] == 'austin'
    assert namespace['max_rent'] == 2000
    assert namespace['details'] is True
    assert namespace['format'] == 'table'
    assert namespace['limit'] == 7
    assert namespace['query'] == 'quiet street'
    assert namespace['min_bedrooms'] == 1


def test_no_details_overrides_config_details_true(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = austin\ndetails = yes\n')
    assert _check_args(capsys)['details'] is True
    assert _check_args(capsys, '--no-details')['details'] is False


def test_config_provides_city_when_cli_omits_it(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = boston\n')
    assert _check_args(capsys)['city'] == 'boston'


def test_bare_command_without_city_anywhere_exits_2(capsys):
    with pytest.raises(SystemExit) as exc:
        fh.main([])
    assert exc.value.code == 2
    assert '--city is required' in capsys.readouterr().err


def test_config_without_city_and_no_cli_city_exits_2(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\nmax_rent = 2000\n')
    err = _run_malformed(capsys, '--check-args')
    assert '--city is required' in err


def test_config_query_empty_means_no_query(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = austin\nquery =\n')
    assert _check_args(capsys)['query'] is None


@pytest.mark.parametrize('line', ['city = "san francisco"', "city = 'san francisco'", 'city = san francisco # home',
                                  'city = "san francisco" ; home'])
def test_config_city_quotes_and_inline_comments(isolated_home, capsys, line):
    _write_config(isolated_home, f'[find_housing]\n{line}\n')
    city = _check_args(capsys)['city']
    assert city == 'san francisco'
    assert fh.craigslist_subdomain(city) == 'sfbay'


def test_config_query_and_format_quotes_and_punctuation(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = austin\nquery = "dog friendly"  # pets\nformat = "json"\n')
    namespace = _check_args(capsys)
    assert namespace['query'] == 'dog friendly'
    assert namespace['format'] == 'json'
    _write_config(isolated_home, '[find_housing]\ncity = austin\nquery = dog & cat\n')
    assert _check_args(capsys)['query'] == 'dog & cat'


def test_config_unmatched_quote_is_kept_literal(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = austin\nquery = "dog\n')
    assert _check_args(capsys)['query'] == '"dog'


@pytest.mark.parametrize(
    ('cfg', 'cli', 'expected'),
    [
        ('min_bedrooms = 3', ['--max-bedrooms', '2'], ('min_bedrooms = 3', '--max-bedrooms 2')),
        ('max_bedrooms = 1', ['--min-bedrooms', '2'], ('max_bedrooms = 1', '--min-bedrooms 2')),
        ('min_bathrooms = 2.5', ['--max-bathrooms', '1'], ('min_bathrooms = 2.5', '--max-bathrooms 1.0')),
        ('min_bedrooms = 1\nmax_bedrooms = 3', ['--max-bedrooms', '0'], ('min_bedrooms = 1', '--max-bedrooms 0')),
    ],
)
def test_cross_source_range_conflict_names_config_and_cli(isolated_home, capsys, cfg, cli, expected):
    path = _write_config(isolated_home, f'[find_housing]\ncity = austin\n{cfg}\n')
    err = _run_malformed(capsys, *cli)
    assert str(path) in err
    assert all(part in err for part in expected)
    assert 'must not exceed --' not in err


def test_cross_source_same_key_cli_wins_without_conflict(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = austin\nmin_bedrooms = 3\nmax_bedrooms = 4\n')
    namespace = _check_args(capsys, '--min-bedrooms', '1', '--max-bedrooms', '2')
    assert (namespace['min_bedrooms'], namespace['max_bedrooms']) == (1, 2)


def test_config_values_are_not_interpolated(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = austin\nquery = 100%% dog\n')
    assert _check_args(capsys)['query'] == '100%% dog'


@pytest.mark.parametrize(
    ('text', 'message'),
    [
        ('[find_housing\ncity = austin\n', 'invalid config file'),
        ('city = austin\n', 'invalid config file'),
        ('[find_housing]\ncity = austin\ncity = boston\n', 'invalid config file'),
        ('[DEFAULT]\ncity = austin\n[find_housing]\n', 'keys must be inside [find_housing]'),
        ('[find_housing]\ncity = austin\nmax_rents = 3\n', "unknown key 'max_rents'"),
        ('[other]\ncity = austin\n', 'unknown section [other]'),
        ('[find_housing]\ncity = austin\nmax_rent = lots\n', 'max_rent must be a number'),
        ('[find_housing]\ncity = austin\nmax_rent = -5\n', 'max_rent must be a non-negative number'),
        ('[find_housing]\ncity = austin\nmax_bathrooms = nan\n', 'max_bathrooms must be a non-negative number'),
        ('[find_housing]\ncity = austin\nlimit = -1\n', 'limit must be a non-negative number'),
        ('[find_housing]\ncity = austin\nmax_listings = 5\n', "unknown key 'max_listings'"),
        ('[find_housing]\ncity = austin\nmin_bedrooms = 3\nmax_bedrooms = 1\n', 'min_bedrooms must not exceed max_bedrooms'),
        ('[find_housing]\ncity = austin\ndetails = maybe\n', 'details must be yes/no'),
        ('[find_housing]\ncity = austin\nformat = xml\n', 'format must be one of table, json'),
        ('[find_housing]\ncity =   \n', 'city must not be empty'),
        ('[find_housing]\ncity = ///\n', 'city must contain at least one letter or digit'),
    ],
)
def test_malformed_config_exits_2_without_traceback(isolated_home, capsys, text, message):
    path = _write_config(isolated_home, text)
    err = _run_malformed(capsys, '--check-args')
    assert message in err
    assert str(path) in err
    assert err.count('error:') == 1


def test_config_path_that_is_a_directory_exits_2(isolated_home, capsys):
    (isolated_home / '.config' / 'find_housing.cfg').mkdir(parents=True)
    err = _run_malformed(capsys, '--city', 'austin', '--check-args')
    assert 'cannot read config' in err


def test_config_check_args_makes_no_network_call(isolated_home, monkeypatch, capsys):
    _write_config(isolated_home, CONFIG_SAMPLE)

    async def no_network(args):
        raise AssertionError('network access attempted')

    monkeypatch.setattr(fh, 'run_search', no_network)
    assert _check_args(capsys)['city'] == 'san francisco'


def test_config_options_apply_to_search_run(isolated_home, fake_search, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = san francisco\nlimit = 3\nformat = json\n')
    assert fh.main([]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['city'] == 'san francisco'
    assert payload['count'] == len(payload['listings']) == 3


def test_cli_format_json_overrides_config_table(isolated_home, fake_search, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = san francisco\nformat = table\n')
    assert fh.main(['--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out)['count'] > 0


def test_config_check_args_works_without_third_party_deps(isolated_home):
    _write_config(isolated_home, '[find_housing]\ncity = boston\nmax_rent = 2500\n')
    result = _run_without_deps('--check-args')
    assert result.returncode == 0, result.stderr
    namespace = json.loads(result.stdout)
    assert namespace['city'] == 'boston'
    assert namespace['max_rent'] == 2500


def test_malformed_config_without_deps_exits_2(isolated_home):
    _write_config(isolated_home, '[find_housing]\nmax_rent = lots\n')
    result = _run_without_deps('--city', 'austin', '--check-args')
    assert result.returncode == 2
    assert result.stdout == ''
    assert 'max_rent must be a number' in result.stderr
    assert 'Traceback' not in result.stderr


# Shared models

LISTING_KEYS = {
    'source', 'title', 'url', 'rent', 'bedrooms', 'bathrooms', 'sqft', 'property_type', 'location', 'body',
    'saved_at', 'watch',
}


def _criteria(*argv: str) -> fh.SearchCriteria:
    args = fh.build_parser().parse_args(['--city', 'denver', *argv])
    fh.apply_config(args, {})
    return fh.SearchCriteria.from_args(args)


def _json_run(capsys, *argv: str) -> dict:
    assert fh.main([*argv, '--format', 'json']) == 0
    return json.loads(capsys.readouterr().out)


def _rents(payload: dict) -> list:
    return [listing['rent'] for listing in payload['listings']]


@pytest.fixture
def realtor_results() -> list:
    return json.loads(REALTOR_FIXTURE.read_text(encoding='utf-8'))


@pytest.fixture
def fake_realtor(monkeypatch: pytest.MonkeyPatch, realtor_results: list) -> list[dict]:
    queries: list[dict] = []

    def fake_fetch(query):
        queries.append(query)
        return realtor_results

    monkeypatch.setattr(fh, 'fetch_realtor_results', fake_fetch)
    return queries


@pytest.fixture
def fake_zillow(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    calls: list[tuple] = []

    async def fake_render(url, wait_selector, *, headed=False):
        calls.append((url, wait_selector, headed))
        return ZILLOW_FIXTURE.read_text(encoding='utf-8')

    monkeypatch.setattr(fh, 'fetch_rendered_html', fake_render)
    return calls


@pytest.fixture
def craigslist_urls(monkeypatch: pytest.MonkeyPatch, sf_html: str) -> list[str]:
    urls: list[str] = []

    async def fake_fetch(session, url):
        urls.append(url)
        return sf_html

    monkeypatch.setattr(fh, 'fetch_search_page', fake_fetch)
    return urls


def test_every_source_returns_the_same_listing_fields(fake_search, fake_realtor, fake_zillow, capsys):
    payload = _json_run(capsys, '--city', 'san francisco', '--source', 'all')

    sources = [listing['source'] for listing in payload['listings']]
    assert list(dict.fromkeys(sources)) == ['realtor', 'craigslist', 'zillow']
    assert all(set(listing) == LISTING_KEYS for listing in payload['listings'])


def test_listing_round_trips_through_its_json_form():
    listing = fh.Listing(source='zillow', title='Loft', url='https://x.test/1', rent=1900, bathrooms=1.5, sqft=640)
    assert fh.listing_from_dict(json.loads(json.dumps(asdict(listing)))) == listing


@pytest.mark.parametrize(
    'data',
    [
        None,
        [],
        {},
        {'source': ''},
        {'source': 'zillow', 'rent': '1900'},
        {'source': 'zillow', 'rent': True},
        {'source': 'zillow', 'title': 5},
        {'source': 7},
    ],
)
def test_listing_from_dict_rejects_malformed_data(data):
    with pytest.raises(ValueError):
        fh.listing_from_dict(data)


def test_listing_from_dict_ignores_unknown_fields_and_normalises_bathrooms():
    listing = fh.listing_from_dict({'source': 'realtor', 'bathrooms': 2, 'extra': 'x'})
    assert listing == fh.Listing(source='realtor', bathrooms=2.0)
    assert isinstance(listing.bathrooms, float)


def test_listing_key_is_url_or_source_title_rent():
    assert fh.Listing(source='zillow', url='https://x.test/1', title='A', rent=5).key == 'https://x.test/1'
    assert fh.Listing(source='zillow', title='A', rent=5).key == 'zillow|A|5'


def test_criteria_drop_non_positive_filters_and_blank_query():
    criteria = _criteria('--min-rent', '0', '--max-rent', '2000', '--min-sqft', '0', '--query', '   ')
    assert (criteria.min_rent, criteria.max_rent, criteria.min_sqft, criteria.query) == (None, 2000, None, None)
    assert criteria.property_types == ()


def test_criteria_carry_every_search_option():
    criteria = _criteria(
        '--min-rent', '1000', '--max-rent', '2000', '--min-bedrooms', '1', '--max-bedrooms', '3',
        '--min-bathrooms', '1.5', '--max-bathrooms', '2', '--min-sqft', '600', '--max-sqft', '1200',
        '--property-type', 'house,condo', '--query', ' dog ', '--limit', '4', '--details', '--headed',
    )
    assert criteria == fh.SearchCriteria(
        city='denver', min_rent=1000, max_rent=2000, min_bedrooms=1, max_bedrooms=3, min_bathrooms=1.5,
        max_bathrooms=2.0, min_sqft=600, max_sqft=1200, property_types=('house', 'condo'), query='dog',
        limit=4, details=True, headed=True,
    )


@pytest.mark.parametrize(
    ('listing', 'argv', 'kept'),
    [
        (fh.Listing(source='x', rent=1500), ['--min-rent', '1500', '--max-rent', '1500'], True),
        (fh.Listing(source='x', rent=1499), ['--min-rent', '1500'], False),
        (fh.Listing(source='x', rent=1501), ['--max-rent', '1500'], False),
        (fh.Listing(source='x', bedrooms=1), ['--min-bedrooms', '2'], False),
        (fh.Listing(source='x', bathrooms=2.5), ['--max-bathrooms', '2'], False),
        (fh.Listing(source='x', sqft=599), ['--min-sqft', '600'], False),
        (fh.Listing(source='x', sqft=1201), ['--max-sqft', '1200'], False),
        (fh.Listing(source='x', sqft=900), ['--min-sqft', '600', '--max-sqft', '1200'], True),
        (fh.Listing(source='x', property_type='condo'), ['--property-type', 'house'], False),
        (fh.Listing(source='x', property_type='condo'), ['--property-type', 'house,condo'], True),
        (fh.Listing(source='x'), ['--min-rent', '1', '--min-sqft', '1', '--property-type', 'house'], True),
    ],
)
def test_matches_criteria_rejects_only_known_violations(listing, argv, kept):
    assert fh.matches_criteria(listing, _criteria(*argv)) is kept


def test_cheapest_match_prefers_the_cheapest_matching_unit():
    units = [fh.Listing(source='x', rent=rent, bedrooms=beds) for rent, beds in ((2400, 1), (1900, 0), (None, 1))]
    assert fh.cheapest_match(units, None).rent == 1900
    assert fh.cheapest_match(units, _criteria('--min-bedrooms', '1')).rent == 2400
    assert fh.cheapest_match(units, _criteria('--min-bedrooms', '2')) is None


def test_table_has_the_same_columns_for_every_source(fake_search, fake_realtor, capsys):
    assert fh.main(['--city', 'san francisco', '--source', 'craigslist', '--source', 'realtor', '--limit', '9']) == 0

    header, first, *_, second = capsys.readouterr().out.splitlines()
    assert header.split() == [
        '#', 'SOURCE', 'RENT', 'BR', 'BA', 'SQFT', 'TYPE', 'STATUS', 'LOCATION', 'TITLE', 'URL',
    ]
    assert first.split()[:7] == ['1', 'craigslist', '$2,850', '1', '-', '700', '-']
    assert second.split()[:8] == ['9', 'realtor', '$2,850', '2', '1.5', '900', 'condo', '-']


def test_script_header_pins_dependencies_and_python():
    header = SCRIPT.read_text(encoding='utf-8').split('# ///')[1]
    assert 'requires-python = ">=3.11,<3.14"' in header
    for package in ('aiohttp', 'beautifulsoup4', 'homeharvest', 'playwright'):
        assert re.search(rf'"{package}==[\d.]+"', header)


# Source selection

@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('craigslist', ['craigslist']),
        ('realtor', ['realtor']),
        ('Zillow, craigslist', ['zillow', 'craigslist']),
        ('all', ['realtor', 'craigslist', 'zillow']),
        ('zillow,all,zillow', ['zillow', 'realtor', 'craigslist']),
    ],
)
def test_parse_sources_accepts_lists_and_all(raw, expected):
    assert fh.parse_sources(raw) == expected


@pytest.mark.parametrize('raw', ['', 'redfin', 'craigslist,', ',realtor', 'craigslist realtor'])
def test_parse_sources_rejects_unknown_or_empty_entries(raw):
    with pytest.raises(ValueError):
        fh.parse_sources(raw)


def test_default_source_is_realtor(real_default, fake_realtor, craigslist_urls, capsys):
    assert real_default == ('realtor',)
    assert _check_args(capsys, '--city', 'austin')['source'] == ['realtor']

    payload = _json_run(capsys, '--city', 'austin')
    assert {listing['source'] for listing in payload['listings']} == {'realtor'}
    assert craigslist_urls == []


def test_source_option_can_be_repeated_and_replaces_the_default(capsys):
    namespace = _check_args(
        capsys, '--city', 'austin', '--source', 'zillow', '--source', 's:craigslist', '--source', 'zillow',
    )
    assert namespace['source'] == ['zillow', 'craigslist']
    assert _check_args(capsys, '--city', 'austin', '--source', 'craigslist')['source'] == ['craigslist']
    assert _check_args(capsys, '--city', 'austin', '--source', 'all')['source'] == ['realtor', 'craigslist', 'zillow']


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('Zillow', ['zillow']),
        ('s:realtor', ['realtor']),
        ('svc:Craigslist', ['craigslist']),
        ('site:all', ['realtor', 'craigslist', 'zillow']),
        ('res.json', ['json:res.json']),
        ('j:/tmp/a,b.json', ['json:/tmp/a,b.json']),
        ('JSON: listings.txt ', ['json:listings.txt']),
        ('/tmp/Map.HTML', ['map:/tmp/Map.HTML']),
        ('m:page', ['map:page']),
        ('map:c:/odd.json', ['map:c:/odd.json']),
        ('x:res.json', ['json:x:res.json']),
    ],
)
def test_parse_source_reads_sites_and_listing_files(raw, expected):
    assert fh.parse_source(raw) == expected


@pytest.mark.parametrize('raw', ['', 'redfin', 'realtor,zillow', 's:redfin', 'json:', 'x:res', 'listings.txt'])
def test_parse_source_rejects_what_it_cannot_place(raw):
    with pytest.raises(ValueError, match='unknown source .*json:FILE or map:FILE'):
        fh.parse_source(raw)


def test_config_source_list_may_hold_files(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\nsource = realtor, json:/tmp/old.json\ncity = austin\n')
    assert _check_args(capsys)['source'] == ['realtor', 'json:/tmp/old.json']


def test_repeated_sources_are_searched_in_the_order_given(fake_search, fake_realtor, fake_zillow, capsys):
    argv = ['--city', 'san francisco', '--source', 'zillow', '--source', 'realtor']
    sources = [listing['source'] for listing in _json_run(capsys, *argv)['listings']]
    assert list(dict.fromkeys(sources)) == ['zillow', 'realtor']


def test_config_source_applies_and_cli_replaces_it(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = austin\nsource = "all"  # every source\n')
    assert _check_args(capsys)['source'] == ['realtor', 'craigslist', 'zillow']
    assert _check_args(capsys, '--source', 'zillow', '--source', 'craigslist')['source'] == ['zillow', 'craigslist']


def test_unknown_source_flag_exits_2(capsys):
    assert 'unknown source' in _run_malformed(capsys, '--city', 'austin', '--source', 'redfin')


def test_unknown_config_source_exits_2(isolated_home, capsys):
    path = _write_config(isolated_home, '[find_housing]\ncity = austin\nsource = redfin\n')
    err = _run_malformed(capsys)
    assert str(path) in err
    assert 'unknown source' in err


def test_limit_counts_the_results_of_all_sources_together(craigslist_urls, fake_realtor, fake_zillow, capsys):
    payload = _json_run(capsys, '--city', 'san francisco', '--source', 'all', '--limit', '6')
    sources = [listing['source'] for listing in payload['listings']]
    assert sources == ['realtor'] * 4 + ['craigslist'] * 2
    assert (payload['count'], payload['page'], payload['next_page']) == (6, 1, 2)
    assert fake_realtor[0]['limit'] == 7 * fh.REALTOR_OVERFETCH
    assert fake_zillow == []


def test_sources_after_a_full_page_are_not_searched(craigslist_urls, fake_realtor, fake_zillow, capsys):
    payload = _json_run(capsys, '--city', 'san francisco', '--source', 'all', '--limit', '3')
    assert [listing['source'] for listing in payload['listings']] == ['realtor'] * 3
    assert payload['next_page'] == 2
    assert craigslist_urls == [] and fake_zillow == []


def test_page_continues_where_the_previous_page_ended(craigslist_urls, fake_realtor, fake_zillow, capsys):
    argv = ['--city', 'san francisco', '--source', 'all', '--cache-ttl', '0']
    everything = _json_run(capsys, *argv)
    assert (everything['page'], everything['next_page']) == (1, None)
    total = everything['count']
    assert total > 10

    pages = [_json_run(capsys, *argv, '--limit', '5', '--page', str(page)) for page in range(1, total // 5 + 2)]

    assert [row for page in pages for row in page['listings']] == everything['listings']
    assert [page['next_page'] for page in pages[:-1]] == list(range(2, len(pages) + 1))
    assert pages[-1]['next_page'] is None
    beyond = _json_run(capsys, *argv, '--limit', '5', '--page', str(len(pages) + 1))
    assert (beyond['count'], beyond['next_page']) == (0, None)


def test_table_output_points_to_the_next_page_on_stderr(fake_realtor, capsys):
    assert fh.main([*SEARCH, '--limit', '2']) == 0
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 3
    assert 'more results follow: repeat the search with --page 2' in captured.err

    assert fh.main([*SEARCH, '--limit', '2', '--page', '2']) == 0
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 3
    assert 'more results follow' not in captured.err


def test_limit_zero_returns_every_result_of_every_source(craigslist_urls, fake_realtor, fake_zillow, capsys):
    limited = _json_run(capsys, '--city', 'san francisco', '--source', 'all', '--cache-ttl', '0')
    payload = _json_run(capsys, '--city', 'san francisco', '--source', 'all', '--limit', '0', '--cache-ttl', '0')

    assert payload['listings'] == limited['listings']
    assert (payload['page'], payload['next_page']) == (1, None)
    assert fake_realtor[1]['limit'] == fh.REALTOR_MAX_RESULTS
    assert len(fake_zillow) == 2


def test_config_limit_applies_and_zero_means_unlimited(isolated_home, fake_realtor, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = denver\nsource = realtor\nlimit = 2\n')
    assert _json_run(capsys)['count'] == 2
    assert _json_run(capsys, '--limit', '0')['count'] == 4
    assert _criteria('--limit', '0').limit is None


def test_failing_source_discards_results_of_earlier_sources(monkeypatch, fake_search, capsys):
    def fail(query):
        raise fh.FetchError('boom')

    monkeypatch.setattr(fh, 'fetch_realtor_results', fail)
    assert fh.main(['--city', 'san francisco', '--source', 'craigslist', '--source', 'realtor', '--format', 'json']) == 1

    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'error: realtor: boom' in captured.err


def test_single_source_error_keeps_plain_message(monkeypatch, capsys):
    url = _free_local_url()
    monkeypatch.setattr(fh, 'build_search_url', lambda *args, **kwargs: url)
    assert fh.main(['--city', 'san francisco']) == 1
    assert capsys.readouterr().err.splitlines()[-1].startswith(f'error: request to {url} failed')


def test_list_sources_table_names_every_source_without_city_or_network(real_default, monkeypatch, capsys):
    async def no_network(args):
        raise AssertionError('network access attempted')

    monkeypatch.setattr(fh, 'run_search', no_network)
    assert fh.main(['--list-sources']) == 0

    header, *rows = capsys.readouterr().out.splitlines()
    assert header.split() == ['SOURCE', 'DEFAULT', 'BROWSER', 'DESCRIPTION']
    assert [row.split()[:3] for row in rows] == [
        ['realtor', 'yes', 'no'],
        ['craigslist', 'no', 'no'],
        ['zillow', 'no', 'yes'],
    ]


def test_list_sources_json_covers_every_selectable_source(real_default, capsys):
    assert fh.main(['--list-sources', '--format', 'json']) == 0

    sources = json.loads(capsys.readouterr().out)['sources']
    assert [source['name'] for source in sources] == list(fh.SOURCE_CHOICES) == list(fh.SOURCE_SEARCHES)
    assert all(source['description'] for source in sources)
    assert [source['name'] for source in sources if source['browser']] == ['zillow']
    assert [source['name'] for source in sources if source['default']] == ['realtor']


def test_list_sources_uses_config_format(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\nformat = json\n')
    assert fh.main(['--list-sources']) == 0
    assert 'sources' in json.loads(capsys.readouterr().out)


def test_list_sources_still_rejects_malformed_config(isolated_home, capsys):
    _write_config(isolated_home, '[find_housing]\nsource = redfin\n')
    assert 'unknown source' in _run_malformed(capsys, '--list-sources')


def test_list_sources_works_without_third_party_deps():
    result = _run_without_deps('--list-sources')
    assert result.returncode == 0
    assert result.stdout.splitlines()[1].split()[:2] == ['realtor', 'yes']


# Rent, square footage and property type filters

def test_new_filters_appear_in_checked_args(capsys):
    namespace = _check_args(
        capsys, '--city', 'austin', '--min-rent', '1200', '--min-sqft', '600', '--max-sqft', '1100',
        '--property-type', 'House', '--property-type', 'condo,multi-family,house',
    )
    assert (namespace['min_rent'], namespace['min_sqft'], namespace['max_sqft']) == (1200, 600, 1100)
    assert namespace['property_type'] == ['house', 'condo', 'multi_family']


def test_filters_default_to_unset(capsys):
    namespace = _check_args(capsys, '--city', 'austin')
    assert (namespace['min_rent'], namespace['min_sqft'], namespace['max_sqft']) == (None, None, None)
    assert namespace['property_type'] == []


@pytest.mark.parametrize(
    ('argv', 'message'),
    [
        (['--min-rent', '2000', '--max-rent', '1000'], '--min-rent must not exceed --max-rent'),
        (['--min-sqft', '900', '--max-sqft', '500'], '--min-sqft must not exceed --max-sqft'),
        (['--min-rent', '-1'], '--min-rent must be a non-negative number'),
        (['--max-sqft', '-5'], '--max-sqft must be a non-negative number'),
        (['--min-sqft', 'big'], 'invalid int value'),
        (['--property-type', 'castle'], "unknown property type 'castle'"),
        (['--property-type', 'house,'], 'property type must be a comma-separated list'),
    ],
)
def test_invalid_filter_arguments_exit_2(capsys, argv, message):
    assert message in _run_malformed(capsys, '--city', 'austin', *argv)


def test_config_supplies_new_filters(isolated_home, capsys):
    _write_config(
        isolated_home,
        '[find_housing]\ncity = austin\nmin_rent = 900\nmin_sqft = 500\nmax_sqft = 1500\n'
        'property_type = "townhome, condo"\n',
    )
    namespace = _check_args(capsys)
    assert (namespace['min_rent'], namespace['min_sqft'], namespace['max_sqft']) == (900, 500, 1500)
    assert namespace['property_type'] == ['townhome', 'condo']
    assert _check_args(capsys, '--property-type', 'house')['property_type'] == ['house']


@pytest.mark.parametrize(
    ('text', 'message'),
    [
        ('min_rent = 2000\nmax_rent = 1000\n', 'min_rent must not exceed max_rent'),
        ('min_sqft = 900\nmax_sqft = 100\n', 'min_sqft must not exceed max_sqft'),
        ('min_sqft = -1\n', 'min_sqft must be a non-negative number'),
        ('property_type = castle\n', "unknown property type 'castle'"),
    ],
)
def test_invalid_config_filters_exit_2(isolated_home, capsys, text, message):
    _write_config(isolated_home, f'[find_housing]\ncity = austin\n{text}')
    assert message in _run_malformed(capsys)


def test_config_min_rent_conflicting_with_cli_max_rent_exits_2(isolated_home, capsys):
    path = _write_config(isolated_home, '[find_housing]\ncity = austin\nmin_rent = 2000\n')
    err = _run_malformed(capsys, '--max-rent', '1500')
    assert f'min_rent = 2000 from {path} conflicts with --max-rent 1500' in err


def test_craigslist_url_carries_rent_sqft_and_housing_type_filters():
    url = fh.build_search_url(
        'denver', min_rent=1500, max_rent=1900, min_sqft=600, max_sqft=1200, property_types=('house', 'townhome'),
    )
    params = parse_qs(urlparse(url).query)
    assert (params['min_price'], params['max_price']) == (['1500'], ['1900'])
    assert (params['minSqft'], params['maxSqft']) == (['600'], ['1200'])
    assert params['housing_type'] == ['6', '9']


@pytest.mark.parametrize('filters', [{'min_rent': 0}, {'min_sqft': 0}, {'max_sqft': 0}, {'property_types': ()}])
def test_craigslist_url_ignores_unset_new_filters(filters):
    assert fh.build_search_url('denver', **filters) == fh.build_search_url('denver')


def test_every_property_type_maps_to_every_source():
    for kind in fh.PROPERTY_TYPES:
        assert kind in fh.CRAIGSLIST_HOUSING_TYPES
        assert fh.REALTOR_SEARCH_TYPES[kind]
        assert set(fh.ZILLOW_HOME_TYPE_FILTERS[kind]) <= set(fh.ZILLOW_HOME_TYPE_KEYS)
    assert set(fh.REALTOR_PROPERTY_TYPES.values()) == set(fh.ZILLOW_PROPERTY_TYPES.values()) == set(fh.PROPERTY_TYPES)


def test_filters_reach_every_source(craigslist_urls, fake_realtor, fake_zillow, capsys):
    argv = [
        '--city', 'denver', '--source', 'all', '--min-rent', '1500', '--max-rent', '2600', '--min-sqft', '900',
        '--max-sqft', '2000', '--property-type', 'house', '--property-type', 'townhome',
    ]
    assert fh.main(argv) == 0

    craigslist = parse_qs(urlparse(craigslist_urls[0]).query)
    assert (craigslist['min_price'], craigslist['minSqft']) == (['1500'], ['900'])
    assert craigslist['housing_type'] == ['6', '9']
    realtor = fake_realtor[0]
    assert (realtor['price_min'], realtor['price_max']) == (1500, 2600)
    assert (realtor['sqft_min'], realtor['sqft_max']) == (900, 2000)
    assert realtor['property_type'] == ['single_family', 'townhomes']
    zillow = _zillow_state(fake_zillow[0][0])['filterState']
    assert (zillow['mp'], zillow['sqft']) == ({'min': 1500, 'max': 2600}, {'min': 900, 'max': 2000})
    assert zillow['apa'] == {'value': False}
    assert 'sf' not in zillow and 'tow' not in zillow


def test_craigslist_card_square_footage_is_parsed(sf_html):
    listings = fh.parse_search_results(sf_html, limit=3)
    assert [listing.sqft for listing in listings] == [700, None, 350]


@pytest.mark.parametrize(
    ('text', 'sqft'),
    [('1br - 700ft² -', 700), ('2br 1,250 ft2', 1250), ('900 sq ft loft', 900), ('850sqft', 850), ('2br / 1ba', None)],
)
def test_parse_sqft_variants(text, sqft):
    assert fh._parse_sqft(text) == sqft


# Realtor.com through HomeHarvest

def _install_homeharvest(monkeypatch: pytest.MonkeyPatch, scrape) -> types.ModuleType:
    package = types.ModuleType('homeharvest')
    package.scrape_property = scrape
    errors = types.ModuleType('homeharvest.exceptions')
    errors.AuthenticationError = type('AuthenticationError', (Exception,), {})
    errors.RateLimitError = type('RateLimitError', (Exception,), {})
    errors.NetworkError = type('NetworkError', (OSError,), {})
    monkeypatch.setitem(sys.modules, 'homeharvest', package)
    monkeypatch.setitem(sys.modules, 'homeharvest.exceptions', errors)
    return errors


def test_build_realtor_query_with_all_filters():
    criteria = _criteria(
        '--min-rent', '1000', '--max-rent', '3000', '--min-bedrooms', '1', '--max-bedrooms', '2',
        '--min-bathrooms', '1', '--max-bathrooms', '2.5', '--min-sqft', '600', '--max-sqft', '1200',
        '--property-type', 'condo,multi_family', '--limit', '5',
    )
    assert fh.build_realtor_query(criteria) == {
        'location': 'denver',
        'listing_type': 'for_rent',
        'return_type': 'raw',
        'limit': 15,
        'sort_by': 'list_date',
        'sort_direction': 'desc',
        'price_min': 1000,
        'price_max': 3000,
        'beds_min': 1,
        'beds_max': 2,
        'baths_min': 1.0,
        'baths_max': 2.5,
        'sqft_min': 600,
        'sqft_max': 1200,
        'property_type': ['condos', 'condo_townhome_rowhome_coop', 'condo_townhome', 'multi_family', 'duplex_triplex'],
    }


def test_build_realtor_query_omits_unset_filters():
    assert set(fh.build_realtor_query(_criteria())) == {
        'location', 'listing_type', 'return_type', 'limit', 'sort_by', 'sort_direction',
    }


@pytest.mark.parametrize(
    ('argv', 'limit'),
    [
        ([], 3000),
        (['--limit', '1'], 3),
        (['--limit', '500'], 1500),
        (['--limit', '5000'], fh.REALTOR_MAX_RESULTS),
        (['--limit', '0'], fh.REALTOR_MAX_RESULTS),
        (['--limit', '1', '--query', 'dog'], fh.REALTOR_PAGE_LIMIT),
        (['--limit', '500', '--query', 'dog'], 1500),
    ],
)
def test_build_realtor_query_limit(argv, limit):
    assert fh.build_realtor_query(_criteria(*argv))['limit'] == limit


def test_fetch_realtor_results_calls_homeharvest_with_the_query(monkeypatch):
    seen: list[dict] = []

    def scrape(**kwargs):
        seen.append(kwargs)
        return [{'href': '/x'}]

    _install_homeharvest(monkeypatch, scrape)
    assert fh.fetch_realtor_results({'location': 'denver', 'limit': 3}) == [{'href': '/x'}]
    assert seen == [{'location': 'denver', 'limit': 3}]


@pytest.mark.parametrize(
    'error', ['AuthenticationError', 'RateLimitError', 'NetworkError', 'ValueError', 'RuntimeError', 'Exception'],
)
def test_fetch_realtor_results_maps_homeharvest_errors(monkeypatch, error):
    def scrape(**kwargs):
        raise raised('blocked')

    errors = _install_homeharvest(monkeypatch, scrape)
    raised = getattr(errors, error, None) or getattr(builtins, error)
    with pytest.raises(fh.FetchError, match=f'HomeHarvest failed \\({error}: blocked\\)'):
        fh.fetch_realtor_results({'location': 'denver'})


def test_fetch_realtor_results_rejects_non_list_result(monkeypatch):
    _install_homeharvest(monkeypatch, lambda **kwargs: {'not': 'a list'})
    with pytest.raises(fh.FetchError, match='dict instead of a list'):
        fh.fetch_realtor_results({'location': 'denver'})


def test_fetch_realtor_results_without_homeharvest_raises_fetch_error(monkeypatch):
    monkeypatch.setitem(sys.modules, 'homeharvest', None)
    with pytest.raises(fh.FetchError, match='homeharvest package is unavailable'):
        fh.fetch_realtor_results({'location': 'denver'})


def test_parse_realtor_results_returns_structured_listings(realtor_results):
    listings = fh.parse_realtor_results(realtor_results, _criteria())
    assert listings[0] == fh.Listing(
        source='realtor',
        title='123 Main St Apt 4',
        url='https://www.realtor.com/rentals/details/123-Main-St-Apt-4_San-Francisco_CA_94103_M11111-22222',
        rent=2850,
        bedrooms=2,
        bathrooms=1.5,
        sqft=900,
        property_type='condo',
        location='San Francisco, CA',
    )
    assert len(listings) == 4


def test_parse_realtor_results_lists_a_community_by_its_cheapest_unit(realtor_results):
    community = fh.parse_realtor_results(realtor_results, _criteria())[1]
    assert community == fh.Listing(
        source='realtor',
        title='Mission Lofts',
        url='https://www.realtor.com/rentals/details/Mission-Lofts_San-Francisco_CA_94110_M33333-44444',
        rent=1900,
        bedrooms=0,
        bathrooms=1.0,
        sqft=420,
        property_type='apartment',
        location='San Francisco, CA',
    )


def test_parse_realtor_results_picks_the_cheapest_unit_matching_the_filters(realtor_results):
    listings = fh.parse_realtor_results(realtor_results, _criteria('--min-bedrooms', '1', '--max-bedrooms', '1'))
    assert [(listing.title, listing.rent, listing.sqft) for listing in listings] == [
        ('Mission Lofts', 2400, 650), (None, None, None),
    ]


def test_parse_realtor_results_joins_relative_href_and_counts_full_baths(realtor_results):
    house = fh.parse_realtor_results(realtor_results, _criteria())[2]
    assert house.url == 'https://www.realtor.com/rentals/details/9-Oak-Ave_Daly-City_CA_94014_M55555-66666'
    assert (house.location, house.bathrooms, house.sqft, house.property_type) == ('Daly City, CA', 2.0, 1500, 'house')


def test_parse_realtor_results_malformed_entry_has_none_fields(realtor_results):
    assert fh.parse_realtor_results(realtor_results, _criteria())[3] == fh.Listing(source='realtor')


def test_parse_realtor_results_respects_limit(realtor_results):
    assert len(fh.parse_realtor_results(realtor_results, _criteria('--limit', '2'))) == 2


def test_parse_realtor_results_body_only_with_details(realtor_results):
    assert fh.parse_realtor_results(realtor_results, _criteria())[0].body is None
    body = fh.parse_realtor_results(realtor_results, _criteria('--details'))[0].body
    assert body == 'Sunny two bedroom.\nDog friendly building with parking.'


@pytest.mark.parametrize(
    ('query', 'titles'),
    [
        ('dog friendly', ['123 Main St Apt 4']),
        ('PARKING dog', ['123 Main St Apt 4']),
        ('daly', ['9 Oak Ave']),
        ('san francisco', ['123 Main St Apt 4', 'Mission Lofts']),
        ('helipad', []),
    ],
)
def test_parse_realtor_results_filters_by_every_query_word(realtor_results, query, titles):
    listings = fh.parse_realtor_results(realtor_results, _criteria('--query', query))
    assert [listing.title for listing in listings] == titles


@pytest.mark.parametrize(
    ('argv', 'rents'),
    [
        (['--property-type', 'house'], [3100, None]),
        (['--property-type', 'condo,apartment'], [2850, 1900, None]),
        (['--min-sqft', '500'], [2850, 2400, 3100, None]),
        (['--max-sqft', '1000', '--min-rent', '2000'], [2850, 2400, None]),
    ],
)
def test_parse_realtor_results_applies_type_and_size_filters(realtor_results, argv, rents):
    assert [listing.rent for listing in fh.parse_realtor_results(realtor_results, _criteria(*argv))] == rents


def test_parse_realtor_results_skips_non_objects():
    assert fh.parse_realtor_results(['x', 5, None], _criteria()) == []


def test_realtor_source_json_output(fake_realtor, capsys):
    argv = ['--city', 'san francisco', '--source', 'realtor', '--max-rent', '3000', '--limit', '2']
    payload = _json_run(capsys, *argv)

    assert payload['count'] == 2
    assert [listing['source'] for listing in payload['listings']] == ['realtor', 'realtor']
    assert payload['listings'][0]['rent'] == 2850
    assert fake_realtor == [{
        'location': 'san francisco', 'listing_type': 'for_rent', 'return_type': 'raw', 'limit': 9,
        'sort_by': 'list_date', 'sort_direction': 'desc', 'price_max': 3000,
    }]


def test_realtor_query_fetches_a_full_page_and_filters_locally(fake_realtor, capsys):
    argv = ['--city', 'san francisco', '--source', 'realtor', '--query', 'dog friendly', '--limit', '1']
    assert _json_run(capsys, *argv)['count'] == 1
    assert fake_realtor[0]['limit'] == fh.REALTOR_PAGE_LIMIT


def test_realtor_details_adds_description_without_extra_requests(fake_realtor, capsys):
    payload = _json_run(capsys, '--city', 'san francisco', '--source', 'realtor', '--details')
    assert payload['listings'][0]['body'].startswith('Sunny two bedroom.')
    assert len(fake_realtor) == 1


def test_realtor_failure_exits_1_with_empty_stdout(monkeypatch, capsys):
    def scrape(**kwargs):
        raise OSError('connection reset')

    errors = _install_homeharvest(monkeypatch, scrape)
    errors.NetworkError = OSError
    assert fh.main(['--city', 'san francisco', '--source', 'realtor']) == 1

    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'error: Realtor.com search through HomeHarvest failed (OSError: connection reset)' in captured.err


def test_default_legacy_source_makes_no_realtor_request(fake_search, fake_realtor, capsys):
    assert fh.main(['--city', 'san francisco', '--source', 'craigslist', '--format', 'json']) == 0
    assert fake_realtor == []


# Browser sources

def _zillow_listings(*argv: str) -> list:
    html = ZILLOW_FIXTURE.read_text(encoding='utf-8')
    return fh.parse_zillow_results(html, 'https://www.zillow.com/x', _criteria(*argv) if argv else None)


def _zillow_state(url: str) -> dict:
    return json.loads(parse_qs(urlparse(url).query)['searchQueryState'][0])


@pytest.mark.parametrize(
    ('city', 'url'),
    [
        ('san francisco', 'https://www.zillow.com/homes/for_rent/san-francisco_rb/'),
        ('  Portland, OR ', 'https://www.zillow.com/homes/for_rent/portland-or_rb/'),
        ('st. louis/../x?y=1', 'https://www.zillow.com/homes/for_rent/st-louis-x-y-1_rb/'),
    ],
)
def test_build_zillow_url_slugifies_city(city, url):
    assert fh.build_zillow_url(city) == url


def test_build_zillow_url_sends_filters_as_search_query_state():
    url = fh.build_zillow_url(
        'denver', min_rent=1200, max_rent=2000, min_bedrooms=1, max_bedrooms=1, min_bathrooms=1.5, min_sqft=600,
        max_sqft=900, query=' dog & cat ',
    )
    assert url.startswith('https://www.zillow.com/homes/for_rent/denver_rb/?searchQueryState=%7B')
    assert _zillow_state(url) == {
        'filterState': {
            'fr': {'value': True},
            'fsba': {'value': False},
            'fsbo': {'value': False},
            'nc': {'value': False},
            'cmsn': {'value': False},
            'auc': {'value': False},
            'fore': {'value': False},
            'mp': {'min': 1200, 'max': 2000},
            'beds': {'min': 1, 'max': 1},
            'baths': {'min': 1.5},
            'sqft': {'min': 600, 'max': 900},
            'att': {'value': 'dog & cat'},
        },
    }


@pytest.mark.parametrize(
    ('kinds', 'disabled'),
    [
        (('house',), {'tow', 'mf', 'con', 'land', 'apa', 'manu', 'apco'}),
        (('apartment', 'condo'), {'sf', 'tow', 'mf', 'land', 'manu'}),
        (('townhome', 'multi_family', 'manufactured'), {'sf', 'con', 'land', 'apa', 'apco'}),
    ],
)
def test_build_zillow_url_disables_unwanted_home_types(kinds, disabled):
    filters = _zillow_state(fh.build_zillow_url('denver', property_types=kinds))['filterState']
    assert {key for key in fh.ZILLOW_HOME_TYPE_KEYS if key in filters} == disabled
    assert all(filters[key] == {'value': False} for key in disabled)


def test_build_zillow_url_ignores_non_positive_and_blank_filters():
    url = fh.build_zillow_url(
        'denver', min_rent=0, max_rent=0, min_bedrooms=0, max_bedrooms=-1, min_bathrooms=0, min_sqft=0, query='  ',
    )
    assert url == 'https://www.zillow.com/homes/for_rent/denver_rb/'


def test_zillow_cli_filters_reach_the_search_url(fake_zillow, capsys):
    argv = ['--city', 'denver', '--source', 'zillow', '--max-rent', '2000', '--min-bedrooms', '2', '--query', 'pool']
    assert fh.main(argv) == 0
    filters = _zillow_state(fake_zillow[0][0])['filterState']
    assert (filters['mp'], filters['beds'], filters['att']) == ({'max': 2000}, {'min': 2}, {'value': 'pool'})
    assert 'baths' not in filters


def test_parse_zillow_results_returns_structured_listings():
    listings = _zillow_listings()
    assert listings[0] == fh.Listing(
        source='zillow',
        title='123 Main St APT 4, San Francisco, CA 94103',
        url='https://www.zillow.com/homedetails/123-Main-St-APT-4-San-Francisco-CA-94103/111_zpid/',
        rent=2850,
        bedrooms=2,
        bathrooms=1.5,
        sqft=900,
        property_type='condo',
        location='San Francisco, CA',
    )
    assert len(listings) == 4


def test_parse_zillow_results_building_uses_cheapest_unit_and_relative_url():
    building = _zillow_listings()[1]
    assert building == fh.Listing(
        source='zillow',
        title='Mission Lofts',
        url='https://www.zillow.com/apartments/san-francisco-ca/mission-lofts/5XyZ/',
        rent=1900,
        bedrooms=0,
        bathrooms=1.0,
        property_type='apartment',
        location='San Francisco, CA',
    )


def test_parse_zillow_results_parses_price_text_and_home_type():
    house = _zillow_listings()[2]
    assert (house.rent, house.sqft, house.property_type) == (3100, 1500, 'house')


def test_parse_zillow_results_malformed_entry_has_none_fields():
    assert _zillow_listings()[3] == fh.Listing(source='zillow')


@pytest.mark.parametrize(
    'html',
    [
        '<html><body><h1>Press &amp; Hold to confirm you are a human</h1></body></html>',
        '<script id="__NEXT_DATA__">{"props": {"pageProps": {}}}</script>',
        '<script id="__NEXT_DATA__">{"props": [1, 2]}</script>',
        '<script id="__NEXT_DATA__">not json</script>',
        '<script id="__NEXT_DATA__"></script>',
    ],
)
def test_parse_zillow_results_unexpected_page_raises_fetch_error(html):
    with pytest.raises(fh.FetchError, match='unexpected page'):
        fh.parse_zillow_results(html, 'https://www.zillow.com/x')


def test_zillow_source_json_output(fake_zillow, capsys):
    payload = _json_run(capsys, '--city', 'san francisco', '--source', 'zillow', '--limit', '2')
    assert [listing['source'] for listing in payload['listings']] == ['zillow', 'zillow']
    assert fake_zillow == [('https://www.zillow.com/homes/for_rent/san-francisco_rb/', 'script#__NEXT_DATA__', False)]


@pytest.mark.parametrize(
    ('filters', 'rents'),
    [
        (['--max-rent', '2900'], [2850, 1900, None]),
        (['--min-rent', '2000'], [2850, 2400, 3100, None]),
        (['--min-bedrooms', '2'], [2850, 3100, None]),
        (['--min-bedrooms', '1', '--max-bedrooms', '1'], [2400, None]),
        (['--max-bathrooms', '1'], [1900, None]),
        (['--property-type', 'house'], [3100, None]),
        (['--min-sqft', '1000'], [1900, 3100, None]),
        (['--query', 'mission', '--max-rent', '1000'], [None]),
        (['--max-rent', '0', '--min-bedrooms', '0'], [2850, 1900, 3100, None]),
    ],
)
def test_zillow_units_are_chosen_locally(fake_zillow, capsys, filters, rents):
    assert _rents(_json_run(capsys, '--city', 'san francisco', '--source', 'zillow', *filters)) == rents


def test_headed_flag_and_config_reach_the_browser(isolated_home, fake_zillow, capsys):
    assert fh.main(['--city', 'austin', '--source', 'zillow', '--cache-ttl', '0', '--headed']) == 0
    _write_config(isolated_home, '[find_housing]\ncity = austin\nsource = zillow\ncache_ttl = 0\nheaded = yes\n')
    assert fh.main([]) == 0
    assert fh.main(['--no-headed']) == 0
    assert [call[2] for call in fake_zillow] == [True, True, False]


def test_headed_defaults_to_false(capsys):
    assert _check_args(capsys, '--city', 'austin')['headed'] is False


def test_zillow_blocked_page_exits_1_with_empty_stdout(monkeypatch, capsys):
    async def fake_render(url, wait_selector, *, headed=False):
        return '<html><body>Press &amp; Hold</body></html>'

    monkeypatch.setattr(fh, 'fetch_rendered_html', fake_render)
    assert fh.main(['--city', 'austin', '--source', 'zillow']) == 1

    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'bot check or changed layout' in captured.err


def test_fetch_rendered_html_without_playwright_raises_fetch_error(monkeypatch):
    monkeypatch.setitem(sys.modules, 'playwright.async_api', None)
    with pytest.raises(fh.FetchError, match='playwright package is unavailable'):
        asyncio.run(fh.fetch_rendered_html('http://127.0.0.1:9/', 'body'))


def test_default_source_does_not_start_a_browser(real_default, fake_realtor, fake_zillow, capsys):
    assert fh.main(['--city', 'san francisco']) == 0
    assert fake_zillow == []


# Result cache

SEARCH = ['--city', 'san francisco', '--source', 'realtor']


def _cache_files(home: Path) -> list[Path]:
    return sorted((home / '.cache' / 'find_housing').glob('*.json'))


def test_identical_search_is_served_from_the_cache(isolated_home, fake_realtor, capsys):
    first = _json_run(capsys, *SEARCH)
    assert fh.main([*SEARCH, '--format', 'json']) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out) == first
    assert 'using cached realtor results from 0 min ago' in captured.err
    assert len(fake_realtor) == 1
    assert len(_cache_files(isolated_home)) == 1


def test_cache_is_kept_per_source_and_per_criteria(isolated_home, fake_realtor, fake_zillow, capsys):
    for extra in ([], ['--max-rent', '3000'], ['--max-rent', '3000'], ['--source', 'zillow'], ['--limit', '2']):
        assert fh.main([*SEARCH, *extra]) == 0

    assert len(fake_realtor) == 2
    assert len(fake_zillow) == 1
    assert [path.name.split('-')[0] for path in _cache_files(isolated_home)] == ['realtor'] * 2 + ['zillow']


def test_cached_results_serve_a_smaller_limit_but_not_a_larger_one(isolated_home, fake_realtor, capsys):
    assert _json_run(capsys, *SEARCH, '--limit', '2')['count'] == 2
    assert _json_run(capsys, *SEARCH, '--limit', '1')['count'] == 1
    assert len(fake_realtor) == 1

    assert _json_run(capsys, *SEARCH, '--limit', '3')['count'] == 3
    assert _json_run(capsys, *SEARCH, '--limit', '0')['count'] == 4
    assert len(fake_realtor) == 3
    assert _json_run(capsys, *SEARCH)['count'] == 4
    assert _json_run(capsys, *SEARCH, '--limit', '2', '--page', '2')['count'] == 2
    assert len(fake_realtor) == 3
    assert len(_cache_files(isolated_home)) == 1


def test_headed_does_not_change_the_cache_key(fake_zillow, capsys):
    assert fh.main(['--city', 'austin', '--source', 'zillow', '--headed']) == 0
    assert fh.main(['--city', 'austin', '--source', 'zillow']) == 0
    assert len(fake_zillow) == 1


def test_refresh_fetches_again_and_updates_the_cache(isolated_home, fake_realtor, realtor_results, capsys):
    assert fh.main(SEARCH) == 0
    capsys.readouterr()
    del realtor_results[1:]
    assert _json_run(capsys, *SEARCH, '--refresh')['count'] == 1
    assert _json_run(capsys, *SEARCH)['count'] == 1
    assert len(fake_realtor) == 2


def test_cache_ttl_zero_disables_the_cache(isolated_home, fake_realtor, capsys):
    assert fh.main([*SEARCH, '--cache-ttl', '0']) == 0
    assert fh.main([*SEARCH, '--cache-ttl', '0']) == 0
    assert len(fake_realtor) == 2
    assert _cache_files(isolated_home) == []


def test_config_cache_ttl_applies(isolated_home, fake_realtor, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = austin\ncache_ttl = 0\n')
    assert _check_args(capsys)['cache_ttl'] == 0
    assert _check_args(capsys, '--cache-ttl', '5')['cache_ttl'] == 5


def test_cache_ttl_defaults_to_thirty_minutes_and_rejects_negatives(capsys):
    assert _check_args(capsys, '--city', 'austin')['cache_ttl'] == 30
    err = _run_malformed(capsys, '--city', 'austin', '--cache-ttl', '-1')
    assert '--cache-ttl must be a non-negative number' in err


def test_expired_cache_entry_is_fetched_again(isolated_home, fake_realtor, capsys):
    assert fh.main(SEARCH) == 0
    entry = _cache_files(isolated_home)[0]
    payload = json.loads(entry.read_text(encoding='utf-8'))
    payload['fetched_at'] -= 31 * 60
    entry.write_text(json.dumps(payload), encoding='utf-8')

    assert fh.main(SEARCH) == 0
    assert fh.main([*SEARCH, '--cache-ttl', '120']) == 0
    assert len(fake_realtor) == 2


@pytest.mark.parametrize(
    'content',
    [
        'not json',
        '[]',
        '{}',
        '{"fetched_at": "soon", "listings": []}',
        '{"fetched_at": 1, "listings": [{"rent": 1}]}',
        '[' * 200_000,
    ],
)
def test_unreadable_cache_entry_is_ignored_with_a_warning(isolated_home, fake_realtor, capsys, content):
    assert fh.main(SEARCH) == 0
    _cache_files(isolated_home)[0].write_text(content, encoding='utf-8')
    capsys.readouterr()

    assert _json_run(capsys, *SEARCH)['count'] == 4
    assert len(fake_realtor) == 2


def test_cache_warning_names_the_unreadable_entry(isolated_home, fake_realtor, capsys):
    assert fh.main(SEARCH) == 0
    entry = _cache_files(isolated_home)[0]
    entry.write_text('not json', encoding='utf-8')
    capsys.readouterr()

    assert fh.main(SEARCH) == 0
    assert f'ignoring unreadable cache entry {entry}' in capsys.readouterr().err


def test_failed_search_is_not_cached(isolated_home, monkeypatch, capsys):
    def fail(query):
        raise fh.FetchError('boom')

    monkeypatch.setattr(fh, 'fetch_realtor_results', fail)
    assert fh.main(SEARCH) == 1
    assert _cache_files(isolated_home) == []


def test_cache_files_are_private_and_old_entries_are_pruned(isolated_home, fake_realtor, capsys):
    assert fh.main(SEARCH) == 0
    stale = _cache_files(isolated_home)[0].with_name('realtor-stale.json')
    stale.write_text('{}', encoding='utf-8')
    old = time.time() - fh.CACHE_MAX_AGE_SECONDS - 60
    os.utime(stale, (old, old))

    assert fh.main([*SEARCH, '--refresh']) == 0
    entries = _cache_files(isolated_home)
    assert stale not in entries
    assert [entry.stat().st_mode & 0o777 for entry in entries] == [0o600]
    assert entries[0].parent.stat().st_mode & 0o777 == 0o700


def test_cache_honours_xdg_cache_home(isolated_home, monkeypatch, fake_realtor, capsys):
    monkeypatch.setenv('XDG_CACHE_HOME', str(isolated_home / 'xdg-cache'))
    assert fh.main(SEARCH) == 0
    assert len(list((isolated_home / 'xdg-cache' / 'find_housing').glob('realtor-*.json'))) == 1
    assert _cache_files(isolated_home) == []


def test_unwritable_cache_only_warns(isolated_home, fake_realtor, capsys):
    (isolated_home / '.cache').write_text('not a directory', encoding='utf-8')
    assert _json_run(capsys, *SEARCH)['count'] == 4


def test_cached_listings_do_not_keep_saved_or_watch_marks(isolated_home, fake_realtor, capsys):
    assert fh.main([*SEARCH, '--save', '1']) == 0
    assert fh.main(['--unsave', '1']) == 0
    capsys.readouterr()

    assert {listing['saved_at'] for listing in _json_run(capsys, *SEARCH)['listings']} == {None}


# Saved listings

def _saved_file(home: Path) -> Path:
    return home / '.local' / 'share' / 'find_housing' / 'saved.json'


def test_save_by_number_stores_the_listings(isolated_home, fake_realtor, capsys):
    assert fh.main([*SEARCH, '--save', '1', '3', '--format', 'json']) == 0

    captured = capsys.readouterr()
    listings = json.loads(captured.out)['listings']
    assert [bool(listing['saved_at']) for listing in listings] == [True, False, True, False]
    assert f'saved 2 listing(s) to {_saved_file(isolated_home)}' in captured.err
    stored = json.loads(_saved_file(isolated_home).read_text(encoding='utf-8'))
    assert stored['version'] == 1
    assert [listing['title'] for listing in stored['listings']] == ['123 Main St Apt 4', '9 Oak Ave']
    assert all(set(listing) == LISTING_KEYS for listing in stored['listings'])
    assert _saved_file(isolated_home).stat().st_mode & 0o777 == 0o600


def test_save_by_url(isolated_home, fake_realtor, capsys):
    url = 'https://www.realtor.com/rentals/details/Mission-Lofts_San-Francisco_CA_94110_M33333-44444'
    assert fh.main([*SEARCH, '--save', url]) == 0
    capsys.readouterr()

    assert [listing['url'] for listing in _json_run(capsys, '--list-saved')['listings']] == [url]


@pytest.mark.parametrize(
    ('ref', 'message'),
    [
        ('0', 'no listing number 0 (this list has 4 listing(s))'),
        ('5', 'no listing number 5 (this list has 4 listing(s))'),
        ('https://example.com/nope', 'no listing with URL https://example.com/nope in this list'),
        ('first', 'no listing with URL first in this list'),
    ],
)
def test_save_unknown_reference_exits_1_and_saves_nothing(isolated_home, fake_realtor, capsys, ref, message):
    assert fh.main([*SEARCH, '--save', '1', ref]) == 1

    captured = capsys.readouterr()
    assert captured.out == ''
    assert f'error: {message}' in captured.err
    assert not _saved_file(isolated_home).exists()


def test_saving_again_keeps_the_original_save_time(isolated_home, monkeypatch, fake_realtor, capsys):
    monkeypatch.setattr(fh, '_timestamp', lambda: '2026-01-01T00:00:00+00:00')
    assert fh.main([*SEARCH, '--save', '1']) == 0
    monkeypatch.setattr(fh, '_timestamp', lambda: '2026-02-02T00:00:00+00:00')
    assert fh.main([*SEARCH, '--save', '1', '2']) == 0
    capsys.readouterr()

    saved = _json_run(capsys, '--list-saved')['listings']
    assert [listing['saved_at'] for listing in saved] == ['2026-01-01T00:00:00+00:00', '2026-02-02T00:00:00+00:00']


def test_list_saved_needs_no_city_or_network(isolated_home, monkeypatch, fake_realtor, capsys):
    assert fh.main([*SEARCH, '--details', '--save', '1']) == 0
    capsys.readouterr()

    async def no_network(args):
        raise AssertionError('network access attempted')

    monkeypatch.setattr(fh, 'run_search', no_network)
    payload = _json_run(capsys, '--list-saved')
    assert set(payload) == {'count', 'listings'}
    assert payload['count'] == 1
    assert payload['listings'][0]['body'].startswith('Sunny two bedroom.')

    assert fh.main(['--list-saved']) == 0
    header, row = capsys.readouterr().out.splitlines()
    assert header.split()[7] == 'STATUS'
    assert row.split()[:8] == ['1', 'realtor', '$2,850', '2', '1.5', '900', 'condo', 'saved']


def test_list_saved_when_nothing_is_saved(capsys):
    assert fh.main(['--list-saved']) == 0
    assert capsys.readouterr().out.strip() == 'No listings found.'
    assert _json_run(capsys, '--list-saved') == {'count': 0, 'listings': []}


def test_list_saved_works_without_third_party_deps():
    result = _run_without_deps('--list-saved')
    assert result.returncode == 0
    assert result.stdout.strip() == 'No listings found.'


def test_saved_listings_are_marked_in_later_searches(isolated_home, fake_realtor, capsys):
    assert fh.main([*SEARCH, '--save', '2']) == 0
    capsys.readouterr()

    assert fh.main([*SEARCH, '--refresh']) == 0
    rows = capsys.readouterr().out.splitlines()[1:]
    assert [row.split()[7] for row in rows[:3]] == ['-', 'saved', '-']


def test_unsave_by_number_and_url(isolated_home, fake_realtor, capsys):
    assert fh.main([*SEARCH, '--save', '1', '2', '3']) == 0
    url = 'https://www.realtor.com/rentals/details/9-Oak-Ave_Daly-City_CA_94014_M55555-66666'
    capsys.readouterr()

    assert fh.main(['--unsave', '1', url, '--format', 'json']) == 0
    captured = capsys.readouterr()
    assert [listing['title'] for listing in json.loads(captured.out)['listings']] == ['Mission Lofts']
    assert f'removed 2 saved listing(s) from {_saved_file(isolated_home)}' in captured.err
    assert _json_run(capsys, '--list-saved')['count'] == 1


def test_unsave_unknown_reference_exits_1_and_keeps_the_store(isolated_home, fake_realtor, capsys):
    assert fh.main([*SEARCH, '--save', '1']) == 0
    capsys.readouterr()

    assert fh.main(['--unsave', '1', '7']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'error: no listing number 7 (this list has 1 listing(s))' in captured.err
    assert _json_run(capsys, '--list-saved')['count'] == 1


MALFORMED_SAVED_STORES = [
    'not json',
    '[]',
    '{"version": 1}',
    '{"version": 1, "listings": {}}',
    '{"version": 1, "listings": [{"rent": 5}]}',
    '{"version": 1, "listings": ["x"]}',
    '{"version": 2, "listings": []}',
    '{"listings": []}',
    '[' * 200_000,
]


@pytest.mark.parametrize('content', MALFORMED_SAVED_STORES)
def test_malformed_saved_store_exits_1_before_any_request(isolated_home, fake_realtor, capsys, content):
    path = _saved_file(isolated_home)
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding='utf-8')

    for argv in (['--list-saved'], ['--unsave', '1'], [*SEARCH, '--save', '1']):
        assert fh.main(argv) == 1
        captured = capsys.readouterr()
        assert captured.out == ''
        assert f'{path}' in captured.err
        assert 'fix or remove it' in captured.err
    assert path.read_text(encoding='utf-8') == content
    assert fake_realtor == []


def test_malformed_saved_store_only_warns_on_a_plain_search(isolated_home, fake_realtor, capsys):
    path = _saved_file(isolated_home)
    path.parent.mkdir(parents=True)
    path.write_text('not json', encoding='utf-8')

    assert fh.main([*SEARCH, '--format', 'json']) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)['count'] == 4
    assert f'saved listings are not marked: cannot read {path}' in captured.err
    assert path.read_text(encoding='utf-8') == 'not json'


@pytest.mark.parametrize('ref', ['²', '①', '１'])
def test_non_ascii_digit_reference_is_not_a_number(fake_realtor, capsys, ref):
    assert fh.main([*SEARCH, '--save', ref]) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert f'error: no listing with URL {ref} in this list' in captured.err
    assert 'Traceback' not in captured.err


def test_saved_listing_accepts_whole_number_floats(isolated_home, capsys):
    path = _saved_file(isolated_home)
    path.parent.mkdir(parents=True)
    path.write_text('{"version": 1, "listings": [{"source": "realtor", "rent": 2500.0, "sqft": 900.0}]}', 'utf-8')

    listing = _json_run(capsys, '--list-saved')['listings'][0]
    assert (listing['rent'], listing['sqft']) == (2500, 900)


def test_saved_store_honours_xdg_data_home(isolated_home, monkeypatch, fake_realtor, capsys):
    monkeypatch.setenv('XDG_DATA_HOME', str(isolated_home / 'xdg-data'))
    assert fh.main([*SEARCH, '--save', '1']) == 0
    assert (isolated_home / 'xdg-data' / 'find_housing' / 'saved.json').exists()
    assert not _saved_file(isolated_home).exists()


@pytest.mark.parametrize(
    'argv',
    [
        ['--list-saved', '--save', '1'],
        ['--list-saved', '--watch'],
        ['--unsave', '1', '--new-only'],
        ['--city', 'austin', '--save', '1', '--watch'],
        ['--city', 'austin', '--save', '1', '--new-only'],
        ['--city', 'austin', '--save'],
        ['--unsave'],
    ],
)
def test_conflicting_store_options_exit_2(capsys, argv):
    _run_malformed(capsys, *argv)


def test_save_still_requires_a_city(capsys):
    assert '--city is required' in _run_malformed(capsys, '--save', '1')


# Watching a search

def _result(name: str, rent: int) -> dict:
    return {
        'href': f'https://www.realtor.com/rentals/details/{name}',
        'list_price': rent,
        'description': {'name': name, 'type': 'apartment'},
    }


@pytest.fixture
def market(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    results = [_result('alpha', 1000), _result('beta', 2000)]
    monkeypatch.setattr(fh, 'fetch_realtor_results', lambda query: list(results))
    return results


def _watch(capsys, *argv: str) -> dict[str, str]:
    payload = _json_run(capsys, *SEARCH, *argv)
    return {listing['title']: listing['watch'] for listing in payload['listings']}


def test_watch_flags_new_changed_and_seen_listings(market, capsys):
    assert _watch(capsys, '--watch') == {'alpha': 'new', 'beta': 'new'}
    assert _watch(capsys, '--watch') == {'alpha': 'seen', 'beta': 'seen'}

    market[1] = _result('beta', 1800)
    market.append(_result('gamma', 3000))
    assert _watch(capsys, '--watch') == {'alpha': 'seen', 'beta': 'changed', 'gamma': 'new'}
    assert _watch(capsys, '--watch') == {'alpha': 'seen', 'beta': 'seen', 'gamma': 'seen'}


def test_search_without_watch_leaves_the_flag_unset_and_the_state_untouched(isolated_home, market, capsys):
    assert _watch(capsys) == {'alpha': None, 'beta': None}
    assert not (isolated_home / '.local' / 'share' / 'find_housing' / 'watch.json').exists()
    assert _watch(capsys, '--watch') == {'alpha': 'new', 'beta': 'new'}


def test_new_only_implies_watch_and_hides_seen_listings(market, capsys):
    assert _watch(capsys, '--new-only') == {'alpha': 'new', 'beta': 'new'}
    assert _watch(capsys, '--new-only') == {}

    market.append(_result('gamma', 3000))
    assert _watch(capsys, '--new-only') == {'gamma': 'new'}


def test_watch_always_fetches_fresh_results(fake_realtor, capsys):
    assert fh.main(SEARCH) == 0
    assert fh.main([*SEARCH, '--watch']) == 0
    assert fh.main([*SEARCH, '--watch']) == 0
    assert len(fake_realtor) == 3
    assert 'using cached' not in capsys.readouterr().err


def test_watch_state_is_kept_per_search_but_ignores_the_result_cap(market, capsys):
    assert _watch(capsys, '--watch') == {'alpha': 'new', 'beta': 'new'}
    assert _watch(capsys, '--watch', '--limit', '1') == {'alpha': 'seen'}
    assert _watch(capsys, '--watch', '--max-rent', '5000') == {'alpha': 'new', 'beta': 'new'}


def test_watch_table_shows_the_status(market, capsys):
    assert fh.main([*SEARCH, '--save', '1']) == 0
    capsys.readouterr()

    assert fh.main([*SEARCH, '--watch']) == 0
    rows = capsys.readouterr().out.splitlines()[1:]
    assert [row.split()[7] for row in rows] == ['new,saved', 'new']


def test_watch_forgets_listings_not_seen_for_a_long_time(monkeypatch, market, capsys):
    now = fh._now()
    monkeypatch.setattr(fh, '_now', lambda: now - timedelta(days=fh.WATCH_MAX_AGE_DAYS + 1))
    assert _watch(capsys, '--watch') == {'alpha': 'new', 'beta': 'new'}
    monkeypatch.setattr(fh, '_now', lambda: now)
    assert _watch(capsys, '--watch') == {'alpha': 'new', 'beta': 'new'}


@pytest.mark.parametrize(
    'content',
    ['not json', '[]', '{"version": 1, "searches": []}', '{"searches": {}}', '{"version": 9, "searches": {}}'],
)
def test_malformed_watch_store_exits_1_before_any_request(isolated_home, fake_realtor, capsys, content):
    path = isolated_home / '.local' / 'share' / 'find_housing' / 'watch.json'
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding='utf-8')

    assert fh.main([*SEARCH, '--watch']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert f'{path}' in captured.err
    assert path.read_text(encoding='utf-8') == content
    assert fake_realtor == []
    assert fh.main(SEARCH) == 0


def test_watch_flags_identical_listings_in_one_run_the_same_way(market, capsys):
    market[:] = [{'list_price': 900, 'description': {'name': 'twin'}}] * 2
    payload = _json_run(capsys, *SEARCH, '--watch')
    assert [listing['watch'] for listing in payload['listings']] == ['new', 'new']


def test_watch_drops_searches_whose_listings_were_all_forgotten(isolated_home, monkeypatch, market, capsys):
    now = fh._now()
    monkeypatch.setattr(fh, '_now', lambda: now - timedelta(days=fh.WATCH_MAX_AGE_DAYS + 1))
    assert fh.main([*SEARCH, '--watch', '--max-rent', '5000']) == 0
    monkeypatch.setattr(fh, '_now', lambda: now)
    assert fh.main([*SEARCH, '--watch']) == 0

    stored = json.loads((isolated_home / '.local' / 'share' / 'find_housing' / 'watch.json').read_text('utf-8'))
    assert len(stored['searches']) == 1


# Review follow-ups

def test_cache_key_ignores_city_spelling_and_property_type_order(isolated_home, fake_realtor, capsys):
    assert fh.main(['--city', 'San  Francisco', '--source', 'realtor', '--property-type', 'house,condo']) == 0
    assert fh.main(['--city', ' san francisco ', '--source', 'realtor', '--property-type', 'condo,house']) == 0
    assert len(fake_realtor) == 1
    assert len(_cache_files(isolated_home)) == 1


def test_watch_history_ignores_city_spelling(market, capsys):
    assert fh.main(['--city', 'Denver', '--source', 'realtor', '--watch']) == 0
    capsys.readouterr()
    payload = _json_run(capsys, '--city', 'denver', '--source', 'realtor', '--watch')
    assert {listing['watch'] for listing in payload['listings']} == {'seen'}


def test_empty_results_are_not_cached(isolated_home, monkeypatch, capsys):
    calls: list[dict] = []
    monkeypatch.setattr(fh, 'fetch_realtor_results', lambda query: calls.append(query) or [])
    assert fh.main(SEARCH) == 0
    assert fh.main(SEARCH) == 0
    assert len(calls) == 2
    assert _cache_files(isolated_home) == []


def test_failed_cache_write_leaves_no_temporary_file(isolated_home, fake_realtor, capsys):
    criteria = _criteria('--source', 'realtor')
    fh.cache_path('realtor', criteria).mkdir(parents=True)

    assert fh.main(['--city', 'denver', '--source', 'realtor']) == 0
    assert 'could not update the cache' in capsys.readouterr().err
    assert list((isolated_home / '.cache' / 'find_housing').glob('*.tmp')) == []


@pytest.mark.parametrize(
    ('target', 'url'),
    [
        ('/rentals/details/x', 'https://www.realtor.com/rentals/details/x'),
        ('https://www.realtor.com/rentals/details/x', 'https://www.realtor.com/rentals/details/x'),
        ('https://rentals.realtor.com/x', 'https://rentals.realtor.com/x'),
        ('https://evil.example/rentals/details/x', None),
        ('https://www.realtor.com.evil.example/x', None),
        ('https://notrealtor.com/x', None),
        ('http://www.realtor.com/x', None),
        ('//evil.example/x', None),
        ('javascript:alert(1)', None),
        ('/a b', None),
        ('https://[bad', None),
        (None, None),
    ],
)
def test_listing_urls_stay_on_the_source_site(target, url):
    assert fh._site_url(fh.REALTOR_BASE_URL, target) == url


def test_zillow_off_site_detail_url_is_dropped():
    result = {'detailUrl': 'https://evil.example/homedetails/1_zpid/', 'address': 'x', 'unformattedPrice': 1}
    assert fh._parse_zillow_units(result)[0].url is None


# Studios only

def test_max_bedrooms_zero_is_kept_as_a_studio_filter():
    criteria = _criteria('--max-bedrooms', '0', '--min-bedrooms', '0', '--max-rent', '0')
    assert (criteria.min_bedrooms, criteria.max_bedrooms, criteria.max_rent) == (None, 0, None)
    assert _criteria().max_bedrooms is None


def test_studio_filter_reaches_every_source(craigslist_urls, fake_realtor, fake_zillow, capsys):
    assert fh.main(['--city', 'denver', '--source', 'all', '--max-bedrooms', '0']) == 0

    assert parse_qs(urlparse(craigslist_urls[0]).query)['max_bedrooms'] == ['0']
    assert fake_realtor[0]['beds_max'] == 0
    assert 'beds_min' not in fake_realtor[0]
    assert _zillow_state(fake_zillow[0][0])['filterState']['beds'] == {'min': 0, 'max': 0}


def test_studio_filter_keeps_only_studio_units(realtor_results, capsys):
    listings = fh.parse_realtor_results(realtor_results, _criteria('--max-bedrooms', '0'))
    assert [(listing.title, listing.rent, listing.bedrooms) for listing in listings] == [
        ('Mission Lofts', 1900, 0), (None, None, None),
    ]
    studios = _zillow_listings('--max-bedrooms', '0')
    assert [(listing.title, listing.rent, listing.bedrooms) for listing in studios] == [
        ('Mission Lofts', 1900, 0), (None, None, None),
    ]


def test_config_max_bedrooms_zero_means_studios(isolated_home, craigslist_urls, capsys):
    _write_config(isolated_home, '[find_housing]\ncity = denver\nmax_bedrooms = 0\n')
    assert _check_args(capsys)['max_bedrooms'] == 0
    assert fh.main([]) == 0
    assert parse_qs(urlparse(craigslist_urls[0]).query)['max_bedrooms'] == ['0']


def test_studio_filter_conflicts_with_a_positive_minimum(capsys):
    err = _run_malformed(capsys, '--city', 'denver', '--min-bedrooms', '1', '--max-bedrooms', '0')
    assert '--min-bedrooms must not exceed --max-bedrooms' in err


def test_unset_max_bedrooms_adds_no_bedroom_filter(craigslist_urls, fake_zillow, capsys):
    assert fh.main(['--city', 'denver', '--source', 'craigslist', '--source', 'zillow']) == 0
    assert 'max_bedrooms' not in parse_qs(urlparse(craigslist_urls[0]).query)
    assert fake_zillow[0][0] == 'https://www.zillow.com/homes/for_rent/denver_rb/'


TRIANGLE = '39.65,-105.05;39.65,-104.85;39.8,-104.85'
TRIANGLE_POINTS = ((39.65, -105.05), (39.65, -104.85), (39.8, -104.85))
TRIANGLE_RING = [[-105.05, 39.65], [-104.85, 39.65], [-104.85, 39.8], [-105.05, 39.65]]
SQUARE_POINTS = [[39.7, -105.0], [39.7, -104.9], [39.8, -104.9], [39.8, -105.0]]
BOWTIE_POINTS = [[39.65, -105.05], [39.8, -104.85], [39.65, -104.85], [39.8, -105.05]]
INSIDE_TRIANGLE = (39.68, -104.9)
OUTSIDE_TRIANGLE = (39.78, -105.0)


def _areas_file(home: Path) -> Path:
    return home / '.local' / 'share' / 'find_housing' / 'areas.json'


def _write_areas(home: Path, content: str) -> Path:
    path = _areas_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return path


def _map_request(url: str, method: str = 'GET', path: str = '', body: bytes | None = None, headers=None):
    """Send one request to the map page server; `path` is relative to the page URL unless it starts with '/'."""
    parsed = urlparse(url)
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    try:
        target = path if path.startswith('/') else parsed.path + path
        connection.request(method, target, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read().decode('utf-8'), dict(response.getheaders())
    finally:
        connection.close()


def _post_points(url: str, points) -> tuple[int, dict]:
    status, body, _ = _map_request(url, 'POST', 'area', json.dumps({'points': points}).encode('utf-8'))
    return status, json.loads(body)


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch):
    """Stand in for the user's browser: `use(act)` makes --draw call act(url) instead of opening a window."""
    opened: list[str] = []

    def use(act) -> list[str]:
        def fake_open(url):
            opened.append(url)
            return act(url) is not False

        monkeypatch.setattr(fh.webbrowser, 'open', fake_open)
        return opened

    return use


def test_parse_area_reads_points_rounds_them_and_drops_the_closing_one():
    raw = '39.650001,-105.05; 39.65,-104.85 ;39.8,-104.85;39.65,-105.05;'
    assert fh.parse_area(raw) == TRIANGLE_POINTS


@pytest.mark.parametrize(('raw', 'name'), [('home', 'home'), (' Capitol-Hill_2 ', 'capitol-hill_2'), ('9', '9')])
def test_parse_area_without_points_is_a_saved_area_name(raw, name):
    assert fh.parse_area(raw) == name


@pytest.mark.parametrize(
    ('raw', 'message'),
    [
        ('39.65,-105.05;39.65,-104.85', 'area needs 3 to 200 different points, got 2'),
        ('39.65,-105.05;39.65,-105.05;39.65,-105.05;39.8,-104.85', 'got 2'),
        ('39.65,-105.05;39.65,-104.85;north,-104.85', 'area points must look like lat,lon;lat,lon;lat,lon'),
        ('39.65,-105.05;39.65,-104.85;39.8', 'must be a latitude,longitude pair'),
        ('39.65,-105.05;39.65,-104.85;39.8,-104.85,7', 'must be a latitude,longitude pair'),
        ('39.65,-105.05;39.65,-104.85;nan,-104.85', 'must be a latitude,longitude pair'),
        ('39.65,-105.05;39.65,-104.85;91,-104.85', 'is not a latitude,longitude on Earth'),
        ('39.65,-105.05;39.65,-104.85;39.8,-181', 'is not a latitude,longitude on Earth'),
        ('39.65,-105.05;39.8,-104.85;39.65,-104.85;39.8,-105.05', 'without crossing or touching itself'),
        ('39.7,-105;39.7,-104.9;39.7,-104.8', 'without crossing or touching itself'),
        ('39.7,-105;39.7,-104.8;39.7,-104.9;39.8,-104.9', 'without crossing or touching itself'),
        ('39.7,-105;39.7,-104.9;39.8,-104.9;39.7,-104.9;39.6,-104.8', 'without crossing or touching itself'),
        ('39.7,-104.9;39.8,-104.9;39.8,-105;39.7,-105;39.7,-104.8', 'without crossing or touching itself'),
        ('39.7,-105;39.8,-104.9;39.8,-105;39.7,-104.9', 'without crossing or touching itself'),
        ('39.7,-105;39.7,-104.9;39.8,-105;39.8,-104.9', 'without crossing or touching itself'),
        (';'.join(f'{39 + index / 1000},{-105 + (index % 2) / 10}' for index in range(201)), 'got 201'),
        ('bad name!', 'area name'),
        ('', 'area name'),
        ('x' * 41, 'area name'),
    ],
)
def test_invalid_area_exits_2(capsys, raw, message):
    assert message in _run_malformed(capsys, '--city', 'denver', '--area', raw)


def test_area_outline_may_be_concave_or_have_straight_runs():
    notch = '39.7,-105;39.7,-104.9;39.7,-104.8;39.8,-104.8;39.75,-104.9;39.8,-105'
    area = fh.parse_area(notch)
    assert len(area) == 6
    assert fh.area_contains(area, 39.72, -104.9)
    assert not fh.area_contains(area, 39.78, -104.9)
    assert fh.area_contains(area, 39.78, -104.99)


@pytest.mark.parametrize(
    ('point', 'inside'),
    [(INSIDE_TRIANGLE, True), (OUTSIDE_TRIANGLE, False), ((39.6, -104.9), False), ((39.7, -104.8), False)],
)
def test_area_contains(point, inside):
    assert fh.area_contains(TRIANGLE_POINTS, *point) is inside


def test_area_contains_points_level_with_a_corner_of_a_concave_outline():
    area = fh.parse_area('39.7,-105;39.7,-104.8;39.8,-104.8;39.75,-104.9;39.8,-105')
    assert fh.area_contains(area, 39.75, -104.95)
    assert fh.area_contains(area, 39.75, -104.85)
    assert not fh.area_contains(area, 39.75, -105.01)
    assert not fh.area_contains(area, 39.75, -104.79)
    assert not fh.area_contains(area, 39.8, -104.9)


def test_square_area_is_valid_in_either_direction():
    assert len(fh.validate_area(SQUARE_POINTS)) == 4
    assert len(fh.validate_area(SQUARE_POINTS[::-1])) == 4


def test_craigslist_circle_centre_keeps_five_decimals():
    area = fh.parse_area('37.78193,-122.41971;37.78193,-122.39971;37.79193,-122.39971')
    params = parse_qs(urlparse(fh.build_search_url('san francisco', area=area)).query)
    assert (params['lat'], params['lon']) == (['37.78693'], ['-122.40971'])


def test_area_bounds_circle_and_geojson():
    assert fh.area_bounds(TRIANGLE_POINTS) == {'west': -105.05, 'east': -104.85, 'south': 39.65, 'north': 39.8}
    assert fh.area_geojson(TRIANGLE_POINTS) == {'type': 'Polygon', 'coordinates': [TRIANGLE_RING]}

    latitude, longitude, miles = fh.area_circle(TRIANGLE_POINTS)
    assert (latitude, longitude) == (39.725, -104.95)
    farthest = max(fh._miles_between((latitude, longitude), point) for point in TRIANGLE_POINTS)
    assert farthest <= miles < farthest + 1


def test_tiny_area_is_searched_with_a_one_mile_circle():
    block = fh.parse_area('39.7392,-104.9903;39.7392,-104.9893;39.74,-104.9893')
    assert fh.area_circle(block)[2] == 1


def test_area_appears_in_checked_args_and_defaults_to_unset(capsys):
    assert _check_args(capsys, '--city', 'denver', '--area', TRIANGLE)['area'] == [list(p) for p in TRIANGLE_POINTS]
    assert _check_args(capsys, '--city', 'denver', '--area', 'Home')['area'] == 'home'
    checked = _check_args(capsys, '--city', 'denver')
    assert (checked['area'], checked['draw'], checked['list_areas']) == (None, None, False)
    assert _criteria().area == ()
    assert _criteria('--area', TRIANGLE).area == TRIANGLE_POINTS


def test_area_reaches_every_source(craigslist_urls, fake_realtor, fake_zillow, capsys):
    assert fh.main(['--city', 'denver', '--source', 'all', '--area', TRIANGLE, '--max-rent', '2500']) == 0

    craigslist = parse_qs(urlparse(craigslist_urls[0]).query)
    assert (craigslist['lat'], craigslist['lon']) == (['39.72500'], ['-104.95000'])
    assert craigslist['search_distance'] == [str(fh.area_circle(TRIANGLE_POINTS)[2])]
    assert fake_realtor[0]['boundary'] == {'type': 'Polygon', 'coordinates': [TRIANGLE_RING]}
    assert fake_realtor[0]['price_max'] == 2500
    url = fake_zillow[0][0]
    assert url.startswith('https://www.zillow.com/homes/for_rent/?searchQueryState=')
    state = _zillow_state(url)
    assert state['mapBounds'] == {'west': -105.05, 'east': -104.85, 'south': 39.65, 'north': 39.8}
    assert state['isMapVisible'] is True
    assert state['filterState']['mp'] == {'max': 2500}
    assert 'searching Realtor.com rentals in the search area' in capsys.readouterr().err


def test_search_without_area_sends_no_location_filter(craigslist_urls, fake_realtor, fake_zillow, capsys):
    assert fh.main(['--city', 'denver', '--source', 'all']) == 0

    assert not {'lat', 'lon', 'search_distance'} & set(parse_qs(urlparse(craigslist_urls[0]).query))
    assert 'boundary' not in fake_realtor[0]
    assert fake_zillow[0][0] == 'https://www.zillow.com/homes/for_rent/denver_rb/'


def test_zillow_area_without_other_filters_still_asks_for_rentals_only():
    state = _zillow_state(fh.build_zillow_url('denver', area=TRIANGLE_POINTS))
    assert state['filterState'] == fh.ZILLOW_RENTALS_ONLY


def test_realtor_results_outside_the_area_are_dropped(realtor_results):
    positions = [INSIDE_TRIANGLE, OUTSIDE_TRIANGLE, None]
    for result, position in zip(realtor_results[:3], positions, strict=True):
        coordinate = {'lat': position[0], 'lon': position[1]} if position else None
        result['location']['address']['coordinate'] = coordinate

    everywhere = fh.parse_realtor_results(realtor_results[:3], _criteria())
    in_area = fh.parse_realtor_results(realtor_results[:3], _criteria('--area', TRIANGLE))

    assert [listing.rent for listing in everywhere] == [2850, 1900, 3100]
    assert [listing.rent for listing in in_area] == [2850, 3100]


def _zillow_page(results: list) -> str:
    data = {'props': {'pageProps': {'searchPageState': {'cat1': {'searchResults': {'listResults': results}}}}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


def test_zillow_results_outside_the_area_are_dropped():
    positions = [INSIDE_TRIANGLE, OUTSIDE_TRIANGLE, None, ('39.68', '-104.9')]
    results = [
        {'address': f'home {index}', 'unformattedPrice': 1000 + index}
        | ({'latLong': {'latitude': position[0], 'longitude': position[1]}} if position else {})
        for index, position in enumerate(positions)
    ]
    html = _zillow_page(results)

    everywhere = fh.parse_zillow_results(html, 'https://www.zillow.com/x', _criteria())
    in_area = fh.parse_zillow_results(html, 'https://www.zillow.com/x', _criteria('--area', TRIANGLE))

    assert [listing.rent for listing in everywhere] == [1000, 1001, 1002, 1003]
    assert [listing.rent for listing in in_area] == [1000, 1002, 1003]


HOME_SEARCH_QUERY = (
    'query GetHomeSearch($search_location: SearchLocation, $offset: Int) '
    '{ home_search(query: { search_location: $search_location status: for_rent }) }'
)


def _install_boundary_homeharvest(monkeypatch: pytest.MonkeyPatch, response: dict, query: str = HOME_SEARCH_QUERY):
    """Install a homeharvest stand-in whose scraper posts a lookup and a home search like the real one."""
    posts: list[tuple] = []

    class Scraper:
        def handle_location(self):
            posts.append(('lookup', {}, 'Search_suggestions'))
            return {'area_type': 'city', 'text': 'Denver, CO'}

        def _graphql_post(self, text, variables, operation_name):
            posts.append((text, variables, operation_name))
            return response

        def search(self):
            location = self.handle_location()
            self._graphql_post('query Other', {'id': 1}, 'Other')
            variables = {'search_location': {'location': location['text']}, 'offset': 0}
            return self._graphql_post(query, variables, 'GetHomeSearch')['data']['results']

    def scrape(**arguments):
        assert 'boundary' not in arguments
        return package.RealtorScraper().search()

    _install_homeharvest(monkeypatch, scrape)
    package = sys.modules['homeharvest']
    package.RealtorScraper = Scraper
    return posts, Scraper


def test_fetch_realtor_results_searches_the_boundary_instead_of_the_location(monkeypatch):
    posts, scraper = _install_boundary_homeharvest(monkeypatch, {'data': {'results': [{'list_price': 1}]}})
    boundary = fh.area_geojson(TRIANGLE_POINTS)

    results = fh.fetch_realtor_results({'location': 'denver', 'limit': 5, 'boundary': boundary})

    assert results == [{'list_price': 1}]
    assert posts[0] == ('query Other', {'id': 1}, 'Other')
    text, variables, operation = posts[1]
    assert text == (
        'query GetHomeSearch($boundary: GeoJSON, $offset: Int) { home_search(query: { boundary: $boundary '
        'status: for_rent }) }'
    )
    assert variables == {'offset': 0, 'boundary': boundary}
    assert operation == 'GetHomeSearch'
    assert sys.modules['homeharvest'].RealtorScraper is scraper


def test_fetch_realtor_results_without_boundary_looks_the_location_up(monkeypatch):
    posts, _ = _install_boundary_homeharvest(monkeypatch, {'data': {'results': []}})

    assert fh.fetch_realtor_results({'location': 'denver'}) == []
    assert posts[0][2] == 'Search_suggestions'
    variables = {'search_location': {'location': 'Denver, CO'}, 'offset': 0}
    assert posts[2] == (HOME_SEARCH_QUERY, variables, 'GetHomeSearch')


def test_fetch_realtor_results_reports_a_rejected_boundary(monkeypatch):
    response = {'errors': [{'message': 'polygon must not self-intersect'}], 'data': None}
    _, scraper = _install_boundary_homeharvest(monkeypatch, response)

    with pytest.raises(fh.FetchError, match='rejected the search area: polygon must not self-intersect'):
        fh.fetch_realtor_results({'location': 'denver', 'boundary': fh.area_geojson(TRIANGLE_POINTS)})
    assert sys.modules['homeharvest'].RealtorScraper is scraper


def test_fetch_realtor_results_fails_when_homeharvest_changed_its_query(monkeypatch):
    posts, _ = _install_boundary_homeharvest(monkeypatch, {'data': {'results': []}}, query='query GetHomeSearch { x }')

    with pytest.raises(fh.FetchError, match='cannot search an area'):
        fh.fetch_realtor_results({'location': 'denver', 'boundary': fh.area_geojson(TRIANGLE_POINTS)})
    assert [post[2] for post in posts] == ['Other']


def test_search_without_area_keeps_its_earlier_watch_key():
    digest = fh._criteria_digest(_criteria(), ('limit', 'details', 'headed'), sources=['realtor'])
    assert digest == 'a96bd146c0a5df6811622da7'


def test_area_is_part_of_the_cache_key(isolated_home, fake_realtor, capsys):
    other = '39.65,-105.05;39.65,-104.85;39.81,-104.85'
    for extra in ([], ['--area', TRIANGLE], ['--area', f'{TRIANGLE};39.65,-105.05'], ['--area', other]):
        assert fh.main([*SEARCH, *extra]) == 0

    assert len(fake_realtor) == 3
    assert len(_cache_files(isolated_home)) == 3


def test_watch_history_is_kept_per_area(market, capsys):
    assert set(_watch(capsys, '--watch').values()) == {'new'}
    assert set(_watch(capsys, '--watch', '--area', TRIANGLE).values()) == {'new'}
    assert set(_watch(capsys, '--watch', '--area', TRIANGLE).values()) == {'seen'}


def test_config_area_applies_and_cli_replaces_it(isolated_home, fake_realtor, capsys):
    _write_config(isolated_home, f'[find_housing]\ncity = denver\narea = "{TRIANGLE}"\n')
    assert _check_args(capsys)['area'] == [list(point) for point in TRIANGLE_POINTS]
    assert _check_args(capsys, '--area', 'home')['area'] == 'home'
    assert fh.main(['--source', 'realtor']) == 0
    assert fake_realtor[0]['boundary']['coordinates'] == [TRIANGLE_RING]


@pytest.mark.parametrize(
    ('value', 'message'),
    [
        ('39.65,-105.05;39.65,-104.85', 'area needs 3 to 200 different points'),
        ('not a name', 'area name'),
        ('', 'area name'),
    ],
)
def test_invalid_config_area_exits_2(isolated_home, capsys, value, message):
    path = _write_config(isolated_home, f'[find_housing]\ncity = denver\narea = {value}\n')
    err = _run_malformed(capsys, '--check-args')
    assert message in err
    assert str(path) in err


def test_unknown_area_name_exits_1_before_any_request(isolated_home, fake_realtor, capsys):
    fh.save_area('downtown', TRIANGLE_POINTS)

    assert fh.main([*SEARCH, '--area', 'home']) == 1

    captured = capsys.readouterr()
    assert captured.out == ''
    assert "no saved area 'home'" in captured.err
    assert '(saved: downtown); draw it with --draw home' in captured.err
    assert fake_realtor == []


def test_saved_area_is_searched_by_name(isolated_home, fake_realtor, capsys):
    fh.save_area('downtown', TRIANGLE_POINTS)

    assert fh.main([*SEARCH, '--area', 'Downtown']) == 0

    assert fake_realtor[0]['boundary']['coordinates'] == [TRIANGLE_RING]
    assert _areas_file(isolated_home).stat().st_mode & 0o777 == 0o600


def test_draw_serves_the_map_and_searches_the_drawn_area(isolated_home, browser, fake_realtor, capsys):
    seen: dict = {}

    def act(url):
        seen['page'] = _map_request(url)
        seen['crossing'] = _post_points(url, BOWTIE_POINTS)
        seen['drawn'] = _post_points(url, [[39.65, -105.05], [39.65, -104.85], [39.8000001, -104.85]])

    opened = browser(act)
    assert fh.main([*SEARCH, '--draw', 'Home', '--format', 'json']) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out)['count'] == 4
    assert re.fullmatch(r'http://127\.0\.0\.1:\d+/[\w-]{20,}/', opened[0])
    assert f'draw the search area at {opened[0]}' in captured.err
    assert f"saved the search area as 'home' in {_areas_file(isolated_home)}" in captured.err
    assert 'search it again with --area home' in captured.err

    status, page, headers = seen['page']
    nonce = re.search(r"script-src 'nonce-([\w-]+)'", headers['Content-Security-Policy']).group(1)
    assert status == 200
    assert headers['Content-Type'] == 'text/html; charset=utf-8'
    assert page.count(f'nonce="{nonce}"') == 4
    assert 'unpkg.com' not in headers['Content-Security-Policy']
    assert '__NONCE__' not in page and '__SETTINGS__' not in page
    assert '{"city": "san francisco", "points": [], "maxPoints": 200}' in page
    assert seen['crossing'] == (400, {'error': 'area outline must enclose an area without crossing or touching itself'})
    assert seen['drawn'] == (200, {'points': 3})

    assert fake_realtor[0]['boundary']['coordinates'] == [TRIANGLE_RING]
    stored = json.loads(_areas_file(isolated_home).read_text(encoding='utf-8'))
    assert stored == {'version': 1, 'areas': {'home': [list(point) for point in TRIANGLE_POINTS]}}
    assert _areas_file(isolated_home).stat().st_mode & 0o777 == 0o600


def test_drawn_area_is_reused_by_name_without_a_browser(isolated_home, browser, fake_realtor, capsys):
    opened = browser(lambda url: _post_points(url, SQUARE_POINTS))
    assert fh.main([*SEARCH, '--draw', '--cache-ttl', '0']) == 0
    assert fh.main([*SEARCH, '--area', 'last', '--cache-ttl', '0']) == 0

    assert len(opened) == 1
    square = fh.area_geojson(fh.validate_area(SQUARE_POINTS))
    assert fake_realtor[0]['boundary'] == fake_realtor[1]['boundary'] == square


def test_draw_shows_a_saved_area_for_redrawing_and_replaces_only_that_one(isolated_home, browser, fake_realtor, capsys):
    fh.save_area('home', TRIANGLE_POINTS)
    fh.save_area('work', TRIANGLE_POINTS)
    pages: list[str] = []

    def act(url):
        pages.append(_map_request(url)[1])
        _post_points(url, SQUARE_POINTS)

    browser(act)
    assert fh.main([*SEARCH, '--draw', 'home']) == 0

    assert '"points": [[39.65, -105.05], [39.65, -104.85], [39.8, -104.85]]' in pages[0]
    assert fh.load_areas() == {'home': fh.validate_area(SQUARE_POINTS), 'work': TRIANGLE_POINTS}


def test_draw_cancelled_in_the_browser_exits_1_without_searching(isolated_home, browser, fake_realtor, capsys):
    browser(lambda url: _map_request(url, 'POST', 'cancel', b'{}'))

    assert fh.main([*SEARCH, '--draw']) == 1

    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'error: drawing the search area was cancelled' in captured.err
    assert fake_realtor == []
    assert not _areas_file(isolated_home).exists()


def test_draw_times_out_when_nothing_is_drawn(isolated_home, monkeypatch, browser, fake_realtor, capsys):
    monkeypatch.setattr(fh, 'DRAW_TIMEOUT_SECONDS', 0.05)
    browser(lambda url: False)

    assert fh.main([*SEARCH, '--draw']) == 1

    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'no browser could be started; open that address by hand' in captured.err
    assert 'error: no search area was drawn within 0.05 s' in captured.err
    assert fake_realtor == []


def test_draw_interrupted_from_the_keyboard_exits_1(isolated_home, monkeypatch, fake_realtor, capsys):
    def interrupted(url):
        raise KeyboardInterrupt

    monkeypatch.setattr(fh.webbrowser, 'open', interrupted)

    assert fh.main([*SEARCH, '--draw']) == 1
    assert 'error: drawing the search area was interrupted' in capsys.readouterr().err
    assert fake_realtor == []


def test_drawn_area_is_searched_even_when_it_cannot_be_saved(isolated_home, monkeypatch, browser, fake_realtor, capsys):
    def broken_write(path, section, content):
        raise fh.StoreError(f'cannot write {path} (disk full)')

    monkeypatch.setattr(fh, '_write_store', broken_write)
    browser(lambda url: _post_points(url, SQUARE_POINTS))

    assert fh.main([*SEARCH, '--draw']) == 0

    err = capsys.readouterr().err
    assert 'the drawn search area is used for this search but was not saved' in err
    assert 'search it again' not in err
    assert fake_realtor[0]['boundary'] == fh.area_geojson(fh.validate_area(SQUARE_POINTS))


def test_browser_output_reaches_neither_stdout_nor_stderr(monkeypatch, capfd):
    def noisy(url):
        os.write(1, b'Opening in existing browser session.\n')
        os.write(2, b'browser warning\n')
        return True

    monkeypatch.setattr(fh.webbrowser, 'open', noisy)

    assert fh.open_browser('http://127.0.0.1:1/') is True
    os.write(1, b'results\n')
    os.write(2, b'messages\n')
    assert capfd.readouterr() == ('results\n', 'messages\n')


def test_open_browser_without_a_usable_browser_is_false(monkeypatch):
    def broken(url):
        raise fh.webbrowser.Error('no browser')

    monkeypatch.setattr(fh.webbrowser, 'open', broken)
    assert fh.open_browser('http://127.0.0.1:1/') is False


def test_map_server_only_answers_its_own_address_and_valid_requests(isolated_home, browser, fake_realtor, capsys):
    replies: dict = {}

    def act(url):
        replies['root'] = _map_request(url, path='/')[0]
        replies['other token'] = _map_request(url, path='/not-the-token/')[0]
        replies['other post'] = _map_request(url, 'POST', '/not-the-token/area', b'{}')[0]
        replies['not json'] = _map_request(url, 'POST', 'area', b'points')[:2]
        replies['no points'] = _map_request(url, 'POST', 'area', b'[1, 2]')[:2]
        replies['deep'] = _map_request(url, 'POST', 'area', b'[' * 60000)[0]
        size = {'Content-Length': str(fh.DRAW_MAX_BODY_BYTES + 1)}
        replies['large'] = _map_request(url, 'POST', 'area', headers=size)[:2]
        _map_request(url, 'POST', 'cancel', b'{}')

    browser(act)
    assert fh.main([*SEARCH, '--draw']) == 1

    assert (replies['root'], replies['other token'], replies['other post']) == (404, 404, 404)
    assert replies['not json'][0] == 400
    assert replies['no points'] == (400, '{"error": "area must be a list of latitude,longitude points"}')
    assert replies['deep'] == 400
    assert replies['large'] == (400, '{"error": "area request has no size or is too large"}')
    assert fake_realtor == []


def test_draw_page_escapes_the_city():
    page = fh.render_draw_page('</script><script>alert(1)</script>', TRIANGLE_POINTS, 'nonce-value')
    assert '<script>alert(1)' not in page
    assert '"city": "\\u003c/script>\\u003cscript>alert(1)\\u003c/script>"' in page
    assert page.count('nonce="nonce-value"') == 4


def test_missing_map_page_exits_1(isolated_home, monkeypatch, browser, fake_realtor, capsys):
    monkeypatch.setattr(fh, 'DRAW_PAGE', isolated_home / 'missing.html')
    opened = browser(lambda url: None)

    assert fh.main([*SEARCH, '--draw']) == 1

    assert 'error: cannot serve the map page' in capsys.readouterr().err
    assert opened == []


@pytest.mark.parametrize(
    'content',
    [
        'not json',
        '{"version": 1, "areas": []}',
        '{"version": 9, "areas": {}}',
        '{"version": 1, "areas": {"home": [[1, 2]]}}',
    ],
)
def test_malformed_area_store_exits_1_before_drawing_or_searching(
    isolated_home, browser, fake_realtor, capsys, content,
):
    path = _write_areas(isolated_home, content)
    opened = browser(lambda url: _post_points(url, SQUARE_POINTS))

    for argv in ([*SEARCH, '--draw'], [*SEARCH, '--area', 'home'], ['--list-areas']):
        assert fh.main(argv) == 1
        captured = capsys.readouterr()
        assert captured.out == ''
        assert str(path) in captured.err

    assert opened == []
    assert fake_realtor == []
    assert path.read_text(encoding='utf-8') == content
    assert fh.main(SEARCH) == 0


@pytest.mark.parametrize(
    ('argv', 'message'),
    [
        (['--city', 'denver', '--draw', '--area', 'home'], '--draw cannot be combined with --area'),
        (['--city', 'denver', '--draw', 'home', '--area', TRIANGLE], '--draw cannot be combined with --area'),
        (['--list-saved', '--draw'], '--list-saved and --unsave cannot be combined with'),
        (['--unsave', '1', '--draw', 'home'], '--list-saved and --unsave cannot be combined with'),
        (['--city', 'denver', '--draw', 'not a name'], 'area name'),
        (['--city', 'denver', '--draw', TRIANGLE], 'area name'),
        (['--draw'], '--city is required'),
    ],
)
def test_conflicting_or_invalid_draw_options_exit_2(capsys, argv, message):
    assert message in _run_malformed(capsys, *argv)


def test_draw_takes_the_place_of_a_config_area(isolated_home, browser, fake_realtor, capsys):
    _write_config(isolated_home, f'[find_housing]\ncity = denver\nsource = realtor\narea = {TRIANGLE}\n')
    checked = _check_args(capsys, '--draw')
    assert (checked['area'], checked['draw']) == (None, 'last')

    browser(lambda url: _post_points(url, SQUARE_POINTS))
    assert fh.main(['--draw']) == 0
    assert fake_realtor[0]['boundary'] == fh.area_geojson(fh.validate_area(SQUARE_POINTS))


def test_check_args_with_draw_opens_no_browser(browser, capsys):
    opened = browser(lambda url: None)
    assert _check_args(capsys, '--city', 'denver', '--draw', 'Home')['draw'] == 'home'
    assert opened == []


def test_list_areas_needs_no_city_or_network(isolated_home, real_default, fake_realtor, capsys):
    assert fh.main(['--list-areas']) == 0
    assert capsys.readouterr().out == 'No saved areas.\n'
    assert fh.main(['--list-areas', '--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out) == {'areas': []}

    fh.save_area('home', TRIANGLE_POINTS)
    fh.save_area('work', fh.validate_area(SQUARE_POINTS))

    assert fh.main(['--list-areas']) == 0
    assert capsys.readouterr().out.splitlines() == [
        'NAME  POINTS  SOUTH  WEST     NORTH  EAST',
        'home  3       39.65  -105.05  39.8   -104.85',
        'work  4       39.7   -105.0   39.8   -104.9',
    ]
    assert fh.main(['--list-areas', '--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out) == {
        'areas': [
            {'name': 'home', 'points': [list(point) for point in TRIANGLE_POINTS]},
            {'name': 'work', 'points': SQUARE_POINTS},
        ],
    }
    assert fake_realtor == []


def test_list_areas_works_without_third_party_deps():
    result = _run_without_deps('--list-areas', '--format', 'json')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'areas': []}


HARVEST_URL = 'https://www.realtor.com/rentals/details/8305-Harvest-Ln-1-8319_Highlands-Ranch_CO_80126_M94314-37743'
GROVE_URL = 'https://www.realtor.com/rentals/details/The-Grove_Lakewood_CO_80214_M11111-22222'
MAP_LISTINGS = [
    {'source': 'realtor', 'title': '8305 Harvest Ln # 1-8319', 'url': HARVEST_URL, 'rent': 1450, 'bedrooms': 2,
     'bathrooms': 1.0, 'sqft': 900, 'property_type': 'apartment', 'location': 'Highlands Ranch, CO',
     'fit': {'tier': 'target', 'area': 'Highlands Ranch', 'zip': '80126', 'flags': ['garage']}, 'sqft_source': 'body'},
    {'source': 'realtor', 'title': '8305 Harvest Ln Apt 2', 'url': HARVEST_URL.replace('1-8319', '2'), 'rent': 1900,
     'location': 'Highlands Ranch, CO'},
    {'source': 'realtor', 'title': 'The Grove', 'url': GROVE_URL, 'rent': 1650, 'location': 'Lakewood, CO',
     'body': 'Tour The Grove </script><b>today</b>.'},
    {'source': 'craigslist', 'title': 'Sunny room', 'url': 'https://denver.craigslist.org/apa/1.html'},
]
HARVEST_QUERY = '8305 harvest ln, highlands ranch, co 80126'


@pytest.fixture
def fake_geocode(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answer geocoding requests from a table instead of Nominatim, without the pause between requests."""
    asked: list[str] = []
    places = {HARVEST_QUERY: (39.55, -104.97, False, None), '80214': (39.74, -105.07, True, None)}

    def fake_request(query):
        asked.append(query)
        return places.get(query)

    monkeypatch.setattr(fh, 'request_geocode', fake_request)
    monkeypatch.setattr(fh, 'GEOCODE_INTERVAL_SECONDS', 0)
    return asked


def _listing_file(tmp_path: Path, listings: list = MAP_LISTINGS, **extra) -> str:
    path = tmp_path / 'listings.json'
    path.write_text(json.dumps({'city': 'denver', 'count': len(listings), 'listings': listings, **extra}))
    return str(path)


def _map_data(page: str) -> dict:
    data = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.DOTALL)
    return json.loads(data.group(1))


@pytest.mark.parametrize(
    ('title', 'street'),
    [
        ('8167 W 9th Ave', '8167 W 9th Ave'),
        ('1330 Zephyr St Apt 20', '1330 Zephyr St'),
        ('9123 W Cedar Dr Unit D', '9123 W Cedar Dr'),
        ('8305 Harvest Ln # 1-8319', '8305 Harvest Ln'),
        ('7670 W 61st Ave #7700', '7670 W 61st Ave'),
        ('8101-8195 W 9th Ave Unit 8121', '8101 W 9th Ave'),
        ('670-680-690 N Pearl St # 670-11', '670 N Pearl St'),
        ('75 75 Harrison St Duplex-75 Harrison St Unit B', '75 Harrison St'),
        ('2700 Federal Blvd | Updated Apartments Near Downtown', '2700 Federal Blvd'),
        ('213 S. Ingalls', '213 S Ingalls'),
        ('3650 S Broadway', '3650 S Broadway'),
        ('100 Main St NW, Suite 4', '100 Main St NW'),
        ('701 28th St', '701 28th St'),
        ('The Grove', None),
        ('Westminster Park Plaza Apartment Homes 2740', None),
        ('2 bed apartment near the park', None),
        ('1500 sqft townhouse', None),
        ('', None),
        (None, None),
    ],
)
def test_street_address_drops_units_and_rejects_names(title, street):
    assert fh.street_address(title) == street


@pytest.mark.parametrize(
    ('body', 'street'),
    [
        ('Welcome to 3351 N Lafayette St, an apartment community in Cole.', '3351 N Lafayette St'),
        ('The homes at 1183 and 1203 Lamar Street offer comfortable living.', '1203 Lamar Street'),
        ('A 10 Minute Drive from downtown, at 4580 Tejon St.', '4580 Tejon St'),
        ('Situated at 12051225 Yukon St, Station West has 76 affordable units.', None),
        ('Two blocks from 6th Ave and Wadsworth Blvd.', None),
        ('', None),
        (None, None),
    ],
)
def test_body_address_finds_a_written_out_street_address(body, street):
    assert fh.body_address(body) == street


def test_url_address_reads_street_city_and_zip():
    assert fh.url_address(HARVEST_URL) == ('8305 Harvest Ln, Highlands Ranch, CO 80126', '80126')
    assert fh.url_address(GROVE_URL) == (None, '80214')
    assert fh.url_address('https://denver.craigslist.org/apa/1.html') == (None, None)
    assert fh.url_address(None) == (None, None)


def test_normalize_query_ignores_case_spacing_and_periods():
    assert fh.normalize_query('  213 S. Ingalls ,Lakewood,  CO 80226 ') == '213 s ingalls, lakewood, co 80226'


def test_geocode_queries_run_from_street_address_to_zip_centroid():
    grove = fh.listing_from_dict({**MAP_LISTINGS[2], 'body': 'Visit us at 1205 Yukon St today.'})
    assert fh.geocode_queries(grove) == [
        ('1205 Yukon St, Lakewood, CO 80214', False),
        ('The Grove, Lakewood, CO 80214', False),
        ('80214', True),
        ('Lakewood, CO', True),
    ]
    harvest = fh.listing_from_dict(MAP_LISTINGS[0])
    assert fh.geocode_queries(harvest) == [
        ('8305 Harvest Ln, Highlands Ranch, CO 80126', False),
        ('80126', True),
        ('Highlands Ranch, CO', True),
    ]
    bare = fh.Listing(source='craigslist', title='Sunny room', location='Golden, CO')
    assert fh.geocode_queries(bare, '80401')[-2:] == [('80401', True), ('Golden, CO', True)]
    assert fh.geocode_queries(fh.Listing(source='craigslist')) == []


def test_geocoder_asks_once_and_answers_from_the_disk_cache(isolated_home, fake_geocode):
    geocoder = fh.Geocoder()
    assert geocoder.locate('8305 Harvest Ln, Highlands Ranch, CO 80126') == (39.55, -104.97, False, None)
    assert geocoder.locate('8305 HARVEST LN,  Highlands Ranch, CO 80126') == (39.55, -104.97, False, None)
    assert geocoder.locate('Nowhere, CO') is None
    geocoder.save()
    assert fake_geocode == [HARVEST_QUERY, 'nowhere, co']

    path = isolated_home / '.cache' / 'find_housing' / 'geocode.json'
    assert json.loads(path.read_text())['places'] == {HARVEST_QUERY: [39.55, -104.97, False, None], 'nowhere, co': None}
    assert path.stat().st_mode & 0o777 == 0o600

    again = fh.Geocoder()
    assert again.locate(HARVEST_QUERY) == (39.55, -104.97, False, None)
    assert again.locate('Nowhere, CO') is None
    assert again.requests == 0
    assert len(fake_geocode) == 2


def test_geocoder_honours_xdg_cache_home(tmp_path, monkeypatch, fake_geocode):
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'xdg'))
    geocoder = fh.Geocoder()
    geocoder.locate('80214')
    geocoder.save()
    assert (tmp_path / 'xdg' / 'find_housing' / 'geocode.json').is_file()


def test_geocoder_ignores_a_malformed_cache(isolated_home, fake_geocode, capsys):
    path = isolated_home / '.cache' / 'find_housing' / 'geocode.json'
    path.parent.mkdir(parents=True)
    path.write_text('{not json')
    assert fh.Geocoder().known == {}
    assert 'ignoring the unreadable geocode cache' in capsys.readouterr().err

    places = {'a': [1, 2, False, '80214'], 'b': [91, 0, False, None], 'c': 'x', 'd': None, 'e': [1, 2, False]}
    path.write_text(json.dumps({'places': places}))
    assert fh.Geocoder().known == {'a': (1.0, 2.0, False, '80214'), 'd': None}


def test_geocoder_waits_between_requests(isolated_home, monkeypatch, fake_geocode):
    naps: list[float] = []
    monkeypatch.setattr(fh, 'GEOCODE_INTERVAL_SECONDS', 1.1)
    monkeypatch.setattr(fh.time, 'monotonic', lambda: 100.0)
    monkeypatch.setattr(fh.time, 'sleep', naps.append)
    geocoder = fh.Geocoder()
    for query in ('a', 'b', 'c', 'a'):
        geocoder.locate(query)
    assert naps == [1.1, 1.1]


def test_geocoder_does_not_cache_failures_and_stops_after_repeated_ones(isolated_home, monkeypatch, capsys):
    asked: list[str] = []

    def failing_request(query):
        asked.append(query)
        raise fh.FetchError(f'geocoding {query!r} failed (URLError: down)')

    monkeypatch.setattr(fh, 'request_geocode', failing_request)
    monkeypatch.setattr(fh, 'GEOCODE_INTERVAL_SECONDS', 0)
    geocoder = fh.Geocoder()
    assert [geocoder.locate(query) for query in 'abcde'] == [None] * 5
    geocoder.save()

    assert asked == ['a', 'b', 'c']
    assert geocoder.known == {}
    assert not (isolated_home / '.cache' / 'find_housing' / 'geocode.json').exists()
    assert 'geocoding stopped after repeated failures' in capsys.readouterr().err


class _Reply:
    def __init__(self, body: str):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def read(self) -> bytes:
        return self.body.encode('utf-8')


def test_request_geocode_follows_the_nominatim_usage_policy(monkeypatch):
    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        return _Reply(
            '[{"lat": "39.74", "lon": "-105.07", "class": "place", "type": "house",'
            ' "address": {"postcode": "80214-1234"}}]'
        )

    monkeypatch.setattr(fh.urllib.request, 'urlopen', fake_urlopen)
    assert fh.request_geocode('1205 yukon st, lakewood, co 80214') == (39.74, -105.07, False, '80214')
    assert fh.request_geocode('80214') == (39.74, -105.07, False, '80214')

    street, zip_code = (urlparse(request.full_url) for request in requests)
    assert (street.scheme, street.netloc, street.path) == ('https', 'nominatim.openstreetmap.org', '/search')
    assert parse_qs(street.query) == {
        'format': ['json'], 'limit': ['1'], 'countrycodes': ['us'], 'addressdetails': ['1'],
        'q': ['1205 yukon st, lakewood, co 80214'],
    }
    assert parse_qs(zip_code.query)['postalcode'] == ['80214']
    assert [dict(request.header_items()) for request in requests] == [{'User-agent': 'find-housing/1.0'}] * 2


@pytest.mark.parametrize(
    ('reply', 'place'),
    [
        ('[]', None),
        ('[{"lat": "39.7", "lon": "-105.0", "class": "building", "type": "apartments"}]', (39.7, -105.0, False, None)),
        ('[{"lat": "39.7", "lon": "-105.0", "class": "highway", "type": "residential"}]', (39.7, -105.0, True, None)),
        ('[{"lat": "39.7", "lon": "-105.0", "class": "place", "type": "postcode"}]', (39.7, -105.0, True, None)),
        ('[{"lat": "39.7", "lon": "-105.0", "class": "boundary", "type": "administrative"}]', (39.7, -105.0, True, None)),
    ],
)
def test_request_geocode_tells_buildings_from_streets_and_areas(monkeypatch, reply, place):
    monkeypatch.setattr(fh.urllib.request, 'urlopen', lambda request, timeout: _Reply(reply))
    assert fh.request_geocode('somewhere') == place


@pytest.mark.parametrize(
    'reply', ['<html>', '{"error": "busy"}', '[{"lat": "north", "lon": "1"}]', '[{"lat": "95", "lon": "1"}]'],
)
def test_request_geocode_raises_fetch_error_on_unusable_replies(monkeypatch, reply):
    monkeypatch.setattr(fh.urllib.request, 'urlopen', lambda request, timeout: _Reply(reply))
    with pytest.raises(fh.FetchError):
        fh.request_geocode('somewhere')


def test_request_geocode_raises_fetch_error_when_the_network_fails(monkeypatch):
    def refuse(request, timeout):
        raise OSError('connection refused')

    monkeypatch.setattr(fh.urllib.request, 'urlopen', refuse)
    with pytest.raises(fh.FetchError, match='connection refused'):
        fh.request_geocode('somewhere')


def test_locate_listing_prefers_a_building_over_a_street_and_a_street_over_the_zip(isolated_home, monkeypatch):
    answers = {
        '1205 yukon st, lakewood, co 80214': (39.70, -105.08, True, None),
        'the grove, lakewood, co 80214': (39.71, -105.09, False, None),
        '80214': (39.74, -105.07, True, None),
    }
    asked: list[str] = []
    monkeypatch.setattr(fh, 'request_geocode', lambda query: asked.append(query) or answers.get(query))
    monkeypatch.setattr(fh, 'GEOCODE_INTERVAL_SECONDS', 0)
    grove = fh.listing_from_dict({**MAP_LISTINGS[2], 'body': 'Visit us at 1205 Yukon St today.'})

    assert fh.locate_listing(grove, None, fh.Geocoder()) == ('The Grove, Lakewood, CO 80214', (39.71, -105.09, False, None))
    del answers['the grove, lakewood, co 80214']
    asked.clear()
    assert fh.locate_listing(grove, None, fh.Geocoder()) == (
        '1205 Yukon St, Lakewood, CO 80214', (39.70, -105.08, True, None),
    )
    assert '80214' not in asked
    del answers['1205 yukon st, lakewood, co 80214']
    assert fh.locate_listing(grove, None, fh.Geocoder()) == ('ZIP 80214', (39.74, -105.07, True, None))
    answers.clear()
    assert fh.locate_listing(grove, None, fh.Geocoder()) is None


def test_locate_listing_retries_a_street_without_its_direction(isolated_home, monkeypatch):
    directed, plain = '888 n logan st, denver, co 80203', '888 logan st, denver, co 80203'
    answers = {directed: (39.72, -104.98, True, '80203'), plain: (39.73, -104.98, False, '80203')}
    monkeypatch.setattr(fh, 'request_geocode', lambda query: answers.get(query))
    monkeypatch.setattr(fh, 'GEOCODE_INTERVAL_SECONDS', 0)
    listing = fh.Listing(source='realtor', title='888 N Logan St Apt 6I', location='Denver, CO')

    found = fh.locate_listing(listing, '80203', fh.Geocoder())
    assert found == ('888 N Logan St, Denver, CO 80203', (39.73, -104.98, False, '80203'))

    (isolated_home / '.cache' / 'find_housing' / 'geocode.json').unlink(missing_ok=True)
    answers[plain] = (39.70, -104.98, False, '80209')
    assert fh.locate_listing(listing, '80203', fh.Geocoder())[1] == (39.72, -104.98, True, '80203')
    answers[plain] = (39.73, -104.98, True, '80203')
    assert fh.locate_listing(listing, '80203', fh.Geocoder())[1] == (39.72, -104.98, True, '80203')


def test_from_json_maps_listings_one_pin_per_building(isolated_home, tmp_path, fake_geocode, capsys):
    output = tmp_path / 'map.html'
    source = _listing_file(tmp_path, filter={'rules': 'by hand'})
    assert fh.main(['--source', source, '--format', 'map', '--output', str(output)]) == 0

    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'mapped 2 listing(s) exactly and 1 approximately on 2 pin(s); 1 not mapped' in captured.err
    page = output.read_text()
    data = _map_data(page)
    assert data['city'] == 'denver'
    assert data['pins'] == [
        {'lat': 39.55, 'lon': -104.97, 'approximate': False, 'listings': [0, 1],
         'place': '8305 Harvest Ln, Highlands Ranch, CO 80126'},
        {'lat': 39.74, 'lon': -105.07, 'approximate': True, 'listings': [2], 'place': 'ZIP 80214'},
    ]
    assert data['unmapped'] == [3]
    assert [listing['title'] for listing in data['listings']] == [item['title'] for item in MAP_LISTINGS]
    assert (data['listings'][0]['area'], data['listings'][0]['flags']) == ('Highlands Ranch', ['garage'])
    assert (data['listings'][1]['area'], data['listings'][1]['flags']) == (None, [])
    assert 'sqft_source' not in data['listings'][0]
    assert fake_geocode.count(HARVEST_QUERY) == 1


def test_map_page_is_standalone_and_escapes_listing_text(isolated_home, tmp_path, fake_geocode, capsys):
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map', '--output', '-']) == 0
    page = capsys.readouterr().out

    assert '__DATA__' not in page and '__NONCE__' not in page and '__POLICY__' not in page
    assert '</script><b>' not in page
    assert _map_data(page)['listings'][2]['body'] == 'Tour The Grove </script><b>today</b>.'
    nonce = re.search(r"script-src 'nonce-([\w-]+)'", page).group(1)
    assert page.count(f'nonce="{nonce}"') == 4
    assert 'https://tile.openstreetmap.org/{z}/{x}/{y}.png' in page
    assert 'img-src https://tile.openstreetmap.org data:' in page
    assert '<meta name="referrer" content="origin">' in page
    assert 'OpenStreetMap</a> contributors' in page
    assert re.findall(r'<(?:link|script)[^>]*(?:src|href)="(https?://[^"]+)"', page) == [
        'https://unpkg.com/leaflet@1.9.4/dist/leaflet.css', 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js',
    ]


def test_second_map_run_needs_no_geocoding_request(isolated_home, tmp_path, fake_geocode, capsys):
    argv = ['--source', _listing_file(tmp_path), '--format', 'map', '--output', str(tmp_path / 'map.html')]
    assert fh.main(argv) == 0
    requests = len(fake_geocode)
    assert requests > 0
    assert fh.main(argv) == 0
    assert len(fake_geocode) == requests
    assert capsys.readouterr().err.count('mapped 2 listing(s) exactly and 1 approximately') == 2


def test_map_survives_geocoding_failures(isolated_home, tmp_path, monkeypatch, capsys):
    def failing_request(query):
        raise fh.FetchError('geocoding failed (URLError: down)')

    monkeypatch.setattr(fh, 'request_geocode', failing_request)
    monkeypatch.setattr(fh, 'GEOCODE_INTERVAL_SECONDS', 0)
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map', '--output', '-']) == 0

    captured = capsys.readouterr()
    data = _map_data(captured.out)
    assert (data['pins'], data['unmapped']) == ([], [0, 1, 2, 3])
    assert 'mapped 0 listing(s) exactly and 0 approximately on 0 pin(s); 4 not mapped' in captured.err


def test_rent_bands_colour_the_pins(isolated_home, tmp_path, fake_geocode, capsys):
    source = _listing_file(tmp_path)
    assert fh.main(['--source', source, '--format', 'map', '--output', '-', '--rent-bands', '1800,1500']) == 0
    data = _map_data(capsys.readouterr().out)
    assert [band['max'] for band in data['bands']] == [1500, 1800]
    assert len({*(band['color'] for band in data['bands']), data['aboveColor']}) == 3

    assert fh.main(['--source', source, '--format', 'map', '--output', '-']) == 0
    assert [band['max'] for band in _map_data(capsys.readouterr().out)['bands']] == [1450, 1650]


@pytest.mark.parametrize(
    ('rents', 'bands'),
    [
        ([], ()),
        ([1500], (1500,)),
        ([1500, 1500, 1500], (1500,)),
        ([1000, 1200, 1400, 1600, 1800], (1200, 1400, 1600)),
        ([1210, 1220, 1230, 1240, 2000], (1200, 1250)),
        ([1490, 1500, 1510], (1500,)),
    ],
)
def test_derive_rent_bands_uses_rounded_quartiles(rents, bands):
    assert fh.derive_rent_bands(rents) == bands


@pytest.mark.parametrize('raw', ['', 'cheap', '0,1500', '-5', '1,2,3,4,5,6'])
def test_malformed_rent_bands_exit_2(capsys, raw):
    err = _run_malformed(capsys, '--source', 'x.json', '--format', 'map', f'--rent-bands={raw}')
    assert 'rent bands' in err


def test_rent_bands_need_the_map_format(capsys):
    assert '--rent-bands needs --format map' in _run_malformed(capsys, '--city', 'austin', '--rent-bands', '1500')


@pytest.mark.parametrize(
    ('option', 'message'),
    [
        (['--watch'], '--watch and --new-only need site sources only'),
        (['--new-only', '--source', 'realtor', '--city', 'denver'], '--watch and --new-only need site sources only'),
        (['--draw'], '--draw needs a site source to search'),
    ],
)
def test_file_sources_reject_watching_and_drawing(capsys, option, message):
    assert message in _run_malformed(capsys, '--source', 'x.json', *option)


def test_from_json_flag_is_gone(capsys):
    assert 'unrecognized arguments: --from-json' in _run_malformed(capsys, '--from-json', 'x.json')


def test_from_json_prints_the_listings_as_table_and_json(tmp_path, capsys):
    source = _listing_file(tmp_path)
    assert fh.main(['--source', source]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert len(rows) == 5 and '8305 Harvest Ln # 1-8319' in rows[1]

    payload = _json_run(capsys, '--source', source)
    assert (payload['city'], payload['count'], payload['page']) == ('denver', 4, 1)
    assert payload['listings'][0]['fit'] == MAP_LISTINGS[0]['fit']
    assert all('fit' not in listing and 'sqft_source' not in listing for listing in payload['listings'][1:])


@pytest.mark.parametrize(
    ('content', 'message'),
    [
        (None, 'cannot read the listings'),
        ('{not json', 'cannot read the listings'),
        ('[1, 2]', 'holds no "listings" list'),
        ('{"listings": {}}', 'holds no "listings" list'),
        ('{"listings": [{"source": "realtor"}, {"title": "no source"}]}', 'listing 2 is not usable'),
        ('{"listings": [{"source": "realtor", "rent": "cheap"}]}', 'listing 1 is not usable'),
    ],
)
def test_unusable_listing_file_exits_1(tmp_path, capsys, content, message):
    path = tmp_path / 'listings.json'
    if content is not None:
        path.write_text(content)
    assert fh.main(['--source', str(path), '--format', 'map']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert message in captured.err and 'Traceback' not in captured.err


def test_unwritable_output_exits_1(isolated_home, tmp_path, fake_geocode, capsys):
    target = tmp_path / 'missing' / 'map.html'
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map', '--output', str(target)]) == 1
    assert 'cannot write' in capsys.readouterr().err


def test_missing_map_template_exits_1(isolated_home, tmp_path, monkeypatch, fake_geocode, capsys):
    monkeypatch.setattr(fh, 'MAP_PAGE', tmp_path / 'gone.html')
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map']) == 1
    assert 'cannot read the map page' in capsys.readouterr().err


def test_search_results_can_be_mapped_into_a_file(isolated_home, tmp_path, fake_realtor, fake_geocode, capsys):
    output = tmp_path / 'map.html'
    assert fh.main([*SEARCH, '--format', 'map', '--output', str(output)]) == 0
    captured = capsys.readouterr()
    data = _map_data(output.read_text())
    assert captured.out == ''
    assert data['city'] == 'san francisco'
    assert len(data['listings']) == len(data['unmapped']) > 0
    assert f'wrote {output}' in captured.err


def test_output_writes_json_to_a_file(isolated_home, tmp_path, fake_realtor, capsys):
    output = tmp_path / 'listings.json'
    assert fh.main([*SEARCH, '--format', 'json', '--output', str(output)]) == 0
    assert capsys.readouterr().out == ''
    payload = json.loads(output.read_text())
    assert payload['count'] == len(payload['listings']) > 0

    assert fh.main(['--source', str(output), '--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out)['listings'] == payload['listings']


def test_geocode_cache_survives_the_pruning_of_search_results(isolated_home, fake_realtor, fake_geocode, capsys):
    geocoder = fh.Geocoder()
    geocoder.locate('80214')
    geocoder.save()
    old = time.time() - fh.CACHE_MAX_AGE_SECONDS - 60
    os.utime(geocoder.path, (old, old))

    assert fh.main(SEARCH) == 0
    assert geocoder.path.is_file()


def test_from_json_map_works_without_third_party_deps(tmp_path):
    result = _run_without_deps('--source', _listing_file(tmp_path, listings=[]), '--format', 'map', '--output', '-')
    assert result.returncode == 0, result.stderr
    assert _map_data(result.stdout)['listings'] == []
    assert 'mapped 0 listing(s) exactly and 0 approximately on 0 pin(s); 0 not mapped' in result.stderr


def test_map_without_output_is_served_and_opened_in_the_browser(
    isolated_home, tmp_path, fake_geocode, browser, monkeypatch, capsys,
):
    seen: dict = {}

    def act(url):
        seen['page'] = _map_request(url)
        seen['other'] = _map_request(url, path='/')[0]

    opened = browser(act)
    waited: list[bool] = []
    monkeypatch.setattr(fh, 'wait_for_interrupt', lambda: waited.append(True))
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map']) == 0

    captured = capsys.readouterr()
    assert captured.out == ''
    assert re.fullmatch(r'http://127\.0\.0\.1:\d+/[\w-]{20,}/', opened[0])
    assert f'showing the map at {opened[0]} (press Ctrl+C to stop' in captured.err
    assert waited == [True]
    status, page, headers = seen['page']
    assert status == 200 and len(_map_data(page)['listings']) == 4
    assert headers['Content-Type'] == 'text/html; charset=utf-8' and headers['Cache-Control'] == 'no-store'
    assert seen['other'] == 404
    with pytest.raises(OSError):
        _map_request(opened[0])


def test_map_without_a_browser_names_the_address(isolated_home, tmp_path, fake_geocode, browser, monkeypatch, capsys):
    browser(lambda url: False)
    monkeypatch.setattr(fh, 'wait_for_interrupt', lambda: None)
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map']) == 0
    assert 'no browser could be started; open that address by hand' in capsys.readouterr().err


def test_wait_for_interrupt_returns_on_ctrl_c(monkeypatch):
    class Interrupted:
        def wait(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(fh.threading, 'Event', Interrupted)
    assert fh.wait_for_interrupt() is None


@pytest.mark.parametrize(
    'argv', [['--list-sources'], ['--list-areas'], ['--list-saved'], ['--city', 'denver', '--check-args']],
)
def test_output_file_takes_what_any_action_prints(isolated_home, tmp_path, capsys, argv):
    assert fh.main(argv) == 0
    printed = capsys.readouterr().out
    target = tmp_path / 'out.txt'

    assert fh.main([*argv, '--output', str(target)]) == 0
    captured = capsys.readouterr()
    assert captured.out == '' and f'wrote {target}' in captured.err
    if argv[-1] == '--check-args':
        assert json.loads(target.read_text())['output'] == str(target)
    else:
        assert target.read_text() == printed

    assert fh.main([*argv, '--output', str(tmp_path / 'missing' / 'out.txt')]) == 1
    assert 'error: cannot write' in capsys.readouterr().err


def test_search_filters_apply_to_the_listings_of_a_file(tmp_path, capsys):
    source = _listing_file(tmp_path)
    kept = _json_run(capsys, '--source', f'j:{source}', '--max-rent', '1650')['listings']
    assert [item['rent'] for item in kept] == [1450, 1650, None]
    assert _json_run(capsys, '--source', source, '--min-bedrooms', '3', '--property-type', 'house')['count'] == 3

    word = MAP_LISTINGS[2]['title'].split()[0]
    assert [item['title'] for item in _json_run(capsys, '--source', source, '--query', word)['listings']] == [
        item['title'] for item in MAP_LISTINGS if word.lower() in ' '.join(
            filter(None, (item['title'], item.get('location'), item.get('body')))).lower()
    ]

    paged = _json_run(capsys, '--source', source, '--limit', '3', '--page', '2')
    assert (paged['count'], paged['page'], paged['next_page']) == (1, 2, None)


def test_file_and_site_sources_combine_and_drop_repeats(tmp_path, fake_realtor, capsys):
    site = _json_run(capsys, *SEARCH)['listings']
    first = {**site[0], 'review': {'status': 'included', 'rating': 4, 'notes': ' near the park ', 'bogus': 1}}
    extra = {'source': 'craigslist', 'title': 'Carriage house', 'rent': 1200}
    source = _listing_file(tmp_path, listings=[first, extra])

    payload = _json_run(capsys, *SEARCH, '--source', 'realtor', '--source', source)
    assert payload['count'] == len(site) + 1
    assert [item['url'] for item in payload['listings'][:len(site)]] == [item['url'] for item in site]
    assert payload['listings'][0]['review'] == {
        'status': 'included', 'rating': 4, 'notes': 'near the park', 'updated': '',
    }
    assert payload['listings'][-1]['title'] == 'Carriage house'

    flipped = _json_run(capsys, '--city', 'san francisco', '--source', source, '--source', 'realtor')
    assert [item['title'] for item in flipped['listings'][:2]] == [first['title'], 'Carriage house']
    assert flipped['count'] == len(site) + 1


def test_area_opens_the_map_of_a_file_with_that_area_as_its_filter(isolated_home, tmp_path, fake_geocode, capsys):
    page = tmp_path / 'map.html'
    source = _listing_file(tmp_path)
    assert fh.main(['--source', source, '--area', TRIANGLE, '--format', 'map', '--output', str(page)]) == 0
    data = _map_data(page.read_text())
    assert data['area'] == [list(point) for point in TRIANGLE_POINTS]
    assert len(data['listings']) == len(MAP_LISTINGS)  # nothing is dropped: the page hides what lies outside
    assert 'not limited by the search area' not in capsys.readouterr().err

    assert fh.main(['--source', source, '--format', 'map', '--output', str(page)]) == 0
    assert _map_data(page.read_text())['area'] is None


def test_area_drops_file_listings_placed_outside_it(isolated_home, tmp_path, capsys):
    placed = [
        {**MAP_LISTINGS[0], 'place': dict(zip(('lat', 'lon'), INSIDE_TRIANGLE))},
        {**MAP_LISTINGS[1], 'place': dict(zip(('lat', 'lon'), OUTSIDE_TRIANGLE))},
        MAP_LISTINGS[2],
    ]
    found = _json_run(capsys, '--source', _listing_file(tmp_path, listings=placed), '--area', TRIANGLE)
    assert [item['title'] for item in found['listings']] == [placed[0]['title'], placed[2]['title']]

    fh.main(['--source', _listing_file(tmp_path, listings=placed), '--area', TRIANGLE])
    assert '1 listing(s) from files have no stored position' in capsys.readouterr().err


def test_file_sources_need_no_city_but_a_given_city_is_checked(tmp_path, capsys):
    source = _listing_file(tmp_path)
    assert _json_run(capsys, '--source', source, '--city', 'boulder')['city'] == 'boulder'
    assert '--city must not be empty' in _run_malformed(capsys, '--source', source, '--city', ' ')
    assert '--city is required' in _run_malformed(capsys, '--source', source, '--source', 'realtor')


def test_map_page_is_a_source_that_keeps_positions_and_reviews(isolated_home, tmp_path, fake_geocode, capsys):
    reviewed = [dict(item) for item in MAP_LISTINGS]
    reviewed[1]['review'] = {'status': 'excluded', 'rating': None, 'notes': 'too far', 'updated': '2026-11-01T00:00:00'}
    page = tmp_path / 'first.html'
    assert fh.main(['--source', _listing_file(tmp_path, listings=reviewed), '--format', 'map', '--output', str(page)]) == 0
    first = _map_data(page.read_text())
    asked = len(fake_geocode)
    capsys.readouterr()

    again = tmp_path / 'second.html'
    assert fh.main(['--source', f'map:{page}', '--format', 'map', '--output', str(again)]) == 0
    second = _map_data(again.read_text())
    assert len(fake_geocode) == asked
    assert (second['city'], second['pins'], second['unmapped']) == (first['city'], first['pins'], first['unmapped'])
    assert [item['key'] for item in second['listings']] == [item['key'] for item in first['listings']]
    assert second['listings'][1]['review']['notes'] == 'too far'
    assert second['listings'][0]['area'] == first['listings'][0]['area']
    assert second['live'] is False

    exported = _json_run(capsys, '--source', str(page))['listings']
    placed = first['pins'][0]
    assert exported[placed['listings'][0]]['place'] == {
        'lat': placed['lat'], 'lon': placed['lon'], 'approximate': placed['approximate'], 'label': placed['place'],
    }
    assert exported[1]['review']['status'] == 'excluded'


@pytest.mark.parametrize(
    ('content', 'message'),
    [('<html></html>', 'holds no map data'), ('<script id="data" type="application/json">[1]</script>', 'holds no "listings" list')],
)
def test_unusable_map_source_is_an_error(tmp_path, capsys, content, message):
    page = tmp_path / 'page.html'
    page.write_text(content)
    assert fh.main(['--source', str(page)]) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    ('raw', 'kept'),
    [
        ({'status': 'included'}, {'status': 'included', 'rating': None, 'notes': '', 'updated': ''}),
        ({'status': 'maybe', 'rating': 5.0, 'updated': 'x'}, {'status': None, 'rating': 5, 'notes': '', 'updated': 'x'}),
        ({'rating': 6, 'notes': '  keep  '}, {'status': None, 'rating': None, 'notes': 'keep', 'updated': ''}),
        ({'rating': True, 'notes': 3, 'status': None}, None),
        ('excluded', None),
    ],
)
def test_review_keeps_only_valid_parts(raw, kept):
    assert fh._review(raw) == kept


def test_reviews_are_stored_shown_and_removed(isolated_home, tmp_path, fake_geocode, capsys):
    key = MAP_LISTINGS[0]['url']
    stored = fh.save_review(key, {'status': 'included', 'rating': 3, 'notes': 'x' * 3000})
    assert (stored['status'], stored['rating'], len(stored['notes'])) == ('included', 3, 2000)
    assert stored['updated'] and fh.load_reviews() == {key: stored}
    assert oct(fh.reviews_path().stat().st_mode & 0o777) == '0o600'

    older = [dict(item) for item in MAP_LISTINGS]
    older[0]['review'] = {'status': 'excluded', 'updated': '2000-01-01T00:00:00'}
    older[1]['review'] = {'rating': 2}
    assert fh.main(['--source', _listing_file(tmp_path, listings=older), '--format', 'map', '--output', '-']) == 0
    shown = _map_data(capsys.readouterr().out)['listings']
    assert shown[0]['review'] == stored and shown[1]['review']['rating'] == 2 and shown[2]['review'] is None

    assert fh.save_review(key, {'notes': '  '}) is None
    assert fh.load_reviews() == {}


def test_unreadable_review_store_only_warns(isolated_home, tmp_path, fake_geocode, capsys):
    fh.reviews_path().parent.mkdir(parents=True)
    fh.reviews_path().write_text('{broken')
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map', '--output', '-']) == 0
    captured = capsys.readouterr()
    assert 'stored reviews are not shown' in captured.err
    assert _map_data(captured.out)['listings'][0]['review'] is None


def _post(url: str, path: str, payload, raw: bytes | None = None):
    body = json.dumps(payload).encode() if raw is None else raw
    status, text, _ = _map_request(url, 'POST', path, body, {'Content-Type': 'application/json'})
    return status, json.loads(text)


def test_served_map_stores_reviews_and_saves_listings(isolated_home, tmp_path, fake_geocode, browser, monkeypatch, capsys):
    keys = [item['url'] for item in MAP_LISTINGS]
    seen: dict = {}

    def act(url):
        seen['live'] = _map_data(_map_request(url)[1])['live']
        seen['review'] = _post(url, 'review', {'key': keys[0], 'status': 'included', 'rating': 5, 'notes': 'yes'})
        seen['cleared'] = _post(url, 'review', {'key': keys[1], 'notes': ''})
        seen['unknown'] = _post(url, 'review', {'key': 'https://elsewhere.example/', 'status': 'included'})
        seen['save'] = _post(url, 'save', {'keys': [keys[0], keys[2], keys[0]]})
        seen['bad save'] = _post(url, 'save', {'keys': []})
        seen['not json'] = _post(url, 'save', None, raw=b'{')
        seen['large'] = _post(url, 'review', None, raw=b' ' * (fh.DRAW_MAX_BODY_BYTES + 1))
        seen['elsewhere'] = _post(url, '/review', {})
        seen['state'] = json.loads(_map_request(url, path='state')[1])

    browser(act)
    monkeypatch.setattr(fh, 'wait_for_interrupt', lambda: None)
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map']) == 0

    assert seen['live'] is True
    status, reply = seen['review']
    assert status == 200 and (reply['review']['status'], reply['review']['rating']) == ('included', 5)
    assert seen['cleared'] == (200, {'review': None})
    assert seen['unknown'] == (400, {'error': 'no such listing on this map'})
    assert seen['bad save'][0] == 400 and seen['not json'][0] == 400 and seen['large'][0] == 400
    assert seen['elsewhere'] == (404, {'error': 'not found'})
    status, reply = seen['save']
    assert status == 200 and set(reply['saved']) == {keys[0], keys[2]} and all(reply['saved'].values())
    assert set(fh.load_reviews()) == {keys[0]}
    assert seen['state']['reviews'] == {keys[0]: seen['review'][1]['review'], keys[1]: None}
    assert seen['state']['saved'] == reply['saved']
    assert [listing.url for listing in fh.load_saved()] == [keys[0], keys[2]]


def test_served_map_reports_a_store_it_cannot_write(isolated_home, tmp_path, fake_geocode, browser, monkeypatch, capsys):
    seen: dict = {}

    def act(url):
        fh.reviews_path().write_text('{broken')
        seen['review'] = _post(url, 'review', {'key': MAP_LISTINGS[0]['url'], 'status': 'excluded'})

    browser(act)
    monkeypatch.setattr(fh, 'wait_for_interrupt', lambda: None)
    fh.reviews_path().parent.mkdir(parents=True)
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map']) == 0
    status, reply = seen['review']
    assert status == 500 and 'fix or remove it' in reply['error']


def test_map_page_has_the_menu_sections_and_tools(isolated_home, tmp_path, fake_geocode, capsys):
    assert fh.main(['--source', _listing_file(tmp_path), '--format', 'map', '--output', '-']) == 0
    page = capsys.readouterr().out
    for section in ('section-summary', 'section-filters', 'section-legend', 'section-listings'):
        assert f'<section class="section" id="{section}">' in page
    for control in (
        'collapse', 'resizer', 'scroller', 'active', 'min-rent', 'max-rent', 'min-sqft', 'max-sqft', 'min-bedrooms',
        'max-bedrooms', 'min-bathrooms', 'max-bathrooms', 'search', 'keep-unknown', 'marked-included', 'marked-excluded',
        'tool-hand', 'tool-select', 'tool-draw', 'fit', 'import', 'export-json', 'export-csv', 'save', 'context', 'sort',
    ):
        assert f'id="{control}"' in page
    assert 'zoomControl: false' in page and "connect-src 'self'" in page
    assert 'stays in when that filter is set' not in page
    assert 'section-actions' not in page and 'id="hint"' not in page
    for control in ('settings', 'settings-panel', 'set-focus', 'set-popup', 'set-link', 'set-fade', 'set-snap', 'list'):
        assert f'id="{control}"' in page
    assert '<details' not in page and 'position: sticky' not in page  # cards scroll whole, in the area below the heading

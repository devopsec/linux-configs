#!/usr/bin/env -S uv run --script
#
# /// script
# # aiohttp 3.12 and pandas 2.3 (pulled in by homeharvest) ship no wheels for Python 3.14+
# requires-python = ">=3.11,<3.14"
# dependencies = [
#     "aiohttp==3.12.13",
#     "beautifulsoup4==4.13.4",
#     "homeharvest==2.1.0",
#     "playwright==1.65.1",
# ]
# ///
#

"""Search rentals on Realtor.com, Craigslist and Zillow without the LLM agent.

Every source takes the same SearchCriteria and returns the same Listing records. Realtor.com is searched through
HomeHarvest (github.com/ZacharyHampton/HomeHarvest); the Craigslist search is a standalone port of
rental_agent/tools/web_tools.py; Zillow only answers a real browser, so that source loads the search page in
Playwright's Chromium. Results are cached per source, and listings can be saved or watched for changes. The search can
be limited to a polygon, given as points or drawn on the map page draw_area.html that the script serves locally.
--source also takes files: the JSON an earlier run wrote, or a written map page. --format map geocodes the listings
at Nominatim and shows them as pins on the map page map_view.html, where they can be filtered, marked, rated and
exported; the script serves that page locally or writes it as one standalone file.
Run with: uv run ~/.junie/custom/scripts/find-housing/find_housing.py --city "san francisco"
"""

from __future__ import annotations

import argparse
import asyncio
import configparser
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult, urlencode, urljoin, urlparse


try:
    import aiohttp
    from bs4 import BeautifulSoup, NavigableString, Tag
except ImportError:  # plain python3 without the PEP 723 deps: main() re-runs the script under uv
    aiohttp = None

REQUEST_TIMEOUT_SECONDS = 30
USER_AGENT = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'
SEARCH_RESULTS_CONTAINER_SELECTOR = '.cl-static-search-results'
SEARCH_RESULT_SELECTOR = 'li.cl-static-search-result'
POSTING_BODY_SELECTOR = '#postingbody'
DETAIL_CONCURRENCY = 4
UV_REEXEC_ENV = 'FIND_HOUSING_UV_REEXEC'
CONFIG_SECTION = 'find_housing'
CONFIG_FILE_PARTS = ('.config', 'find_housing.cfg')
DEFAULT_LIMIT = 1000
DEFAULT_FORMAT = 'table'
FORMAT_CHOICES = ('table', 'json', 'map')
DEFAULT_CACHE_TTL_MINUTES = 30
CONFIG_NUMBER_TYPES = {
    'min_rent': int,
    'max_rent': int,
    'min_bedrooms': int,
    'max_bedrooms': int,
    'min_bathrooms': float,
    'max_bathrooms': float,
    'min_sqft': int,
    'max_sqft': int,
    'limit': int,
    'cache_ttl': int,
}
RANGE_KEYS = (
    ('min_rent', 'max_rent'),
    ('min_bedrooms', 'max_bedrooms'),
    ('min_bathrooms', 'max_bathrooms'),
    ('min_sqft', 'max_sqft'),
)
CONFIG_BOOLEAN_KEYS = frozenset({'details', 'headed'})
CONFIG_TEXT_KEYS = frozenset({'city', 'query', 'format', 'source', 'property_type', 'area'})
CONFIG_KEYS = frozenset({*CONFIG_NUMBER_TYPES, *CONFIG_BOOLEAN_KEYS, *CONFIG_TEXT_KEYS})
SOURCE_DESCRIPTIONS = {
    'realtor': 'Realtor.com rental search through HomeHarvest (plain HTTP)',
    'craigslist': 'Craigslist apartment search pages (plain HTTP)',
    'zillow': 'Zillow rental search page, loaded in Chromium; usually needs --headed to pass the bot check',
}
SOURCE_CHOICES = tuple(SOURCE_DESCRIPTIONS)
SOURCE_KINDS = {'s': 'site', 'svc': 'site', 'site': 'site', 'j': 'json', 'json': 'json', 'm': 'map', 'map': 'map'}
SOURCE_FILE_SUFFIXES = {'.json': 'json', '.html': 'map', '.htm': 'map'}
SOURCE_SPEC_PATTERN = re.compile(r'([A-Za-z]+):(.*)', re.DOTALL)
BROWSER_SOURCES = frozenset({'zillow'})
ALL_SOURCES = 'all'
DEFAULT_SOURCES = ('realtor',)
PROPERTY_TYPES = ('apartment', 'house', 'condo', 'townhome', 'multi_family', 'manufactured')
CRAIGSLIST_HOUSING_TYPES = {
    'apartment': 1, 'condo': 2, 'multi_family': 4, 'house': 6, 'townhome': 9, 'manufactured': 10,
}
REALTOR_BASE_URL = 'https://www.realtor.com'
REALTOR_PAGE_LIMIT = 200
REALTOR_MAX_RESULTS = 10000
REALTOR_OVERFETCH = 3
REALTOR_SEARCH_TYPES = {
    'apartment': ('apartment',),
    'house': ('single_family',),
    'condo': ('condos', 'condo_townhome_rowhome_coop', 'condo_townhome'),
    'townhome': ('townhomes',),
    'multi_family': ('multi_family', 'duplex_triplex'),
    'manufactured': ('mobile',),
}
REALTOR_SEARCH_OPERATION = 'GetHomeSearch'
REALTOR_BOUNDARY_REWRITES = (
    ('$search_location: SearchLocation', '$boundary: GeoJSON'),
    ('search_location: $search_location', 'boundary: $boundary'),
)
REALTOR_PROPERTY_TYPES = {
    'apartment': 'apartment',
    'single_family': 'house',
    'condos': 'condo',
    'condo': 'condo',
    'condop': 'condo',
    'coop': 'condo',
    'condo_townhome_rowhome_coop': 'condo',
    'condo_townhome': 'condo',
    'townhomes': 'townhome',
    'multi_family': 'multi_family',
    'duplex_triplex': 'multi_family',
    'mobile': 'manufactured',
}
ZILLOW_BASE_URL = 'https://www.zillow.com'
ZILLOW_DATA_SELECTOR = 'script#__NEXT_DATA__'
ZILLOW_RESULTS_PATH = ('props', 'pageProps', 'searchPageState', 'cat1', 'searchResults', 'listResults')
ZILLOW_RENTALS_ONLY = {
    'fr': {'value': True},
    **{name: {'value': False} for name in ('fsba', 'fsbo', 'nc', 'cmsn', 'auc', 'fore')},
}
ZILLOW_HOME_TYPE_KEYS = ('sf', 'tow', 'mf', 'con', 'land', 'apa', 'manu', 'apco')
ZILLOW_HOME_TYPE_FILTERS = {
    'apartment': ('apa', 'apco'),
    'house': ('sf',),
    'condo': ('con', 'apco'),
    'townhome': ('tow',),
    'multi_family': ('mf',),
    'manufactured': ('manu',),
}
ZILLOW_PROPERTY_TYPES = {
    'APARTMENT': 'apartment',
    'SINGLE_FAMILY': 'house',
    'CONDO': 'condo',
    'TOWNHOUSE': 'townhome',
    'MULTI_FAMILY': 'multi_family',
    'MANUFACTURED': 'manufactured',
}
BROWSER_TIMEOUT_SECONDS = 45
BROWSER_HEADED_TIMEOUT_SECONDS = 180
BROWSER_BLOCKED_STATUSES = frozenset({403, 429})
BROWSER_INSTALL_COMMAND = 'uv run --with playwright==1.65.1 playwright install chromium'
APP_DIR_NAME = 'find_housing'
STORE_VERSION = 1
CACHE_MAX_AGE_SECONDS = 7 * 24 * 3600
WATCH_MAX_AGE_DAYS = 90
AREA_MIN_POINTS = 3
AREA_MAX_POINTS = 200
AREA_DECIMALS = 5
AREA_NAME_PATTERN = r'[a-z0-9][a-z0-9_-]{0,39}'
DEFAULT_AREA_NAME = 'last'
EARTH_RADIUS_MILES = 3958.8
DRAW_PAGE = Path(__file__).with_name('draw_area.html')
DRAW_TIMEOUT_SECONDS = 300
DRAW_MAX_BODY_BYTES = 64 * 1024
DRAW_CONTENT_POLICY = (
    "default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
    "img-src https://tile.openstreetmap.org data:; "
    "connect-src 'self' https://nominatim.openstreetmap.org; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
MAP_PAGE = Path(__file__).with_name('map_view.html')
MAP_CONTENT_POLICY = (
    "default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
    "img-src https://tile.openstreetmap.org data:; connect-src 'self'; base-uri 'none'; form-action 'none'"
)
MAP_BODY_CHARACTERS = 2000
MAP_DATA_PATTERN = re.compile(r'<script id="data" type="application/json">(.*?)</script>', re.DOTALL)
REVIEW_STATUSES = ('included', 'excluded')
REVIEW_NOTE_CHARACTERS = 2000
GEOCODE_URL = 'https://nominatim.openstreetmap.org/search'
GEOCODE_USER_AGENT = 'find-housing/1.0'
GEOCODE_INTERVAL_SECONDS = 1.1
GEOCODE_MAX_FAILURES = 3
GEOCODE_SAVE_EVERY = 20
GEOCODE_COARSE_CLASSES = frozenset({'highway', 'boundary'})
RENT_BAND_COLORS = ('#0072b2', '#009e73', '#e69f00', '#d55e00', '#882255', '#332288')
RENT_BAND_STEP = 50
STREET_SUFFIXES = frozenset({
    'aly', 'alley', 'ave', 'avenue', 'blvd', 'boulevard', 'cir', 'circle', 'ct', 'court', 'dr', 'drive', 'hwy',
    'highway', 'ln', 'lane', 'loop', 'pkwy', 'parkway', 'pl', 'place', 'rd', 'road', 'sq', 'square', 'st', 'street',
    'ter', 'terrace', 'trl', 'trail', 'way',
})
STREET_DIRECTIONS = frozenset({'n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw'})
STREET_NUMBER_PATTERN = re.compile(
    r'(\d{1,6})[A-Za-z]?(?:\s*-\s*\d{1,6}\b|\s+\d{1,6}(?=\s))*\s+'
    r'(?!(?:beds?|bedrooms?|bd|br|baths?|ba|sq\w*|sf|units?|months?|weeks?|hours?|min|minutes?|miles?|story|car)\b)'
    r'(?=\S)',
    re.IGNORECASE,
)
UNIT_SUFFIX_PATTERN = re.compile(
    r'[\s,]+(?:(?:apt|apartment|unit|ste|suite|bldg|building|lot|trlr|spc|fl|floor|rm)\b|#).*$', re.IGNORECASE,
)
BODY_ADDRESS_PATTERN = re.compile(
    r'(?<![\w-])\d{2,5}\s+(?:[NSEW]\.?\s+)?(?:[A-Z0-9][\w\'.]*\s+){1,3}?(?:'
    + '|'.join(sorted(name.capitalize() for name in STREET_SUFFIXES))
    + r')\b',
)
URL_ADDRESS_PATTERN = re.compile(r'/([^/_]+)_([^/_]+)_([A-Z]{2})_(\d{5})(?:_|$)')
ZIP_PATTERN = re.compile(r'\d{5}')
DIRECTED_STREET_PATTERN = re.compile(r'^(\d+\w?) [NSEW] (?=\S)', re.IGNORECASE)
DEFAULT_PORTS = {'http': 80, 'https': 443}
SKIPPED_TAGS = frozenset({'script', 'style'})
BLOCK_TAGS = frozenset({
    'address', 'article', 'aside', 'blockquote', 'dd', 'div', 'dl', 'dt', 'fieldset', 'figcaption', 'figure',
    'footer', 'form', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'header', 'hr', 'li', 'main', 'nav', 'ol', 'p', 'pre',
    'section', 'table', 'tr', 'ul',
})

CRAIGSLIST_CITY_MAPPINGS = {
    'new york': 'newyork',
    'los angeles': 'losangeles',
    'chicago': 'chicago',
    'houston': 'houston',
    'phoenix': 'phoenix',
    'philadelphia': 'philadelphia',
    'san antonio': 'sanantonio',
    'san diego': 'sandiego',
    'dallas': 'dallas',
    'san jose': 'sanjose',
    'austin': 'austin',
    'jacksonville': 'jacksonville',
    'fort worth': 'fortworth',
    'columbus': 'columbus',
    'charlotte': 'charlotte',
    'san francisco': 'sfbay',
    'indianapolis': 'indianapolis',
    'seattle': 'seattle',
    'denver': 'denver',
    'washington': 'washingtondc',
    'boston': 'boston',
    'el paso': 'elpaso',
    'nashville': 'nashville',
    'detroit': 'detroit',
    'oklahoma city': 'oklahomacity',
    'portland': 'portland',
    'las vegas': 'lasvegas',
    'memphis': 'memphis',
    'louisville': 'louisville',
    'baltimore': 'baltimore',
    'milwaukee': 'milwaukee',
    'albuquerque': 'albuquerque',
    'tucson': 'tucson',
    'fresno': 'fresno',
    'sacramento': 'sacramento',
    'atlanta': 'atlanta',
    'kansas city': 'kansascity',
    'long beach': 'longbeach',
    'colorado springs': 'cosprings',
    'raleigh': 'raleigh',
    'miami': 'miami',
    'virginia beach': 'norfolk',
    'omaha': 'omaha',
    'oakland': 'sfbay',
    'minneapolis': 'minneapolis',
    'tulsa': 'tulsa',
    'arlington': 'dallas',
    'tampa': 'tampa',
    'new orleans': 'neworleans',
    'wichita': 'wichita',
    'cleveland': 'cleveland',
    'bakersfield': 'bakersfield',
    'aurora': 'denver',
    'anaheim': 'orangecounty',
    'honolulu': 'honolulu',
    'santa ana': 'orangecounty',
    'corpus christi': 'corpuschristi',
    'riverside': 'inlandempire',
    'lexington': 'lexington',
    'stockton': 'stockton',
    'henderson': 'lasvegas',
    'saint paul': 'twincities',
    'st. louis': 'stlouis',
    'st louis': 'stlouis',
    'cincinnati': 'cincinnati',
    'pittsburgh': 'pittsburgh',
    'anchorage': 'anchorage',
    'greensboro': 'greensboro',
    'plano': 'dallas',
    'newark': 'newjersey',
    'lincoln': 'lincoln',
    'orlando': 'orlando',
    'durham': 'raleigh',
    'chula vista': 'sandiego',
    'jersey city': 'newjersey',
    'chandler': 'phoenix',
    'madison': 'madison',
    'laredo': 'laredo',
    'lubbock': 'lubbock',
    'scottsdale': 'phoenix',
    'reno': 'reno',
    'buffalo': 'buffalo',
    'gilbert': 'phoenix',
    'glendale': 'phoenix',
    'north las vegas': 'lasvegas',
    'winston-salem': 'winstonsalem',
    'chesapeake': 'norfolk',
    'norfolk': 'norfolk',
    'fremont': 'sfbay',
    'garland': 'dallas',
    'irvine': 'orangecounty',
    'hialeah': 'miami',
    'richmond': 'richmond',
    'boise': 'boise',
    'spokane': 'spokane',
    'baton rouge': 'batonrouge',
    'tacoma': 'seattle',
    'san bernardino': 'inlandempire',
    'grand rapids': 'grandrapids',
    'huntsville': 'huntsville',
    'salt lake city': 'saltlakecity',
    'modesto': 'modesto',
    'fontana': 'inlandempire',
    'worcester': 'boston',
    'des moines': 'desmoines',
    'oxnard': 'ventura',
    'fayetteville': 'fayetteville',
    'moreno valley': 'inlandempire',
    'rochester': 'rochester',
    'huntington beach': 'orangecounty',
    'knoxville': 'knoxville',
    'akron': 'akron',
    'little rock': 'littlerock',
    'augusta': 'augusta',
    'port st. lucie': 'treasurecoast',
    'grand prairie': 'dallas',
    'overland park': 'kansascity',
    'tallahassee': 'tallahassee',
    'tempe': 'phoenix',
    'dayton': 'dayton',
    'sioux falls': 'siouxfalls',
    'springfield': 'springfield',
    'peoria': 'peoria',
    'provo': 'saltlakecity',
    'elgin': 'chicago',
    'west valley city': 'saltlakecity',
    'waco': 'waco',
    'north charleston': 'charleston',
    'santa clarita': 'losangeles',
    'ann arbor': 'annarbor',
    'beaumont': 'beaumont',
    'fort lauderdale': 'miami',
    'mcallen': 'mcallen',
    'cedar rapids': 'cedarrapids',
    'charleston': 'charleston',
    'vallejo': 'sfbay',
    'palm bay': 'spacecoast',
    'columbia': 'columbia',
    'el monte': 'losangeles',
    'aberdeen': 'aberdeen',
    'annapolis': 'annapolis',
    'bend': 'bend',
    'boulder': 'boulder',
    'burlington': 'burlington',
    'champaign': 'champaign',
    'corvallis': 'corvallis',
    'davis': 'sacramento',
    'eugene': 'eugene',
    'flagstaff': 'flagstaff',
    'fort collins': 'fortcollins',
    'gainesville': 'gainesville',
    'ithaca': 'ithaca',
    'lafayette': 'lafayette',
    'lawrence': 'lawrence',
    'manhattan': 'manhattan',
    'missoula': 'missoula',
    'morgantown': 'morgantown',
    'mount pleasant': 'charleston',
    'northampton': 'westernmass',
    'pensacola': 'pensacola',
    'pocatello': 'pocatello',
    'pullman': 'pullman',
    'roanoke': 'roanoke',
    'san luis obispo': 'slo',
    'santa barbara': 'santabarbara',
    'santa cruz': 'santacruz',
    'savannah': 'savannah',
    'state college': 'pennstate',
    'tuscaloosa': 'tuscaloosa',
    'tyler': 'tyler',
    'valdosta': 'valdosta',
    'wichita falls': 'wichitafalls',
    'wilmington': 'wilmington',
    'winchester': 'winchester',
    'york': 'york',
    'youngstown': 'youngstown',
    'yuma': 'yuma',
}

@dataclass
class Listing:
    """One rental listing; every source fills the same fields, leaving unknown values as None."""

    source: str
    title: str | None = None
    url: str | None = None
    rent: int | None = None
    bedrooms: int | None = None
    bathrooms: float | None = None
    sqft: int | None = None
    property_type: str | None = None
    location: str | None = None
    body: str | None = None
    saved_at: str | None = None
    watch: str | None = None

    @property
    def key(self) -> str:
        """Identity used by the saved and watch stores."""
        return self.url or '|'.join(str(part) for part in (self.source, self.title, self.rent))

LISTING_FIELD_TYPES: dict[str, type | tuple[type, ...]] = {
    'source': str,
    'title': str,
    'url': str,
    'rent': int,
    'bedrooms': int,
    'bathrooms': (int, float),
    'sqft': int,
    'property_type': str,
    'location': str,
    'body': str,
    'saved_at': str,
    'watch': str,
}

def listing_from_dict(data: Any) -> Listing:
    """Rebuild a Listing from its JSON form, raising ValueError on anything that is not one."""
    if not isinstance(data, dict):
        raise ValueError('listing is not an object')
    values: dict[str, Any] = {}
    for name, kind in LISTING_FIELD_TYPES.items():
        value = data.get(name)
        if kind is int and isinstance(value, float) and value.is_integer():
            value = int(value)
        if value is not None and (isinstance(value, bool) or not isinstance(value, kind)):
            raise ValueError(f'listing field {name!r} has an unexpected type')
        values[name] = value
    if not values['source']:
        raise ValueError('listing has no source')
    if values['bathrooms'] is not None:
        values['bathrooms'] = float(values['bathrooms'])
    return Listing(**values)

Point = tuple[float, float]
Place = tuple[float, float, bool, str | None]

@dataclass(frozen=True)
class SearchCriteria:
    """What to search for; every source receives the same criteria. Unset filters are None.

    `area` holds the (latitude, longitude) corners of a polygon to search in; empty means the whole city.
    `limit` is the most listings a source should return; None means all it has.
    """

    city: str
    min_rent: int | None = None
    max_rent: int | None = None
    min_bedrooms: int | None = None
    max_bedrooms: int | None = None
    min_bathrooms: float | None = None
    max_bathrooms: float | None = None
    min_sqft: int | None = None
    max_sqft: int | None = None
    property_types: tuple[str, ...] = ()
    query: str | None = None
    limit: int | None = DEFAULT_LIMIT
    details: bool = False
    headed: bool = False
    area: tuple[Point, ...] = ()

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> SearchCriteria:
        """Build criteria from parsed arguments; 0 means 'no filter', except max_bedrooms 0 (studios only)."""
        numbers = {key: getattr(args, key) for pair in RANGE_KEYS for key in pair}
        filters = {key: value if value and value > 0 else None for key, value in numbers.items()}
        if args.max_bedrooms == 0:
            filters['max_bedrooms'] = 0
        return cls(
            city=args.city,
            **filters,
            property_types=tuple(args.property_type or ()),
            query=(args.query or '').strip() or None,
            limit=args.limit or None,
            details=bool(args.details),
            headed=bool(args.headed),
            area=args.area if isinstance(args.area, tuple) else (),
        )

class FetchError(Exception):
    """Raised when a source request fails, returns an empty page, or returns an unexpected response."""

class StoreError(Exception):
    """Raised when a saved, watch or area store cannot be read, written, or does not contain a referenced entry."""

class MapError(Exception):
    """Raised when a listing file or the map page cannot be read, or the output file cannot be written."""

class DrawError(Exception):
    """Raised when no search area was drawn: the map page could not be served, or drawing was cancelled or timed out."""

def _turn(origin: tuple[int, int], first: tuple[int, int], second: tuple[int, int]) -> int:
    return (first[0] - origin[0]) * (second[1] - origin[1]) - (first[1] - origin[1]) * (second[0] - origin[0])

def _between(start: tuple[int, int], end: tuple[int, int], point: tuple[int, int]) -> bool:
    return all(min(low, high) <= value <= max(low, high) for low, high, value in zip(start, end, point, strict=True))

def _segments_meet(a: tuple[int, int], b: tuple[int, int], c: tuple[int, int], d: tuple[int, int]) -> bool:
    """True when segment a-b shares at least one point with segment c-d."""
    turns = (_turn(c, d, a), _turn(c, d, b), _turn(a, b, c), _turn(a, b, d))
    if turns[0] * turns[1] < 0 and turns[2] * turns[3] < 0:
        return True
    ends = ((c, d, a), (c, d, b), (a, b, c), (a, b, d))
    return any(turn == 0 and _between(*end) for turn, end in zip(turns, ends, strict=True))

def _is_simple(points: list[Point]) -> bool:
    """True when the closed outline through `points` encloses an area and no edges cross, touch or fold back."""
    scale = 10 ** AREA_DECIMALS
    corners = [(round(latitude * scale), round(longitude * scale)) for latitude, longitude in points]
    edges = list(zip(corners, (*corners[1:], corners[0]), strict=True))
    if sum(start[0] * end[1] - end[0] * start[1] for start, end in edges) == 0:
        return False
    for index, (start, end) in enumerate(edges):
        following = edges[(index + 1) % len(edges)][1]
        back, onward = (start[0] - end[0], start[1] - end[1]), (following[0] - end[0], following[1] - end[1])
        if _turn(start, end, following) == 0 and back[0] * onward[0] + back[1] * onward[1] > 0:
            return False
        last = len(edges) - 1 if index else len(edges) - 2
        if any(_segments_meet(start, end, *edges[other]) for other in range(index + 2, last + 1)):
            return False
    return True

def validate_area(raw: Any) -> tuple[Point, ...]:
    """Turn [latitude, longitude] pairs into the corners of a search polygon, raising ValueError when unusable."""
    if not isinstance(raw, (list, tuple)):
        raise ValueError('area must be a list of latitude,longitude points')
    points: list[Point] = []
    for pair in raw:
        numbers = [_number(value) for value in pair] if isinstance(pair, (list, tuple)) else []
        if len(numbers) != 2 or None in numbers:
            raise ValueError(f'area point {pair!r} must be a latitude,longitude pair')
        point = (round(numbers[0], AREA_DECIMALS) + 0.0, round(numbers[1], AREA_DECIMALS) + 0.0)
        if not (-90 <= point[0] <= 90 and -180 <= point[1] <= 180):
            raise ValueError(f'area point {point[0]:g},{point[1]:g} is not a latitude,longitude on Earth')
        if not points or points[-1] != point:
            points.append(point)
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    if not AREA_MIN_POINTS <= len(points) <= AREA_MAX_POINTS:
        raise ValueError(f'area needs {AREA_MIN_POINTS} to {AREA_MAX_POINTS} different points, got {len(points)}')
    if not _is_simple(points):
        raise ValueError('area outline must enclose an area without crossing or touching itself')
    return tuple(points)

def parse_area_name(raw: str) -> str:
    """Normalise the name of a saved search area, raising ValueError when it is not a valid name."""
    name = raw.strip().lower()
    if not re.fullmatch(AREA_NAME_PATTERN, name):
        raise ValueError(
            f'area name {raw!r} must be 1 to 40 letters, digits, "-" or "_", starting with a letter or digit'
        )
    return name

def parse_area(raw: str) -> str | tuple[Point, ...]:
    """Parse --area: 'lat,lon;lat,lon;...' gives the polygon itself, anything else names a saved area."""
    if ',' not in raw and ';' not in raw:
        return parse_area_name(raw)
    try:
        pairs = [tuple(float(value) for value in part.split(',')) for part in raw.split(';') if part.strip()]
    except ValueError:
        raise ValueError(f'area points must look like lat,lon;lat,lon;lat,lon, got {raw!r}') from None
    return validate_area(pairs)

def area_contains(area: tuple[Point, ...], latitude: float, longitude: float) -> bool:
    """True when the point lies inside the polygon (even-odd rule)."""
    inside = False
    for (lat1, lon1), (lat2, lon2) in zip(area, (*area[1:], area[0]), strict=True):
        if (lat1 > latitude) != (lat2 > latitude):
            if longitude < lon1 + (latitude - lat1) * (lon2 - lon1) / (lat2 - lat1):
                inside = not inside
    return inside

def _in_area(area: tuple[Point, ...], latitude: float | None, longitude: float | None) -> bool:
    """False only when an area is set and a known position lies outside it."""
    return not area or latitude is None or longitude is None or area_contains(area, latitude, longitude)

def area_bounds(area: tuple[Point, ...]) -> dict[str, float]:
    latitudes, longitudes = zip(*area, strict=True)
    return {'west': min(longitudes), 'east': max(longitudes), 'south': min(latitudes), 'north': max(latitudes)}

def _miles_between(first: Point, second: Point) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*first, *second))
    chord = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(chord))

def area_circle(area: tuple[Point, ...]) -> tuple[float, float, int]:
    """Return the centre (latitude, longitude) and the radius in whole miles of a circle covering the polygon."""
    bounds = area_bounds(area)
    centre = ((bounds['south'] + bounds['north']) / 2, (bounds['west'] + bounds['east']) / 2)
    radius = max(_miles_between(centre, point) for point in area)
    return round(centre[0], AREA_DECIMALS), round(centre[1], AREA_DECIMALS), max(1, math.ceil(radius))

def area_geojson(area: tuple[Point, ...]) -> dict[str, Any]:
    """Return the polygon as GeoJSON, which orders positions as longitude, latitude and closes the ring."""
    ring = [[longitude, latitude] for latitude, longitude in (*area, area[0])]
    return {'type': 'Polygon', 'coordinates': [ring]}

def _parse_names(raw: str, label: str, choices: tuple[str, ...], *, allow_all: bool = False) -> list[str]:
    names = [name.strip().lower().replace('-', '_') for name in raw.split(',')]
    if not all(names):
        raise ValueError(f'{label} must be a comma-separated list without empty entries')
    expected = (*choices, ALL_SOURCES) if allow_all else choices
    selected: list[str] = []
    for name in names:
        if name not in expected:
            raise ValueError(f'unknown {label} {name!r}, expected one of {", ".join(expected)}')
        selected.extend(choices if name == ALL_SOURCES else (name,))
    return list(dict.fromkeys(selected))

def parse_source(raw: str) -> list[str]:
    """Parse one --source value into source names: a site name, or "json:PATH" / "map:PATH" for a listing file.

    The kind may be given as a prefix (s:, svc:, site:, j:, json:, m:, map:); without one, a site name is a site
    and a path is told apart by its suffix (.json, .html, .htm). "all" selects every site.
    """
    value = raw.strip()
    matched = SOURCE_SPEC_PATTERN.fullmatch(value)
    kind = SOURCE_KINDS.get(matched.group(1).lower()) if matched else None
    if kind:
        value = matched.group(2).strip()
    elif value.lower() in (*SOURCE_CHOICES, ALL_SOURCES):
        kind = 'site'
    else:
        kind = SOURCE_FILE_SUFFIXES.get(Path(value).suffix.lower())
    expected = f'{", ".join((*SOURCE_CHOICES, ALL_SOURCES))}, json:FILE or map:FILE'
    if kind is None or not value:
        raise ValueError(f'unknown source {raw.strip()!r}, expected one of {expected}')
    if kind != 'site':
        return [f'{kind}:{value}']
    if value.lower() not in (*SOURCE_CHOICES, ALL_SOURCES):
        raise ValueError(f'unknown source {value.lower()!r}, expected one of {expected}')
    return list(SOURCE_CHOICES) if value.lower() == ALL_SOURCES else [value.lower()]

def parse_sources(raw: str) -> list[str]:
    """Parse the comma-separated source list of the config file, dropping duplicates and keeping order."""
    parts = [part.strip() for part in raw.split(',')]
    if not all(parts):
        raise ValueError('source must be a comma-separated list without empty entries')
    return list(dict.fromkeys(name for part in parts for name in parse_source(part)))

def site_sources(sources: list[str]) -> list[str]:
    """The sites among the parsed sources; a file source is written "kind:path", a site never holds a colon."""
    return [source for source in sources if ':' not in source]

def parse_property_types(raw: str) -> list[str]:
    """Parse a comma-separated property type list, dropping duplicates and keeping order."""
    return _parse_names(raw, 'property type', PROPERTY_TYPES)

def _within(value: float | None, low: float | None, high: float | None) -> bool:
    return value is None or ((low is None or value >= low) and (high is None or value <= high))

def matches_criteria(listing: Listing, criteria: SearchCriteria) -> bool:
    """Check the numeric and property type filters; a listing is rejected only by a known value that violates one."""
    return (
            _within(listing.rent, criteria.min_rent, criteria.max_rent)
            and _within(listing.bedrooms, criteria.min_bedrooms, criteria.max_bedrooms)
            and _within(listing.bathrooms, criteria.min_bathrooms, criteria.max_bathrooms)
            and _within(listing.sqft, criteria.min_sqft, criteria.max_sqft)
            and (not criteria.property_types or listing.property_type in (None, *criteria.property_types))
    )

def cheapest_match(units: list[Listing], criteria: SearchCriteria | None) -> Listing | None:
    """Pick the cheapest unit of one property that matches the criteria (None when no unit does)."""
    kept = [unit for unit in units if criteria is None or matches_criteria(unit, criteria)]
    return min(kept, key=lambda unit: math.inf if unit.rent is None else unit.rent, default=None)

def craigslist_subdomain(city: str) -> str:
    """Map a city name to its Craigslist subdomain, falling back to the name without spaces."""
    name = ' '.join(city.lower().split())
    return CRAIGSLIST_CITY_MAPPINGS.get(name, re.sub(r'[^a-z0-9]', '', name))

def build_search_url(
        city: str,
        *,
        min_rent: int | None = None,
        max_rent: int | None = None,
        min_bedrooms: int | None = None,
        max_bedrooms: int | None = None,
        min_bathrooms: float | None = None,
        max_bathrooms: float | None = None,
        min_sqft: int | None = None,
        max_sqft: int | None = None,
        property_types: tuple[str, ...] = (),
        query: str | None = None,
        area: tuple[Point, ...] = (),
) -> str:
    """Build a Craigslist apartment search URL with URL-encoded parameters.

    Craigslist searches around a point, so an area is sent as the circle that covers it.
    """
    base_url = f'https://{craigslist_subdomain(city)}.craigslist.org/search/apa'
    params: list[tuple[str, str]] = []

    if min_rent and min_rent > 0:
        params.append(('min_price', str(int(min_rent))))
    if max_rent and max_rent > 0:
        params.append(('max_price', str(int(max_rent))))
    if min_bedrooms and min_bedrooms > 0:
        params.append(('min_bedrooms', str(min_bedrooms)))
    if max_bedrooms is not None and max_bedrooms >= 0:
        params.append(('max_bedrooms', str(max_bedrooms)))
    if min_bathrooms and min_bathrooms > 0:
        params.append(('min_bathrooms', f'{min_bathrooms:g}'))
    if max_bathrooms and max_bathrooms > 0:
        params.append(('max_bathrooms', f'{max_bathrooms:g}'))
    if min_sqft and min_sqft > 0:
        params.append(('minSqft', str(int(min_sqft))))
    if max_sqft and max_sqft > 0:
        params.append(('maxSqft', str(int(max_sqft))))
    params.extend(('housing_type', str(CRAIGSLIST_HOUSING_TYPES[kind])) for kind in property_types)
    if query and query.strip():
        params.append(('query', query.strip()))
    if area:
        latitude, longitude, miles = area_circle(area)
        params.extend([('lat', f'{latitude:.5f}'), ('lon', f'{longitude:.5f}'), ('search_distance', str(miles))])

    params.extend([('availabilityMode', '0'), ('sale_date', 'all dates'), ('sort', 'date')])
    return f'{base_url}?{urlencode(params)}'

def _text(tag: Tag | None) -> str | None:
    if tag is None:
        return None
    text = ' '.join(tag.get_text(' ').split())
    return text or None

def _parse_rent(text: str | None) -> int | None:
    if not text:
        return None
    match = re.search(r'\$\s*([\d,]+)', text)
    return int(match.group(1).replace(',', '')) if match else None

def _parse_housing(text: str | None) -> tuple[int | None, float | None]:
    """Parse bedrooms and bathrooms from text like '2br / 1ba' or '2 bed/1 bath'. Studio counts as 0 bedrooms."""
    if not text:
        return None, None
    bedrooms: int | None = None
    if re.search(r'\bstudio\b', text, re.IGNORECASE):
        bedrooms = 0
    br_match = re.search(r'(\d+)[\s-]*(?:bedrooms?|bdrms?|beds?|br|bd)(?![a-z])', text, re.IGNORECASE)
    if br_match:
        bedrooms = int(br_match.group(1))
    ba_match = re.search(r'(\d+(?:\.\d+)?)[\s-]*(?:bathrooms?|baths?|bth|ba)(?![a-z])', text, re.IGNORECASE)
    bathrooms = float(ba_match.group(1)) if ba_match else None
    return bedrooms, bathrooms

def _parse_sqft(text: str | None) -> int | None:
    match = re.search(r'(\d[\d,]*)\s*(?:ft2|ft²|sq\.?\s?ft|sqft)(?![a-z])', text or '', re.IGNORECASE)
    return int(match.group(1).replace(',', '')) if match else None

def _parse_card(card: Tag) -> Listing:
    link = card.find('a', href=True)
    url = str(link['href']) if link else None
    title = _text(card.select_one('.title')) or (str(card.get('title')) if card.get('title') else None)
    housing = _text(card.select_one('.housing')) or _text(card.select_one('.meta'))
    bedrooms, bathrooms = _parse_housing(housing or title)
    location = (_text(card.select_one('.location')) or '').strip('() ') or None
    return Listing(
        source='craigslist',
        title=title,
        url=url,
        rent=_parse_rent(_text(card.select_one('.price'))),
        bedrooms=bedrooms,
        bathrooms=bathrooms,
        sqft=_parse_sqft(housing or title),
        location=location,
    )

def parse_search_results(html: str, limit: int | None) -> list[Listing]:
    """Parse Craigslist search result cards into structured listings, keeping at most `limit` (None keeps all)."""
    soup = BeautifulSoup(html, 'html.parser')
    return [_parse_card(card) for card in soup.select(SEARCH_RESULT_SELECTOR)[:limit]]

def _request_error(url: str, err: Exception) -> FetchError:
    reason = type(err).__name__ + (f': {err}' if str(err) else '')
    return FetchError(f'request to {url} failed ({reason})')

async def _get_text(session: aiohttp.ClientSession, url: str) -> str:
    """GET a page and return its text, raising FetchError on network, HTTP, timeout, or decode failures."""
    try:
        async with session.get(url) as response:
            response.raise_for_status()
            return await response.text()
    except UnicodeDecodeError as err:
        raise FetchError(f'response from {url} could not be decoded: {err}') from err
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise _request_error(url, err) from err

async def fetch_search_page(session: aiohttp.ClientSession, url: str) -> str:
    """Fetch a search results page, raising FetchError on network, HTTP, or empty-response failures."""
    html = await _get_text(session, url)
    if not html.strip():
        raise FetchError(f'empty response from {url}')
    markers = f'{SEARCH_RESULTS_CONTAINER_SELECTOR}, {SEARCH_RESULT_SELECTOR}'
    if BeautifulSoup(html, 'html.parser').select_one(markers) is None:
        raise FetchError(f'unexpected page markup from {url} (blocked, JS-only, or changed layout)')
    return html

def _collect_posting_text(node: Tag, parts: list[str]) -> None:
    for child in node.children:
        if isinstance(child, NavigableString):
            if type(child) is NavigableString:
                parts.append(re.sub(r'\s+', ' ', str(child)))
        elif child.name == 'br':
            parts.append('\n')
        elif child.name in BLOCK_TAGS:
            parts.append('\n')
            _collect_posting_text(child, parts)
            parts.append('\n')
        elif child.name not in SKIPPED_TAGS:
            _collect_posting_text(child, parts)

async def fetch_posting_body(session: aiohttp.ClientSession, url: str) -> str | None:
    """Return the #postingbody text of a posting page, or None when the element is missing or empty."""
    soup = BeautifulSoup(await _get_text(session, url), 'html.parser')
    posting = soup.select_one(POSTING_BODY_SELECTOR)
    if posting is None:
        return None

    for label in posting.select('.print-information'):
        label.decompose()

    parts: list[str] = []
    _collect_posting_text(posting, parts)
    lines = (' '.join(line.split()) for line in ''.join(parts).split('\n'))
    return '\n'.join(line for line in lines if line) or None

def _origin(parsed: ParseResult) -> tuple[str, str, int] | None:
    if parsed.scheme not in DEFAULT_PORTS or not parsed.hostname:
        return None
    port = parsed.port if parsed.port is not None else DEFAULT_PORTS[parsed.scheme]
    return parsed.scheme, parsed.hostname, port

def is_valid_detail_url(url: str, search_url: str) -> bool:
    """Allow the search page's own origin, or Craigslist hosts on default ports; reject credentials and backslashes."""
    try:
        target = urlparse(url)
        origin = _origin(target)
        search_origin = _origin(urlparse(search_url))
    except ValueError:
        return False
    if origin is None or target.username is not None or target.password is not None or re.search(r'[\\\s]', url):
        return False
    if origin == search_origin:
        return True
    host = origin[1]
    on_default_port = origin[2] == DEFAULT_PORTS[origin[0]]
    return on_default_port and (host == 'craigslist.org' or host.endswith('.craigslist.org'))

async def fetch_posting_bodies(session: aiohttp.ClientSession, listings: list[Listing], search_url: str) -> None:
    """Fill Listing.body for each listing with a URL, with at most DETAIL_CONCURRENCY requests in flight, failing fast."""
    semaphore = asyncio.Semaphore(DETAIL_CONCURRENCY)
    failed = False

    async def fill(listing: Listing) -> None:
        nonlocal failed
        if not listing.url:
            return
        try:
            full_url = urljoin(search_url, listing.url)
        except ValueError:
            full_url = ''
        if not is_valid_detail_url(full_url, search_url):
            print(f'skipping invalid detail URL: {listing.url}', file=sys.stderr)
            return
        async with semaphore:
            if failed:
                return
            try:
                listing.body = await fetch_posting_body(session, full_url)
            except Exception:
                failed = True
                raise

    try:
        async with asyncio.TaskGroup() as tg:
            for listing in listings:
                tg.create_task(fill(listing))
    except* Exception as group:
        error = group.exceptions[0]
        if isinstance(error, FetchError):
            raise error
        raise FetchError(f'unexpected error while fetching postings: {error!r}') from error

def _positive_range(low: float | None, high: float | None) -> dict[str, float]:
    bounds = {'min': low, 'max': high}
    return {name: value for name, value in bounds.items() if value and value > 0}

def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)

def _numeric(value: Any) -> float | None:
    if isinstance(value, str):
        match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*', value)
        return float(match.group(1)) if match else None
    return _number(value)

def _string(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return ' '.join(value.split()) or None

def _first_number(*values: Any) -> float | None:
    return next((number for number in map(_number, values) if number is not None), None)

def _whole(value: float | None) -> int | None:
    return int(value) if value is not None else None

def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}

def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

def _site_url(base_url: str, target: str | None) -> str | None:
    """Resolve a listing link against its source's site, rejecting links that leave that site."""
    if not target or re.search(r'[\\\s]', target):
        return None
    try:
        url = urljoin(f'{base_url}/', target)
        host = urlparse(url).hostname or ''
    except ValueError:
        return None
    site = urlparse(base_url).hostname.removeprefix('www.')
    return url if url.startswith('https://') and (host == site or host.endswith(f'.{site}')) else None

def _matches_query(listing: Listing, query: str | None) -> bool:
    haystack = ' '.join(filter(None, (listing.title, listing.location, listing.body))).lower()
    return all(word in haystack for word in (query or '').lower().split())

def build_realtor_query(criteria: SearchCriteria) -> dict[str, Any]:
    """Build the HomeHarvest scrape_property arguments for a rental search, newest listings first.

    `boundary` is no scrape_property argument: fetch_realtor_results searches that polygon instead of the location.
    """
    if criteria.limit is None:
        wanted = REALTOR_MAX_RESULTS
    else:
        wanted = max(criteria.limit * REALTOR_OVERFETCH, REALTOR_PAGE_LIMIT if criteria.query else 1)
    query = {
        'location': criteria.city,
        'listing_type': 'for_rent',
        'return_type': 'raw',
        'limit': min(wanted, REALTOR_MAX_RESULTS),
        'sort_by': 'list_date',
        'sort_direction': 'desc',
        'price_min': criteria.min_rent,
        'price_max': criteria.max_rent,
        'beds_min': criteria.min_bedrooms,
        'beds_max': criteria.max_bedrooms,
        'baths_min': criteria.min_bathrooms,
        'baths_max': criteria.max_bathrooms,
        'sqft_min': criteria.min_sqft,
        'sqft_max': criteria.max_sqft,
        'property_type': [name for kind in criteria.property_types for name in REALTOR_SEARCH_TYPES[kind]] or None,
        'boundary': area_geojson(criteria.area) if criteria.area else None,
    }
    return {name: value for name, value in query.items() if value is not None}

@contextmanager
def _realtor_boundary(boundary: dict[str, Any] | None) -> Iterator[None]:
    """While active, HomeHarvest searches inside the GeoJSON polygon `boundary` instead of the looked-up location."""
    if boundary is None:
        yield
        return
    import homeharvest

    scraper = homeharvest.RealtorScraper

    class BoundaryScraper(scraper):
        def handle_location(self) -> dict[str, Any]:
            return {'area_type': 'boundary', 'text': None}

        def _graphql_post(self, query: str, variables: dict[str, Any], operation_name: str) -> Any:
            if operation_name != REALTOR_SEARCH_OPERATION:
                return super()._graphql_post(query, variables, operation_name)
            for location, polygon in REALTOR_BOUNDARY_REWRITES:
                if location not in query:
                    raise RuntimeError(f'HomeHarvest no longer sends {location!r}, so it cannot search an area')
                query = query.replace(location, polygon)
            variables = {name: value for name, value in variables.items() if name != 'search_location'}
            response = super()._graphql_post(query, {**variables, 'boundary': boundary}, operation_name)
            errors = _dicts(_dict(response).get('errors'))
            if errors:
                raise RuntimeError(f'Realtor.com rejected the search area: {errors[0].get("message")}')
            return response

    homeharvest.RealtorScraper = BoundaryScraper
    try:
        yield
    finally:
        homeharvest.RealtorScraper = scraper

def fetch_realtor_results(query: dict[str, Any]) -> list[Any]:
    """Run a blocking HomeHarvest search and return its raw Realtor.com results."""
    try:
        from homeharvest import scrape_property
    except ImportError as err:
        raise FetchError(f'the homeharvest package is unavailable ({err}); run the script with uv run') from err
    arguments = {name: value for name, value in query.items() if name != 'boundary'}
    try:
        with _realtor_boundary(query.get('boundary')):
            results = scrape_property(**arguments)
    except Exception as err:  # HomeHarvest raises its own errors, OSError, ValueError and a bare Exception
        raise FetchError(f'Realtor.com search through HomeHarvest failed ({type(err).__name__}: {err})') from err
    if not isinstance(results, list):
        raise FetchError(f'unexpected HomeHarvest result ({type(results).__name__} instead of a list)')
    return results

def _realtor_bathrooms(description: dict[str, Any]) -> float | None:
    bathrooms = _first_number(description.get('baths'), _numeric(description.get('baths_consolidated')))
    full, half = _number(description.get('baths_full')), _number(description.get('baths_half'))
    if bathrooms is None and (full is not None or half is not None):
        bathrooms = (full or 0) + (half or 0) / 2
    return bathrooms

def _realtor_url(result: dict[str, Any]) -> str | None:
    href, permalink = _string(result.get('href')), _string(result.get('permalink'))
    target = href or (f'/rentals/details/{permalink}' if permalink else None)
    return _site_url(REALTOR_BASE_URL, target)

def _parse_realtor_units(result: dict[str, Any]) -> list[Listing]:
    """Turn one raw result into a Listing per rentable unit (one Listing when it has no unit list)."""
    description = _dict(result.get('description'))
    address = _dict(_dict(result.get('location')).get('address'))
    area = ', '.join(part for part in (_string(address.get('city')), _string(address.get('state_code'))) if part)
    kind = _string(description.get('type'))
    text = description.get('text')
    listings = []
    for unit in _dicts(result.get('units')) or [{}]:
        details = _dict(unit.get('description'))
        rent = _first_number(unit.get('list_price'), result.get('list_price'), result.get('list_price_min'))
        listings.append(Listing(
            source='realtor',
            title=_string(description.get('name')) or _string(address.get('line')) or kind,
            url=_realtor_url(result),
            rent=_whole(rent),
            bedrooms=_whole(_first_number(details.get('beds'), description.get('beds'))),
            bathrooms=_first_number(_realtor_bathrooms(details), _realtor_bathrooms(description)),
            sqft=_whole(_first_number(details.get('sqft'), description.get('sqft'))),
            property_type=REALTOR_PROPERTY_TYPES.get(kind or ''),
            location=area or None,
            body=(text.strip() or None) if isinstance(text, str) else None,
        ))
    return listings

def parse_realtor_results(results: list[Any], criteria: SearchCriteria) -> list[Listing]:
    """Parse raw HomeHarvest results; a property is listed by its cheapest unit matching the criteria."""
    listings: list[Listing] = []
    for result in _dicts(results):
        if len(listings) == criteria.limit:
            break
        position = _dict(_dict(_dict(result.get('location')).get('address')).get('coordinate'))
        if not _in_area(criteria.area, _number(position.get('lat')), _number(position.get('lon'))):
            continue
        listing = cheapest_match(_parse_realtor_units(result), criteria)
        if listing is not None and _matches_query(listing, criteria.query):
            listing.body = listing.body if criteria.details else None
            listings.append(listing)
    return listings

async def search_realtor(session: aiohttp.ClientSession, criteria: SearchCriteria) -> list[Listing]:
    where = 'the search area' if criteria.area else criteria.city
    print(f'searching Realtor.com rentals in {where} through HomeHarvest', file=sys.stderr)
    results = await asyncio.to_thread(fetch_realtor_results, build_realtor_query(criteria))
    return parse_realtor_results(results, criteria)

async def fetch_rendered_html(url: str, wait_selector: str, *, headed: bool = False) -> str:
    """Load a page in Chromium (new headless mode unless `headed`); return its HTML once `wait_selector` is attached."""
    try:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError
        from playwright.async_api import async_playwright
    except ImportError as err:
        raise FetchError(f'the playwright package is unavailable ({err}); run the script with uv run') from err
    seconds = BROWSER_HEADED_TIMEOUT_SECONDS if headed else BROWSER_TIMEOUT_SECONDS
    try:
        async with async_playwright() as playwright:
            # channel='chromium' runs the full browser, so headless=True is Chromium's new headless mode
            browser = await playwright.chromium.launch(channel='chromium', headless=not headed)
            try:
                page = await browser.new_page()
                response = await page.goto(url, wait_until='domcontentloaded', timeout=seconds * 1000)
                if not headed and response is not None and response.status in BROWSER_BLOCKED_STATUSES:
                    raise FetchError(
                        f'{url} answered HTTP {response.status} to the headless browser (bot check); '
                        f'--headed opens a browser window where the check can be cleared by hand'
                    )
                await page.wait_for_selector(wait_selector, state='attached', timeout=seconds * 1000)
                return await page.content()
            finally:
                await browser.close()
    except PlaywrightTimeoutError as err:
        raise FetchError(
            f'{url} showed no search results within {seconds}s (bot check or changed layout; '
            f'--headed opens a browser window where a check can be cleared by hand)'
        ) from err
    except PlaywrightError as err:
        if "Executable doesn't exist" in str(err):
            raise FetchError(f'Chromium for Playwright is not installed; run: {BROWSER_INSTALL_COMMAND}') from err
        reason = (str(err).splitlines() or [type(err).__name__])[0]
        raise FetchError(f'browser navigation to {url} failed ({reason})') from err

def build_zillow_url(
        city: str,
        *,
        min_rent: int | None = None,
        max_rent: int | None = None,
        min_bedrooms: int | None = None,
        max_bedrooms: int | None = None,
        min_bathrooms: float | None = None,
        min_sqft: int | None = None,
        max_sqft: int | None = None,
        property_types: tuple[str, ...] = (),
        query: str | None = None,
        area: tuple[Point, ...] = (),
) -> str:
    """Build the Zillow rentals search URL for a free-form city name, with filters as a searchQueryState parameter.

    An area replaces the city: Zillow is asked for the map section that contains the polygon.
    """
    slug = re.sub(r'[^a-z0-9]+', '-', city.lower()).strip('-')
    url = f'{ZILLOW_BASE_URL}/homes/for_rent/' + ('' if area else f'{slug}_rb/')
    wanted = {key for kind in property_types for key in ZILLOW_HOME_TYPE_FILTERS[kind]}
    filters: dict[str, Any] = {
        'mp': _positive_range(min_rent, max_rent),
        'beds': {'min': 0, 'max': 0} if max_bedrooms == 0 else _positive_range(min_bedrooms, max_bedrooms),
        'baths': _positive_range(min_bathrooms, None),
        'sqft': _positive_range(min_sqft, max_sqft),
        'att': {'value': query.strip()} if query and query.strip() else {},
        **{key: {'value': False} for key in ZILLOW_HOME_TYPE_KEYS if wanted and key not in wanted},
    }
    filters = {name: value for name, value in filters.items() if value}
    if not filters and not area:
        return url
    state: dict[str, Any] = {'isMapVisible': True, 'mapBounds': area_bounds(area)} if area else {}
    state['filterState'] = {**ZILLOW_RENTALS_ONLY, **filters}
    return f'{url}?{urlencode({"searchQueryState": json.dumps(state, separators=(",", ":"))})}'

def _zillow_price(item: dict[str, Any]) -> float | None:
    price = item.get('price')
    return _first_number(item.get('unformattedPrice'), _parse_rent(price if isinstance(price, str) else None))

def _zillow_property_type(result: dict[str, Any]) -> str | None:
    if result.get('isBuilding') is True:
        return 'apartment'
    home_type = _dict(_dict(result.get('hdpData')).get('homeInfo')).get('homeType')
    return ZILLOW_PROPERTY_TYPES.get(home_type) if isinstance(home_type, str) else None

def _parse_zillow_units(result: dict[str, Any]) -> list[Listing]:
    """Turn one search result into a Listing per unit type (one Listing when it is a single home)."""
    area = ', '.join(filter(None, (_string(result.get('addressCity')), _string(result.get('addressState')))))
    url = _site_url(ZILLOW_BASE_URL, _string(result.get('detailUrl')))
    listings = []
    for unit in _dicts(result.get('units')) or [{}]:
        listings.append(Listing(
            source='zillow',
            title=_string(result.get('buildingName')) or _string(result.get('address')),
            url=url,
            rent=_whole(_first_number(_zillow_price(unit), _zillow_price(result))),
            bedrooms=_whole(_first_number(_numeric(unit.get('beds')), _numeric(result.get('beds')))),
            bathrooms=_first_number(_numeric(unit.get('baths')), _numeric(result.get('baths'))),
            sqft=_whole(_first_number(_numeric(unit.get('area')), _numeric(result.get('area')))),
            property_type=_zillow_property_type(result),
            location=area or None,
        ))
    return listings

def parse_zillow_results(html: str, url: str, criteria: SearchCriteria | None = None) -> list[Listing]:
    """Parse a Zillow search page's __NEXT_DATA__ results; a building is listed by its cheapest matching unit."""
    script = BeautifulSoup(html, 'html.parser').select_one(ZILLOW_DATA_SELECTOR)
    try:
        node: Any = json.loads(script.string or '') if script is not None else None
    except (ValueError, RecursionError) as err:
        raise FetchError(f'unexpected page data from {url} ({err})') from err
    for key in ZILLOW_RESULTS_PATH:
        node = node.get(key) if isinstance(node, dict) else None
    if not isinstance(node, list):
        raise FetchError(f'unexpected page markup from {url} (bot check or changed layout)')
    area = criteria.area if criteria is not None else ()
    listings = []
    for result in _dicts(node):
        position = _dict(result.get('latLong'))
        if _in_area(area, _number(position.get('latitude')), _number(position.get('longitude'))):
            listings.append(cheapest_match(_parse_zillow_units(result), criteria))
    return [listing for listing in listings if listing is not None]

async def search_zillow(session: aiohttp.ClientSession, criteria: SearchCriteria) -> list[Listing]:
    url = build_zillow_url(
        criteria.city,
        min_rent=criteria.min_rent,
        max_rent=criteria.max_rent,
        min_bedrooms=criteria.min_bedrooms,
        max_bedrooms=criteria.max_bedrooms,
        min_bathrooms=criteria.min_bathrooms,
        min_sqft=criteria.min_sqft,
        max_sqft=criteria.max_sqft,
        property_types=criteria.property_types,
        query=criteria.query,
        area=criteria.area,
    )
    print(f'searching {url} in a browser', file=sys.stderr)
    html = await fetch_rendered_html(url, ZILLOW_DATA_SELECTOR, headed=criteria.headed)
    return parse_zillow_results(html, url, criteria)[:criteria.limit]

async def search_craigslist(session: aiohttp.ClientSession, criteria: SearchCriteria) -> list[Listing]:
    url = build_search_url(
        criteria.city,
        min_rent=criteria.min_rent,
        max_rent=criteria.max_rent,
        min_bedrooms=criteria.min_bedrooms,
        max_bedrooms=criteria.max_bedrooms,
        min_bathrooms=criteria.min_bathrooms,
        max_bathrooms=criteria.max_bathrooms,
        min_sqft=criteria.min_sqft,
        max_sqft=criteria.max_sqft,
        property_types=criteria.property_types,
        query=criteria.query,
        area=criteria.area,
    )
    print(f'searching {url}', file=sys.stderr)
    html = await fetch_search_page(session, url)
    listings = parse_search_results(html, criteria.limit)
    if criteria.details and listings:
        print(f'fetching {len(listings)} posting(s)', file=sys.stderr)
        await fetch_posting_bodies(session, listings, url)
    return listings

SOURCE_SEARCHES = {'realtor': search_realtor, 'craigslist': search_craigslist, 'zillow': search_zillow}

def _app_dir(variable: str, *fallback: str) -> Path:
    root = os.environ.get(variable, '')
    return (Path(root) if os.path.isabs(root) else Path.home().joinpath(*fallback)) / APP_DIR_NAME

def cache_dir() -> Path:
    return _app_dir('XDG_CACHE_HOME', '.cache')

def data_dir() -> Path:
    return _app_dir('XDG_DATA_HOME', '.local', 'share')

def saved_path() -> Path:
    return data_dir() / 'saved.json'

def watch_path() -> Path:
    return data_dir() / 'watch.json'

def areas_path() -> Path:
    return data_dir() / 'areas.json'

def reviews_path() -> Path:
    return data_dir() / 'reviews.json'

def _now() -> datetime:
    return datetime.now(timezone.utc)

def _timestamp() -> str:
    return _now().isoformat(timespec='seconds')

def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically, readable by the owner only."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, indent=2)
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise

def _criteria_digest(criteria: SearchCriteria, ignored: tuple[str, ...], **extra: Any) -> str:
    fields = {key: value for key, value in asdict(criteria).items() if key not in ignored}
    if not criteria.area:
        del fields['area']  # a search without an area keeps the digest it had before areas existed
    fields['city'] = ' '.join(criteria.city.lower().split())
    fields['property_types'] = sorted(criteria.property_types)
    return hashlib.sha256(json.dumps({**fields, **extra}, sort_keys=True).encode('utf-8')).hexdigest()[:24]

def cache_path(source: str, criteria: SearchCriteria) -> Path:
    return cache_dir() / f'{source}-{_criteria_digest(criteria, ("limit", "headed"), version=STORE_VERSION)}.json'

def load_cached(source: str, criteria: SearchCriteria, ttl_minutes: int) -> list[Listing] | None:
    """Return the cached listings of the same search no older than `ttl_minutes`, else None.

    An entry counts only when it was fetched with at least this search's limit; it is cut down to that limit.
    """
    path = cache_path(source, criteria)
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
        age = time.time() - float(payload['fetched_at'])
        fetched = payload['limit']
        if fetched is not None and (criteria.limit is None or int(fetched) < criteria.limit):
            return None
        listings = [listing_from_dict(item) for item in payload['listings']][:criteria.limit]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as err:
        print(f'ignoring unreadable cache entry {path} ({type(err).__name__}: {err})', file=sys.stderr)
        return None
    if not 0 <= age <= ttl_minutes * 60:
        return None
    print(f'using cached {source} results from {int(age // 60)} min ago (--refresh fetches again)', file=sys.stderr)
    return listings

def store_cached(source: str, criteria: SearchCriteria, listings: list[Listing]) -> None:
    """Cache one source's listings and drop cache entries older than CACHE_MAX_AGE_SECONDS; failures only warn."""
    payload = {
        'version': STORE_VERSION,
        'fetched_at': time.time(),
        'limit': criteria.limit,
        'listings': [asdict(item) for item in listings],
    }
    try:
        _write_json(cache_path(source, criteria), payload)
    except OSError as err:
        print(f'could not update the cache in {cache_dir()} ({err})', file=sys.stderr)
        return
    for entry in cache_dir().glob('*-*.json'):  # the search entries only: geocode.json is kept
        try:
            if time.time() - entry.stat().st_mtime > CACHE_MAX_AGE_SECONDS:
                entry.unlink()
        except OSError:
            continue  # another run removed it first, or it cannot be removed: pruning is best effort

def _read_store(path: Path, section: str, kind: type) -> Any:
    """Read one section of a store file; a missing file is an empty store, a malformed one a StoreError."""
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return kind()
    except (OSError, ValueError, RecursionError) as err:
        raise StoreError(f'cannot read {path} ({err}); fix or remove it') from err
    content = payload.get(section) if isinstance(payload, dict) else None
    if not isinstance(content, kind) or payload.get('version') != STORE_VERSION:
        raise StoreError(f'{path} has no valid version {STORE_VERSION} {section!r} section; fix or remove it')
    return content

@contextmanager
def _store_lock() -> Iterator[None]:
    """Hold an exclusive lock so concurrent runs do not lose each other's saved or watch updates."""
    path = data_dir() / 'lock'
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), 'w', encoding='utf-8')
    except OSError as err:
        raise StoreError(f'cannot lock {path} ({err})') from err
    with handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield

def _write_store(path: Path, section: str, content: Any) -> None:
    try:
        _write_json(path, {'version': STORE_VERSION, section: content})
    except OSError as err:
        raise StoreError(f'cannot write {path} ({err})') from err

def load_saved() -> list[Listing]:
    path = saved_path()
    try:
        return [listing_from_dict(item) for item in _read_store(path, 'listings', list)]
    except ValueError as err:
        raise StoreError(f'{path} holds an invalid listing ({err}); fix or remove it') from err

def resolve_refs(listings: list[Listing], refs: list[str]) -> list[Listing]:
    """Resolve result numbers (1-based) or URLs to listings, raising StoreError for any that match nothing."""
    by_url = {listing.url: listing for listing in listings if listing.url}
    selected: list[Listing] = []
    for ref in refs:
        if ref.isascii() and ref.isdigit():
            if not 1 <= int(ref) <= len(listings):
                raise StoreError(f'no listing number {ref} (this list has {len(listings)} listing(s))')
            selected.append(listings[int(ref) - 1])
        elif ref in by_url:
            selected.append(by_url[ref])
        else:
            raise StoreError(f'no listing with URL {ref} in this list')
    return selected

def save_listings(selected: list[Listing]) -> None:
    """Add listings to the saved store, keeping the original save time of ones already there."""
    with _store_lock():
        saved = {listing.key: listing for listing in load_saved()}
        for listing in selected:
            previous = saved.get(listing.key)
            listing.saved_at = previous.saved_at if previous else _timestamp()
            saved[listing.key] = listing
        _write_store(saved_path(), 'listings', [{**asdict(listing), 'watch': None} for listing in saved.values()])

def mark_saved(listings: list[Listing]) -> None:
    """Set saved_at on listings that are in the saved store; an unreadable store only warns."""
    try:
        saved = {listing.key: listing.saved_at for listing in load_saved()}
    except StoreError as err:
        print(f'saved listings are not marked: {err}', file=sys.stderr)
        return
    for listing in listings:
        listing.saved_at = saved.get(listing.key)

def _review(raw: Any) -> dict[str, Any] | None:
    """Keep the valid parts of a listing review: status, rating 1 to 5 and notes; None when it says nothing."""
    review = _dict(raw)
    status = review.get('status') if review.get('status') in REVIEW_STATUSES else None
    rating = _number(review.get('rating'))
    rating = int(rating) if rating in range(1, 6) else None
    notes = review.get('notes').strip()[:REVIEW_NOTE_CHARACTERS] if isinstance(review.get('notes'), str) else ''
    if not (status or rating or notes):
        return None
    return {'status': status, 'rating': rating, 'notes': notes, 'updated': _string(review.get('updated')) or ''}

def load_reviews() -> dict[str, dict[str, Any]]:
    """Return the stored reviews by listing key, without the ones that say nothing."""
    stored = _read_store(reviews_path(), 'reviews', dict)
    return {key: review for key, review in ((key, _review(value)) for key, value in stored.items()) if review}

def save_review(key: str, raw: Any) -> dict[str, Any] | None:
    """Store the review of one listing, or remove it when the review says nothing; returns what was stored."""
    review = _review(raw)
    if review:
        review['updated'] = _timestamp()
    with _store_lock():
        reviews = load_reviews()
        if review:
            reviews[key] = review
        else:
            reviews.pop(key, None)
        _write_store(reviews_path(), 'reviews', reviews)
    return review

def apply_watch(listings: list[Listing], sources: list[str], criteria: SearchCriteria) -> None:
    """Flag each listing as new, changed (rent differs) or seen against earlier runs of the same search."""
    digest = _criteria_digest(criteria, ('limit', 'details', 'headed'), sources=sorted(sources))
    cutoff = (_now() - timedelta(days=WATCH_MAX_AGE_DAYS)).isoformat(timespec='seconds')
    with _store_lock():
        searches = _read_store(watch_path(), 'searches', dict)
        for search in searches.values():
            entries = _dict(_dict(search).get('seen'))
            recent = {key: entry for key, entry in entries.items() if str(_dict(entry).get('at', '')) >= cutoff}
            _dict(search)['seen'] = recent
        before = _dict(_dict(searches.get(digest)).get('seen'))
        after = dict(before)
        for listing in listings:
            previous = before.get(listing.key)
            listing.watch = 'new' if previous is None else 'seen' if previous.get('rent') == listing.rent else 'changed'
            after[listing.key] = {'rent': listing.rent, 'at': _timestamp()}
        searches[digest] = {'city': criteria.city, 'sources': sorted(sources), 'seen': after}
        searches = {key: search for key, search in searches.items() if _dict(search).get('seen')}
        _write_store(watch_path(), 'searches', searches)

async def run_search(args: argparse.Namespace) -> list[Listing]:
    """Search the selected sources in order, failing fast, until the requested page and one more listing are found.

    No source is asked for more than that total, and later sources are skipped once it is reached. Every source gets
    the same limit, whatever earlier sources returned, so that it returns the same listings for every page.
    """
    criteria = SearchCriteria.from_args(args)
    sites = site_sources(args.source)
    wanted = None if criteria.limit is None else args.page * criteria.limit + 1
    use_cache = args.cache_ttl > 0
    listings: list[Listing] = []
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout, headers={'User-Agent': USER_AGENT}) as session:
        for source in sites:
            if wanted is not None and len(listings) >= wanted:
                break
            share = replace(criteria, limit=wanted)
            fresh = args.refresh or args.watch or not use_cache
            found = None if fresh else load_cached(source, share, args.cache_ttl)
            if found is None:
                try:
                    found = await SOURCE_SEARCHES[source](session, share)
                except FetchError as err:
                    raise FetchError(f'{source}: {err}' if len(sites) > 1 else str(err)) from err
                if use_cache and found:
                    store_cached(source, share, found)
            listings.extend(found)
    return listings[:wanted]

def select_page(args: argparse.Namespace, listings: list[Listing]) -> tuple[list[Listing], bool]:
    """Cut the search results down to the requested page and tell whether more results follow it."""
    if not args.limit:
        return listings, False
    end = args.page * args.limit
    return listings[end - args.limit:end], len(listings) > end

def apply_stores(args: argparse.Namespace, listings: list[Listing]) -> list[Listing]:
    """Mark saved listings, then apply --watch/--new-only and --save to this run's results."""
    mark_saved(listings)
    if args.watch:
        apply_watch(listings, args.source, SearchCriteria.from_args(args))
        if args.new_only:
            listings = [listing for listing in listings if listing.watch != 'seen']
    if args.save:
        selected = resolve_refs(listings, args.save)
        save_listings(selected)
        print(f'saved {len(selected)} listing(s) to {saved_path()}', file=sys.stderr)
    return listings

def run_saved_command(args: argparse.Namespace) -> list[Listing]:
    """Handle --list-saved and --unsave: return the saved listings after removing the referenced ones."""
    if not args.unsave:
        return load_saved()
    with _store_lock():
        saved = load_saved()
        removed = {listing.key for listing in resolve_refs(saved, args.unsave)}
        saved = [listing for listing in saved if listing.key not in removed]
        _write_store(saved_path(), 'listings', [asdict(listing) for listing in saved])
    print(f'removed {len(removed)} saved listing(s) from {saved_path()}', file=sys.stderr)
    return saved

def check_stores(args: argparse.Namespace) -> None:
    """Fail before any network request when a store this run must update is unreadable."""
    if args.save:
        load_saved()
    if args.watch:
        _read_store(watch_path(), 'searches', dict)

def load_areas() -> dict[str, tuple[Point, ...]]:
    """Return the saved search areas by name."""
    path = areas_path()
    try:
        return {name: validate_area(points) for name, points in _read_store(path, 'areas', dict).items()}
    except ValueError as err:
        raise StoreError(f'{path} holds an invalid area ({err}); fix or remove it') from err

def save_area(name: str, points: tuple[Point, ...]) -> None:
    """Add or replace one saved search area."""
    with _store_lock():
        areas = {**load_areas(), name: points}
        _write_store(areas_path(), 'areas', {key: [list(point) for point in value] for key, value in areas.items()})

def resolve_area(area: str | tuple[Point, ...] | None) -> tuple[Point, ...]:
    """Turn the --area value into polygon corners, looking a name up in the saved areas."""
    if not isinstance(area, str):
        return area or ()
    areas = load_areas()
    if area not in areas:
        known = ', '.join(sorted(areas)) or 'none'
        raise StoreError(f'no saved area {area!r} in {areas_path()} (saved: {known}); draw it with --draw {area}')
    return areas[area]

def render_draw_page(city: str, points: tuple[Point, ...], nonce: str) -> str:
    """Fill the map page template with the city to show, the polygon to start from and the script nonce."""
    settings = json.dumps({'city': city, 'points': points, 'maxPoints': AREA_MAX_POINTS}).replace('<', '\\u003c')
    template = DRAW_PAGE.read_text(encoding='utf-8')
    return template.replace('__NONCE__', nonce).replace('__SETTINGS__', settings)

def _draw_handler(
        token: str, page: bytes, policy: str, outcome: dict[str, Any], done: threading.Event,
) -> type[BaseHTTPRequestHandler]:
    """Build the request handler of the map page: it serves the page and takes the drawn polygon or a cancel."""

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _reply(self, status: int, body: bytes, content_type: str = 'application/json') -> None:
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Content-Security-Policy', policy)
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _reply_json(self, status: int, payload: dict[str, Any]) -> None:
            self._reply(status, json.dumps(payload).encode('utf-8'))

        def _posted_points(self) -> Any:
            length = _numeric(self.headers.get('Content-Length'))
            if length is None or length > DRAW_MAX_BODY_BYTES:
                raise ValueError('area request has no size or is too large')
            try:
                return _dict(json.loads(self.rfile.read(int(length)))).get('points')
            except RecursionError:
                raise ValueError('area request is nested too deeply') from None

        def do_GET(self) -> None:
            if self.path == f'/{token}/':
                self._reply(200, page, 'text/html; charset=utf-8')
            else:
                self._reply_json(404, {'error': 'not found'})

        def do_POST(self) -> None:
            if self.path == f'/{token}/cancel':
                done.set()
                self._reply_json(200, {})
            elif self.path == f'/{token}/area':
                try:
                    points = validate_area(self._posted_points())
                except ValueError as err:
                    self._reply_json(400, {'error': str(err)})
                    return
                outcome['points'] = points
                done.set()
                self._reply_json(200, {'points': len(points)})
            else:
                self._reply_json(404, {'error': 'not found'})

    return Handler

def open_browser(url: str) -> bool:
    """Open `url` in the default browser, which gets /dev/null as its output instead of this script's.

    A browser started here outlives the script: it must not print into the results or keep the caller's pipes open.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    outputs = (os.dup(1), os.dup(2))
    null = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(null, 1)
        os.dup2(null, 2)
        return webbrowser.open(url)
    except webbrowser.Error:
        return False
    finally:
        os.dup2(outputs[0], 1)
        os.dup2(outputs[1], 2)
        for descriptor in (null, *outputs):
            os.close(descriptor)

def draw_area(city: str, initial: tuple[Point, ...] = ()) -> tuple[Point, ...]:
    """Serve the map page on a loopback port, open it in the browser and return the polygon drawn there."""
    token, nonce = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
    outcome: dict[str, Any] = {}
    done = threading.Event()
    try:
        page = render_draw_page(city, initial, nonce).encode('utf-8')
        handler = _draw_handler(token, page, DRAW_CONTENT_POLICY.format(nonce=nonce), outcome, done)
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    except (OSError, UnicodeDecodeError) as err:
        raise DrawError(f'cannot serve the map page {DRAW_PAGE} ({err})') from err
    url = f'http://127.0.0.1:{server.server_address[1]}/{token}/'
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        print(f'draw the search area at {url} (waiting up to {DRAW_TIMEOUT_SECONDS} s)', file=sys.stderr)
        if not open_browser(url):
            print('no browser could be started; open that address by hand', file=sys.stderr)
        done.wait(DRAW_TIMEOUT_SECONDS)
    except KeyboardInterrupt:
        raise DrawError('drawing the search area was interrupted') from None
    finally:
        server.shutdown()
        server.server_close()
    if 'points' in outcome:
        return outcome['points']
    if done.is_set():
        raise DrawError('drawing the search area was cancelled')
    raise DrawError(f'no search area was drawn within {DRAW_TIMEOUT_SECONDS} s')

def select_area(args: argparse.Namespace) -> tuple[Point, ...]:
    """Return the polygon to search in: drawn now and saved (--draw), taken from --area, or empty for the whole city."""
    if args.draw is None:
        return resolve_area(args.area)
    points = draw_area(args.city, load_areas().get(args.draw, ()))
    try:
        save_area(args.draw, points)
    except StoreError as err:
        print(f'the drawn search area is used for this search but was not saved: {err}', file=sys.stderr)
    else:
        print(
            f'saved the search area as {args.draw!r} in {areas_path()}; search it again with --area {args.draw}',
            file=sys.stderr,
        )
    return points

def geocode_cache_path() -> Path:
    return cache_dir() / 'geocode.json'

def normalize_query(query: str) -> str:
    """Bring a place query into the form that is sent to the geocoder and keys its cache."""
    return re.sub(r'\s*,(?:\s*,)*\s*', ', ', ' '.join(query.lower().replace('.', ' ').split())).strip(', ')

def street_address(text: str | None) -> str | None:
    """Return the street address `text` starts with, without unit, further house numbers or trailing text, else None."""
    head = ' '.join((text or '').split('|')[0].split())
    match = STREET_NUMBER_PATTERN.match(head)
    if not match:
        return None
    words = UNIT_SUFFIX_PATTERN.sub('', head[match.end():]).replace('.', ' ').split()
    for index, word in enumerate(words[1:], start=1):
        if word.lower() in STREET_SUFFIXES:
            follows = words[index + 1:index + 2]
            words = words[:index + 1] + [name for name in follows if name.lower() in STREET_DIRECTIONS]
            break
    return ' '.join([match.group(1), *words]) if words else None

def body_address(body: str | None) -> str | None:
    """Return the first street address written out in a listing description, else None."""
    found = (street_address(match.group(0)) for match in BODY_ADDRESS_PATTERN.finditer(body or ''))
    return next((street for street in found if street), None)

def url_address(url: str | None) -> tuple[str | None, str | None]:
    """Return the (address query, ZIP code) a Realtor.com style listing URL carries, each None when it has none."""
    match = URL_ADDRESS_PATTERN.search(urlparse(url or '').path)
    if not match:
        return None, None
    street, city, state, zip_code = match.groups()
    street = street_address(street.replace('-', ' '))
    return (f"{street}, {city.replace('-', ' ')}, {state} {zip_code}" if street else None), zip_code

def geocode_queries(listing: Listing, zip_code: str | None = None) -> list[tuple[str, bool]]:
    """The places to look one listing up at, best first, each with whether it only approximates the address.

    Tried in turn: the street address in the title, the one in the listing URL, the first one in the description,
    the title as the name of a community, then the ZIP code and the town. `zip_code` is used when the URL has none.
    """
    by_url, url_zip = url_address(listing.url)
    zip_code = url_zip or zip_code
    region = ' '.join(filter(None, (listing.location, zip_code)))
    by_title = street_address(listing.title)
    name = None if by_title else ' '.join((listing.title or '').split('|')[0].split())
    queries = [(f'{by_title}, {region}', False)] if by_title and region else []
    if by_url:
        queries.append((by_url, False))
    queries += [(f'{place}, {region}', False) for place in (body_address(listing.body), name) if place and region]
    queries += [(place, True) for place in (zip_code, listing.location) if place]
    unique: dict[str, tuple[str, bool]] = {}
    for query, rough in queries:
        unique.setdefault(normalize_query(query), (query, rough))
    return list(unique.values())

def _coordinate(value: Any, limit: int) -> float | None:
    try:
        number = float(value) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None
    except ValueError:
        return None
    return number if number is not None and -limit <= number <= limit else None

def request_geocode(query: str) -> Place | None:
    """Ask Nominatim where a place is: latitude, longitude, whether the answer is coarse, and its ZIP code.

    Coarse means a street, town or ZIP code area was found instead of a building. None when Nominatim knows no such
    place; FetchError when it gave no usable answer.
    """
    place = {'postalcode': query} if ZIP_PATTERN.fullmatch(query) else {'q': query}
    url = f"{GEOCODE_URL}?{urlencode({'format': 'json', 'limit': 1, 'countrycodes': 'us', 'addressdetails': 1, **place})}"
    request = urllib.request.Request(url, headers={'User-Agent': GEOCODE_USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            hits = json.load(response)
    except (OSError, ValueError) as err:
        raise FetchError(f'geocoding {query!r} failed ({type(err).__name__}: {err})') from err
    if not isinstance(hits, list):
        raise FetchError(f'geocoding {query!r} returned an unexpected response')
    if not hits:
        return None
    hit = _dict(hits[0])
    latitude, longitude = _coordinate(hit.get('lat'), 90), _coordinate(hit.get('lon'), 180)
    if latitude is None or longitude is None:
        raise FetchError(f'geocoding {query!r} returned no usable position')
    kind = hit.get('class')
    coarse = kind in GEOCODE_COARSE_CLASSES or (kind == 'place' and hit.get('type') != 'house')
    zip_code = ZIP_PATTERN.match(_string(_dict(hit.get('address')).get('postcode')) or '')
    return latitude, longitude, coarse, zip_code.group(0) if zip_code else None

class Geocoder:
    """Looks places up at Nominatim, one request per GEOCODE_INTERVAL_SECONDS, and remembers every answer on disk.

    A place Nominatim does not know is remembered as well; a failed request is not, and after
    GEOCODE_MAX_FAILURES of them in a row the remaining places are answered from the cache only.
    """

    def __init__(self) -> None:
        self.path = geocode_cache_path()
        self.known = self._load()
        self.requests = 0
        self._failures = 0
        self._unsaved = 0
        self._last_request: float | None = None

    def _load(self) -> dict[str, Place | None]:
        try:
            places = _dict(json.loads(self.path.read_text(encoding='utf-8'))).get('places')
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, RecursionError) as err:
            print(f'ignoring the unreadable geocode cache {self.path} ({type(err).__name__}: {err})', file=sys.stderr)
            return {}
        known: dict[str, Place | None] = {}
        for query, place in _dict(places).items():
            if place is None:
                known[query] = None
            elif isinstance(place, list) and len(place) == 4 and isinstance(place[2], bool):
                latitude, longitude = _coordinate(place[0], 90), _coordinate(place[1], 180)
                if latitude is not None and longitude is not None:
                    known[query] = (latitude, longitude, place[2], _string(place[3]))
        return known

    def save(self) -> None:
        """Write the answers gathered since the last save; a failure only warns."""
        if not self._unsaved:
            return
        try:
            _write_json(self.path, {'version': STORE_VERSION, 'places': self.known})
        except OSError as err:
            print(f'could not update the geocode cache {self.path} ({err})', file=sys.stderr)
        self._unsaved = 0

    def _pause(self) -> None:
        if self._last_request is not None:
            time.sleep(max(0.0, GEOCODE_INTERVAL_SECONDS - (time.monotonic() - self._last_request)))
        self._last_request = time.monotonic()

    def locate(self, query: str) -> Place | None:
        """Return where a place is, from the cache when it was asked for before; None when it is not known."""
        key = normalize_query(query)
        if key in self.known:
            return self.known[key]
        if self._failures >= GEOCODE_MAX_FAILURES:
            return None
        self._pause()
        self.requests += 1
        try:
            place = request_geocode(key)
        except FetchError as err:
            self._failures += 1
            print(err, file=sys.stderr)
            if self._failures == GEOCODE_MAX_FAILURES:
                print('geocoding stopped after repeated failures; places not yet looked up stay unmapped',
                      file=sys.stderr)
            return None
        self._failures = 0
        self.known[key] = place
        self._unsaved += 1
        if self._unsaved >= GEOCODE_SAVE_EVERY:
            self.save()
            print(f'geocoding: {self.requests} places looked up so far', file=sys.stderr)
        return place

def locate_listing(listing: Listing, zip_code: str | None, geocoder: Geocoder) -> tuple[str, Place] | None:
    """Find one listing: the first query answered with a building, else the first answered coarsely, else None.

    A street address with a direction ("888 N Logan St") that is not answered with a building is asked for again
    without it, as many maps leave the direction out; that answer counts only when it is a building in the
    listing's ZIP code. The ZIP code and the town are only asked for when no better query was answered at all.
    """
    zip_code = url_address(listing.url)[1] or zip_code
    coarse = None
    for query, rough in geocode_queries(listing, zip_code):
        if rough and coarse:
            break
        place = geocoder.locate(query)
        if not rough and zip_code and not (place and not place[2]):
            plain = DIRECTED_STREET_PATTERN.sub(r'\1 ', query)
            other = geocoder.locate(plain) if plain != query else None
            if other and not other[2] and other[3] == zip_code:
                place = other
        if place and not rough and not place[2]:
            return query, place
        if place and not coarse:
            coarse = (f'ZIP {query}' if ZIP_PATTERN.fullmatch(query) else query, (place[0], place[1], True, place[3]))
    return coarse

def parse_rent_bands(raw: str) -> tuple[int, ...]:
    """Parse the --rent-bands value: the upper rents of the colour bands, e.g. "1500,1700,1800"."""
    try:
        bands = sorted({int(part) for part in raw.split(',') if part.strip()})
    except ValueError:
        raise ValueError(f'rent bands must be whole numbers separated by commas, got {raw!r}') from None
    if not 1 <= len(bands) < len(RENT_BAND_COLORS) or bands[0] <= 0:
        raise ValueError(f'give 1 to {len(RENT_BAND_COLORS) - 1} rent bands above 0, got {raw!r}')
    return tuple(bands)

def derive_rent_bands(rents: list[int]) -> tuple[int, ...]:
    """Pick up to three band limits at the quartiles of the rents, rounded to RENT_BAND_STEP; none without rents."""
    ordered = sorted(rents)
    if not ordered:
        return ()
    quartiles = (ordered[(len(ordered) - 1) * part // 4] for part in (1, 2, 3))
    bands = sorted({max(RENT_BAND_STEP, round(rent / RENT_BAND_STEP) * RENT_BAND_STEP) for rent in quartiles})
    return tuple(band for band in bands if band < ordered[-1]) or (bands[0],)

def _fit(extra: Any) -> dict[str, Any]:
    """Keep the parts of a filtered listing's optional "fit" object that the map uses; anything else is dropped."""
    fit = _dict(_dict(extra).get('fit'))
    zip_code = fit.get('zip') if isinstance(fit.get('zip'), str) and ZIP_PATTERN.fullmatch(fit['zip']) else None
    flags = [flag for flag in fit['flags'] if isinstance(flag, str)] if isinstance(fit.get('flags'), list) else []
    return {'area': _string(fit.get('area')), 'zip': zip_code, 'flags': flags}

def _place(raw: Any) -> dict[str, Any] | None:
    """Keep a valid stored map position (lat, lon, approximate, label) of a listing; None when there is none."""
    place = _dict(raw)
    latitude, longitude = _coordinate(place.get('lat'), 90), _coordinate(place.get('lon'), 180)
    if latitude is None or longitude is None:
        return None
    return {
        'lat': latitude, 'lon': longitude, 'approximate': place.get('approximate') is True,
        'label': _string(place.get('label')) or '',
    }

def load_listing_file(path: str, kind: str = 'json') -> tuple[str | None, list[Listing], list[dict[str, Any]]]:
    """Read a listing file: its city, its listings and what each listing holds besides its fields.

    `kind` is "json" for a file written by --format json (or exported from a map page) and "map" for a page
    written by --format map, whose embedded data is read. Keys the script does not know are ignored, so a file
    that was filtered or annotated by hand still loads.
    """
    try:
        content = Path(path).read_text(encoding='utf-8')
        if kind == 'map':
            embedded = MAP_DATA_PATTERN.search(content)
            if not embedded:
                raise MapError(f'{path} holds no map data; expected a page written by --format map')
            content = embedded.group(1)
        payload = json.loads(content)
    except (OSError, ValueError, RecursionError) as err:
        raise MapError(f'cannot read the listings in {path} ({type(err).__name__}: {err})') from err
    items = _dict(payload).get('listings')
    if not isinstance(items, list):
        raise MapError(f'{path} holds no "listings" list; expected a file written by --format json or map')
    if kind == 'map':
        places = {
            index: {**pin, 'label': pin.get('place')}
            for pin in _dicts(payload.get('pins')) for index in pin.get('listings') or ()
        }
        items = [
            {**item, 'fit': {'area': item.get('area'), 'flags': item.get('flags')}, 'place': places.get(index)}
            if isinstance(item, dict) else item
            for index, item in enumerate(items)
        ]
    listings = []
    for number, item in enumerate(items, start=1):
        try:
            listings.append(listing_from_dict(item))
        except ValueError as err:
            raise MapError(f'{path}: listing {number} is not usable ({err})') from err
    return _string(payload.get('city')), listings, items

def _newest_review(*reviews: dict[str, Any] | None) -> dict[str, Any] | None:
    known = [review for review in reviews if review]
    return max(known, key=lambda review: review['updated'], default=None)

def build_map(
        listings: list[Listing], extras: list[dict[str, Any]], geocoder: Geocoder, bands: tuple[int, ...] | None,
        city: str | None = None, reviews: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Geocode the listings and return the data of the map page: listings, one pin per position, rent bands.

    `extras` holds the raw form of each listing, or is empty; a position stored there is used as it is. `reviews`
    holds the stored reviews by listing key; the newer of it and the review in `extras` is shown. Listings that
    share a position share a pin; a listing no place was found for is listed under "unmapped".
    """
    records: list[dict[str, Any]] = []
    pins: dict[tuple[float, float, bool], dict[str, Any]] = {}
    unmapped: list[int] = []
    try:
        for index, listing in enumerate(listings):
            extra = _dict(extras[index]) if extras else {}
            fit = _fit(extra)
            body = listing.body or ''
            records.append({
                **{key: value for key, value in asdict(listing).items() if key != 'body'},
                'body': body[:MAP_BODY_CHARACTERS],
                'area': fit['area'],
                'flags': fit['flags'],
                'key': listing.key,
                'review': _newest_review(_review(extra.get('review')), (reviews or {}).get(listing.key)),
            })
            place = _place(extra.get('place'))
            if place:
                found = (place['label'], (place['lat'], place['lon'], place['approximate'], None))
            else:
                found = locate_listing(listing, fit['zip'], geocoder)
            if not found:
                unmapped.append(index)
                continue
            name, (latitude, longitude, rough, _) = found
            spot = (round(latitude, 6), round(longitude, 6), rough)
            pin = pins.setdefault(spot, {
                'lat': spot[0], 'lon': spot[1], 'approximate': rough, 'place': name, 'listings': [],
            })
            pin['listings'].append(index)
    finally:
        geocoder.save()
    if bands is None:
        bands = derive_rent_bands([listing.rent for listing in listings if listing.rent is not None])
    return {
        'city': city,
        'created': _timestamp(),
        'bands': [{'max': limit, 'color': RENT_BAND_COLORS[rank]} for rank, limit in enumerate(bands)],
        'aboveColor': RENT_BAND_COLORS[len(bands)],
        'live': False,
        'area': None,
        'listings': records,
        'pins': list(pins.values()),
        'unmapped': unmapped,
    }

def map_counts(data: dict[str, Any]) -> tuple[int, int, int]:
    """Count the listings of a map that are placed exactly, placed approximately and not placed."""
    rough = sum(len(pin['listings']) for pin in data['pins'] if pin['approximate'])
    return len(data['listings']) - rough - len(data['unmapped']), rough, len(data['unmapped'])

def render_map_page(data: dict[str, Any]) -> str:
    """Fill the map page template with the map data; the result is one standalone HTML file."""
    nonce = secrets.token_urlsafe(16)
    try:
        template = MAP_PAGE.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as err:
        raise MapError(f'cannot read the map page {MAP_PAGE} ({err})') from err
    return (
        template.replace('__POLICY__', MAP_CONTENT_POLICY.format(nonce=nonce))
        .replace('__NONCE__', nonce)
        .replace('__DATA__', json.dumps(data).replace('<', '\\u003c'))
    )

def format_map(
        listings: list[Listing], extras: list[dict[str, Any]], bands: tuple[int, ...] | None, city: str | None,
        *, live: bool = False, area: tuple[Point, ...] = (),
) -> str:
    """Render listings as the map page and report on stderr how many of them could be placed.

    `live` marks a page that show_map serves: only there can the page store reviews and save listings. `area` is
    the search area: the page opens with it as its drawn area, so only the listings inside are shown.
    """
    try:
        reviews = load_reviews()
    except StoreError as err:
        print(f'stored reviews are not shown: {err}', file=sys.stderr)
        reviews = {}
    data = build_map(listings, extras, Geocoder(), bands, city, reviews)
    data['live'] = live
    data['area'] = [list(point) for point in area] or None
    exact, rough, missing = map_counts(data)
    print(
        f'mapped {exact} listing(s) exactly and {rough} approximately on {len(data["pins"])} pin(s); '
        f'{missing} not mapped',
        file=sys.stderr,
    )
    return render_map_page(data)

def _map_handler(token: str, page: bytes, listings: dict[str, Listing]) -> type[BaseHTTPRequestHandler]:
    """Build the request handler of the served map page, under a secret path.

    It serves the page, stores the review of one of `listings` (POST review), saves some of them (POST save) and
    tells what was reviewed and saved since it started (GET state), so that a reloaded page shows it.
    """
    changed: dict[str, dict[str, Any]] = {'reviews': {}, 'saved': {}}

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _reply(self, status: int, body: bytes, content_type: str = 'application/json') -> None:
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _reply_json(self, status: int, payload: dict[str, Any]) -> None:
            self._reply(status, json.dumps(payload).encode('utf-8'))

        def _posted(self) -> dict[str, Any]:
            length = _numeric(self.headers.get('Content-Length'))
            if length is None or length > DRAW_MAX_BODY_BYTES:
                raise ValueError('request has no size or is too large')
            try:
                return _dict(json.loads(self.rfile.read(int(length))))
            except RecursionError:
                raise ValueError('request is nested too deeply') from None

        def _review(self, posted: dict[str, Any]) -> dict[str, Any]:
            if posted.get('key') not in listings:
                raise ValueError('no such listing on this map')
            changed['reviews'][posted['key']] = save_review(posted['key'], posted)
            return {'review': changed['reviews'][posted['key']]}

        def _save(self, posted: dict[str, Any]) -> dict[str, Any]:
            keys = posted.get('keys')
            if not isinstance(keys, list) or not keys or not all(key in listings for key in keys):
                raise ValueError('no such listing on this map')
            selected = [listings[key] for key in dict.fromkeys(keys)]
            save_listings(selected)
            changed['saved'].update({listing.key: listing.saved_at for listing in selected})
            return {'saved': {listing.key: listing.saved_at for listing in selected}}

        def do_GET(self) -> None:
            if self.path == f'/{token}/':
                self._reply(200, page, 'text/html; charset=utf-8')
            elif self.path == f'/{token}/state':
                self._reply_json(200, changed)
            else:
                self._reply_json(404, {'error': 'not found'})

        def do_POST(self) -> None:
            actions = {f'/{token}/review': self._review, f'/{token}/save': self._save}
            if self.path not in actions:
                self._reply_json(404, {'error': 'not found'})
                return
            try:
                self._reply_json(200, actions[self.path](self._posted()))
            except ValueError as err:
                self._reply_json(400, {'error': str(err)})
            except StoreError as err:
                self._reply_json(500, {'error': str(err)})

    return Handler

def wait_for_interrupt() -> None:
    """Block until the user presses Ctrl+C."""
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass

def show_map(page: str, listings: list[Listing]) -> None:
    """Serve the map page on a loopback port and open it in the browser, until the user presses Ctrl+C.

    The page is served, not opened as a file, because the tile server refuses requests without a Referer. While
    it is served, the page stores reviews of `listings` and saves listings through this server.
    """
    token = secrets.token_urlsafe(16)
    by_key = {listing.key: listing for listing in listings}
    try:
        server = ThreadingHTTPServer(('127.0.0.1', 0), _map_handler(token, page.encode('utf-8'), by_key))
    except OSError as err:
        raise MapError(f'cannot serve the map page ({err}); write it to a file with --output FILE') from err
    url = f'http://127.0.0.1:{server.server_address[1]}/{token}/'
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        print(f'showing the map at {url} (press Ctrl+C to stop; --output FILE writes it instead)', file=sys.stderr)
        if not open_browser(url):
            print('no browser could be started; open that address by hand', file=sys.stderr)
        wait_for_interrupt()
    finally:
        server.shutdown()
        server.server_close()

def write_output(text: str, path: str | None) -> None:
    """Print the output, or write it to the --output file ("-" also prints)."""
    if path is None or path == '-':
        print(text)
        return
    try:
        Path(path).write_text(f'{text}\n', encoding='utf-8')
    except OSError as err:
        raise MapError(f'cannot write {path} ({err})') from err
    print(f'wrote {path}', file=sys.stderr)

def _or_dash(value: Any) -> str:
    return '-' if value is None else str(value)

def format_table(listings: list[Listing], *, with_body: bool = False) -> str:
    if not listings:
        return 'No listings found.'
    headers = ['#', 'SOURCE', 'RENT', 'BR', 'BA', 'SQFT', 'TYPE', 'STATUS', 'LOCATION', 'TITLE', 'URL']
    rows = [
        [
            str(index),
            listing.source,
            _or_dash(f'${listing.rent:,}' if listing.rent is not None else None),
            _or_dash(listing.bedrooms),
            _or_dash(f'{listing.bathrooms:g}' if listing.bathrooms is not None else None),
            _or_dash(listing.sqft),
            _or_dash(listing.property_type),
            ','.join(filter(None, (listing.watch, 'saved' if listing.saved_at else None))) or '-',
            _or_dash(listing.location),
            _or_dash(listing.title),
            _or_dash(listing.url),
        ]
        for index, listing in enumerate(listings, start=1)
    ]
    widths = [max(len(row[col]) for row in [headers, *rows]) for col in range(len(headers) - 1)]
    lines = []
    for row in [headers, *rows]:
        cells = [cell.ljust(widths[col]) for col, cell in enumerate(row[:-1])]
        lines.append('  '.join([*cells, row[-1]]).rstrip())
    table = '\n'.join(lines)
    if not with_body:
        return table
    bodies = [
        f'\n[{index}] {_or_dash(listing.title)}\n{listing.body or "(no posting body found)"}'
        for index, listing in enumerate(listings, start=1)
    ]
    return '\n'.join([table, *bodies])

def format_sources(output_format: str) -> str:
    """Describe every available source as a table or as JSON."""
    sources = [
        {
            'name': name,
            'default': name in DEFAULT_SOURCES,
            'browser': name in BROWSER_SOURCES,
            'description': description,
        }
        for name, description in SOURCE_DESCRIPTIONS.items()
    ]
    if output_format == 'json':
        return json.dumps({'sources': sources}, indent=2)
    rows = [['SOURCE', 'DEFAULT', 'BROWSER', 'DESCRIPTION']]
    rows += [
        [source['name'], *('yes' if source[key] else 'no' for key in ('default', 'browser')), source['description']]
        for source in sources
    ]
    widths = [max(len(row[col]) for row in rows) for col in range(len(rows[0]) - 1)]
    return '\n'.join('  '.join([*map(str.ljust, row, widths), row[-1]]) for row in rows)

def format_areas(areas: dict[str, tuple[Point, ...]], output_format: str) -> str:
    """Describe the saved search areas as a table (name, corner count, bounding box) or as JSON (name, points)."""
    if output_format == 'json':
        return json.dumps({'areas': [{'name': name, 'points': points} for name, points in areas.items()]}, indent=2)
    if not areas:
        return 'No saved areas.'
    rows = [['NAME', 'POINTS', 'SOUTH', 'WEST', 'NORTH', 'EAST']]
    for name, points in areas.items():
        bounds = area_bounds(points)
        rows.append([name, str(len(points)), *(str(bounds[side]) for side in ('south', 'west', 'north', 'east'))])
    widths = [max(len(row[col]) for row in rows) for col in range(len(rows[0]))]
    return '\n'.join('  '.join(map(str.ljust, row, widths)).rstrip() for row in rows)

def _kept_extras(extra: dict[str, Any]) -> dict[str, Any]:
    """The parts of a listing read from a file that JSON output passes on: its fit, review and map position."""
    kept = {'fit': extra.get('fit') or None, 'review': _review(extra.get('review')), 'place': _place(extra.get('place'))}
    return {key: value for key, value in kept.items() if isinstance(value, dict)}

def format_json(
        city: str | None, listings: list[Listing], *, page: int | None = None, more: bool = False,
        extras: list[dict[str, Any]] | None = None,
) -> str:
    """Render listings as JSON; `city` and the paging keys are omitted for the saved list, which is no search.

    `extras` holds, per listing, what its source file held besides the listing fields; see _kept_extras.
    """
    records = [asdict(listing) for listing in listings]
    for record, extra in zip(records, extras or ()):
        record.update(_kept_extras(_dict(extra)))
    payload = {
        **({'city': city} if city is not None else {}),
        **({'page': page, 'next_page': page + 1 if more else None} if page is not None else {}),
        'count': len(listings),
        'listings': records,
    }
    return json.dumps(payload, indent=2)

class ConfigError(Exception):
    pass

def config_path() -> str:
    return os.path.expanduser(os.path.join('~', *CONFIG_FILE_PARTS))

def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
        return value[1:-1].strip()
    return value

def _parse_config_value(key: str, raw: str) -> Any:
    if key in CONFIG_BOOLEAN_KEYS:
        try:
            return configparser.ConfigParser.BOOLEAN_STATES[raw.strip().lower()]
        except KeyError:
            raise ConfigError(f'{key} must be yes/no, on/off, true/false or 1/0, got {raw!r}') from None
    value = _unquote(raw) if key in CONFIG_TEXT_KEYS else raw.strip()
    if key == 'query':
        return value or None
    if key == 'format':
        if value not in FORMAT_CHOICES:
            raise ConfigError(f'format must be one of {", ".join(FORMAT_CHOICES)}, got {raw!r}')
        return value
    parsers = {'source': parse_sources, 'property_type': parse_property_types, 'area': parse_area}
    if key in parsers:
        try:
            return parsers[key](value)
        except ValueError as err:
            raise ConfigError(str(err)) from None
    if key == 'city':
        if not value:
            raise ConfigError('city must not be empty')
        if not craigslist_subdomain(value):
            raise ConfigError('city must contain at least one letter or digit')
        return value
    try:
        number = CONFIG_NUMBER_TYPES[key](value)
    except ValueError:
        raise ConfigError(f'{key} must be a number, got {raw!r}') from None
    if not 0 <= number < math.inf:
        raise ConfigError(f'{key} must be a non-negative number, got {raw!r}')
    return number

def load_config(path: str) -> dict[str, Any]:
    if not os.path.exists(path):
        return {}
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=('#', ';'))
    try:
        with open(path, encoding='utf-8') as handle:
            parser.read_file(handle, source=path)
    except (OSError, UnicodeDecodeError) as err:
        raise ConfigError(f'cannot read config {path}: {err}') from None
    except configparser.Error as err:
        raise ConfigError(f'invalid config file: {err}') from None
    if parser.defaults():
        raise ConfigError(f'{path}: keys must be inside [{CONFIG_SECTION}]')
    unknown_sections = [name for name in parser.sections() if name != CONFIG_SECTION]
    if unknown_sections:
        raise ConfigError(f'{path}: unknown section [{unknown_sections[0]}], expected [{CONFIG_SECTION}]')
    if not parser.has_section(CONFIG_SECTION):
        return {}
    values: dict[str, Any] = {}
    try:
        for key, raw in parser.items(CONFIG_SECTION):
            if key not in CONFIG_KEYS:
                raise ConfigError(f'unknown key {key!r} in [{CONFIG_SECTION}]')
            values[key] = _parse_config_value(key, raw)
        for low, high in RANGE_KEYS:
            if _crossed(values.get(low), values.get(high)):
                raise ConfigError(f'{low} must not exceed {high}')
    except ConfigError as err:
        raise ConfigError(f'{path}: {err}') from None
    return values

def _crossed(low: float | None, high: float | None) -> bool:
    """True when both bounds are given and the minimum exceeds the maximum."""
    return low is not None and high is not None and low > high

def _merge_lists(groups: list[list[str]] | None) -> list[str] | None:
    """Flatten the values of a repeatable list option, dropping duplicates and keeping order."""
    return None if groups is None else list(dict.fromkeys(name for group in groups for name in group))

def apply_config(args: argparse.Namespace, config: dict[str, Any], path: str = '') -> None:
    args.source = _merge_lists(args.source)
    args.property_type = _merge_lists(args.property_type)
    cli_keys = {key for key in CONFIG_KEYS if getattr(args, key, None) is not None}
    if args.draw is not None:
        cli_keys.add('area')  # --draw supplies the area of this run, like --area would
    for key, value in config.items():
        if key not in cli_keys:
            setattr(args, key, value)
    for low, high in RANGE_KEYS:
        if not _crossed(getattr(args, low), getattr(args, high)):
            continue
        if (low in cli_keys) == (high in cli_keys):
            continue  # same source: config conflicts are caught by load_config, CLI ones by validate_args
        from_config, from_cli = (high, low) if low in cli_keys else (low, high)
        raise ConfigError(
            f'{from_config} = {getattr(args, from_config)} from {path} conflicts with '
            f'--{from_cli.replace("_", "-")} {getattr(args, from_cli)} '
            f'(min must not exceed max; the CLI value wins for the same key, nothing is dropped)'
        )
    if args.limit is None:
        args.limit = DEFAULT_LIMIT
    if args.cache_ttl is None:
        args.cache_ttl = DEFAULT_CACHE_TTL_MINUTES
    if args.format is None:
        args.format = DEFAULT_FORMAT
    if args.details is None:
        args.details = False
    if args.headed is None:
        args.headed = False
    if args.source is None:
        args.source = list(DEFAULT_SOURCES)
    if args.property_type is None:
        args.property_type = []

def _parsed_argument(parse: Any) -> Any:
    def convert(raw: str) -> Any:
        try:
            return parse(raw)
        except ValueError as err:
            raise argparse.ArgumentTypeError(str(err)) from None

    return convert

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='find_housing.py',
        description='Search rentals on Realtor.com, Craigslist and Zillow without the LLM agent.',
    )
    parser.add_argument(
        '--source',
        action='append',
        type=_parsed_argument(parse_source),
        metavar='SOURCE',
        help=f'where the listings come from; repeat the option to combine several, in the order given (default: '
             f'{DEFAULT_SOURCES[0]}). A site to search: {", ".join((*SOURCE_CHOICES, ALL_SOURCES))} (also '
             f's:NAME). A file of listings: json:FILE (also j:FILE, or a bare path ending in .json), written by '
             f'--format json or exported from a map page; map:FILE (also m:FILE, or a bare path ending in .html), '
             f'written by --format map. Listings from files pass the same rent, bedroom, bathroom, size, property '
             f'type and --query filters; a listing found twice is kept once. With file sources only, no --city is '
             f'needed and nothing is fetched',
    )
    parser.add_argument('--city', help='city name, e.g. "san francisco" (required unless set in the config file)')
    parser.add_argument(
        '--area',
        type=_parsed_argument(parse_area),
        metavar='NAME|POINTS',
        help='search inside a polygon instead of the whole city: the name of an area saved by --draw, or its corners '
             'as "lat,lon;lat,lon;lat,lon[;...]". Realtor.com and Zillow then search the polygon even where it '
             'leaves the city; Craigslist searches the circle around it',
    )
    parser.add_argument(
        '--draw',
        nargs='?',
        const=DEFAULT_AREA_NAME,
        type=_parsed_argument(parse_area_name),
        metavar='NAME',
        help=f'open a map in the browser, draw the search area there and search it; the area is saved as NAME '
             f'(default: {DEFAULT_AREA_NAME}) for later --area NAME runs, and an area already saved under that name '
             f'is shown for redrawing. Waits up to {DRAW_TIMEOUT_SECONDS} s',
    )
    parser.add_argument('--min-rent', type=int, help='minimum monthly rent in USD')
    parser.add_argument('--max-rent', type=int, help='maximum monthly rent in USD')
    parser.add_argument('--min-bedrooms', type=int, help='minimum number of bedrooms')
    parser.add_argument('--max-bedrooms', type=int, help='maximum number of bedrooms; 0 lists studios only')
    parser.add_argument('--min-bathrooms', type=float, help='minimum number of bathrooms')
    parser.add_argument('--max-bathrooms', type=float, help='maximum number of bathrooms')
    parser.add_argument('--min-sqft', type=int, help='minimum living area in square feet')
    parser.add_argument('--max-sqft', type=int, help='maximum living area in square feet')
    parser.add_argument(
        '--property-type',
        action='append',
        type=_parsed_argument(parse_property_types),
        metavar='TYPE[,TYPE...]',
        help=f'property type to include: {", ".join(PROPERTY_TYPES)}; repeat the option or separate names with '
             f'commas (default: every type)',
    )
    parser.add_argument('--query', help='free-text search, e.g. "dog friendly"')
    parser.add_argument(
        '--limit',
        type=int,
        help=f'maximum number of results in total, filled from the sources in the order given; 0 returns every '
             f'result (default: {DEFAULT_LIMIT})',
    )
    parser.add_argument(
        '--page',
        type=int,
        default=1,
        help='which page of --limit results to print, to continue a search that reported more results (default: 1)',
    )
    parser.add_argument(
        '--details',
        action=argparse.BooleanOptionalAction,
        help='include each listing body (Craigslist: one request per listing); --no-details overrides the config file',
    )
    parser.add_argument(
        '--format',
        choices=FORMAT_CHOICES,
        help='output format (default: table); map builds one HTML page that shows the listings as pins on a map, '
             'after looking their addresses up at nominatim.openstreetmap.org (one request per second, answers are '
             'cached), then serves it on a loopback port and opens it in the browser until Ctrl+C; with --output '
             'the page is written instead',
    )
    parser.add_argument(
        '--output',
        metavar='FILE',
        help='write what any action prints (results, --list-saved, --list-sources, --list-areas, --check-args) to '
             'FILE instead of standard output; "-" is standard output',
    )
    parser.add_argument(
        '--rent-bands',
        type=_parsed_argument(parse_rent_bands),
        metavar='RENT[,RENT...]',
        help=f'upper rents of the pin colors of --format map, e.g. "1500,1700,1800" (1 to '
             f'{len(RENT_BAND_COLORS) - 1} values; default: the quartiles of the rents shown)',
    )
    parser.add_argument(
        '--headed',
        action=argparse.BooleanOptionalAction,
        help='open a visible browser window for browser-based sources (zillow) instead of headless Chromium, so a '
             'bot check can be cleared by hand (default: headless, no window)',
    )
    parser.add_argument(
        '--cache-ttl',
        type=int,
        metavar='MINUTES',
        help=f'reuse the results of an identical search for this many minutes; 0 turns the cache off '
             f'(default: {DEFAULT_CACHE_TTL_MINUTES})',
    )
    parser.add_argument('--refresh', action='store_true', help='ignore cached results and store the fresh ones')
    parser.add_argument(
        '--save',
        nargs='+',
        metavar='REF',
        help='save listings from this search, each given as its number in the results or its URL',
    )
    parser.add_argument(
        '--unsave',
        nargs='+',
        metavar='REF',
        help='remove saved listings, each given as its number in --list-saved or its URL; needs no --city',
    )
    parser.add_argument(
        '--list-saved',
        action='store_true',
        help='print the saved listings (honours --format) and exit 0 without network access; needs no --city',
    )
    parser.add_argument(
        '--watch',
        action='store_true',
        help='compare with earlier --watch runs of the same search and flag each listing as new, changed (rent '
             'differs) or seen; always fetches fresh results',
    )
    parser.add_argument('--new-only', action='store_true', help='like --watch, but print only new or changed listings')
    parser.add_argument(
        '--list-sources',
        action='store_true',
        help='print the available sources (honours --format) and exit 0 without network access; needs no --city',
    )
    parser.add_argument(
        '--list-areas',
        action='store_true',
        help='print the saved search areas (honours --format) and exit without network access; needs no --city',
    )
    parser.add_argument(
        '--check-args',
        action='store_true',
        help='print the parsed arguments as JSON and exit 0 without network access',
    )
    return parser

def validate_modes(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    args.watch = args.watch or args.new_only
    if args.draw is not None and args.area is not None:
        parser.error('--draw cannot be combined with --area (--draw NAME redraws the saved area NAME)')
    if (args.list_saved or args.unsave) and (args.save or args.watch or args.draw is not None):
        parser.error('--list-saved and --unsave cannot be combined with --save, --watch, --new-only or --draw')
    files = len(args.source) - len(site_sources(args.source))
    if files and args.watch:
        parser.error('--watch and --new-only need site sources only (json: and map: files are not watched)')
    if files == len(args.source) and args.draw is not None:
        parser.error('--draw needs a site source to search (for the listings of a file, use --area or the Draw tool of the map)')
    if args.rent_bands is not None and args.format != 'map':
        parser.error('--rent-bands needs --format map')
    if args.save and args.watch:
        parser.error('--save cannot be combined with --watch or --new-only (they renumber the results)')

def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if site_sources(args.source) or args.city is not None:
        if args.city is None:
            parser.error(f'--city is required (or set city in [{CONFIG_SECTION}] of {config_path()})')
        if not args.city.strip():
            parser.error('--city must not be empty')
        if not craigslist_subdomain(args.city):
            parser.error('--city must contain at least one letter or digit')
    for key in (*(key for pair in RANGE_KEYS for key in pair), 'cache_ttl', 'limit'):
        value = getattr(args, key)
        if value is not None and not 0 <= value < math.inf:
            parser.error(f'--{key.replace("_", "-")} must be a non-negative number')
    if args.page < 1:
        parser.error('--page must be at least 1')
    if args.page > 1 and not args.limit:
        parser.error('--page needs a --limit above 0 (--limit 0 already returns every result)')
    for low, high in RANGE_KEYS:
        if _crossed(getattr(args, low), getattr(args, high)):
            parser.error(f'--{low.replace("_", "-")} must not exceed --{high.replace("_", "-")}')

def reexec_with_uv(argv: list[str]) -> int:
    if os.environ.get(UV_REEXEC_ENV):
        print('error: aiohttp and beautifulsoup4 are unavailable even under uv run', file=sys.stderr)
        return 1
    env = {**os.environ, UV_REEXEC_ENV: '1'}
    cmd = ['uv', 'run', '--quiet', os.path.abspath(__file__), *argv]
    try:
        completed = subprocess.run(cmd, env=env, check=False)
    except OSError as err:
        print(f'error: aiohttp and beautifulsoup4 missing and uv could not start ({err})', file=sys.stderr)
        return 1
    if completed.returncode == 2:
        print('error: could not resolve aiohttp and beautifulsoup4 via uv run (uv exited 2)', file=sys.stderr)
    return 0 if completed.returncode == 0 else 1

def gather_listings(args: argparse.Namespace) -> tuple[str | None, list[Listing], dict[int, dict[str, Any]]]:
    """Collect the listings of every source, in the order the sources were given.

    The sites are searched together, where the first of them stands. The listings of a file pass the search
    filters; with a file among the sources, a listing found twice is kept once, the first time it appears.
    A search area drops the listings of a file whose stored position lies outside it, except for the map format:
    the map page gets the area as a filter that can be removed there.
    Returns the city, the listings and, by id() of a listing from a file, what the file held about it.
    """
    criteria = SearchCriteria.from_args(args)
    sites = site_sources(args.source)
    city, listings, extras, searched = args.city, [], {}, False
    inside, unplaced = criteria.area if args.format != 'map' else (), 0
    for source in args.source:
        kind, _, path = source.partition(':')
        if not path:
            if not searched:
                searched = True
                listings.extend(asyncio.run(run_search(args)))
            continue
        file_city, found, items = load_listing_file(path, kind)
        city = city or file_city
        for listing, item in zip(found, items):
            if not (matches_criteria(listing, criteria) and _matches_query(listing, criteria.query)):
                continue
            place = _place(_dict(item).get('place')) if inside else None
            if place and not area_contains(inside, place['lat'], place['lon']):
                continue
            unplaced += bool(inside) and place is None
            listings.append(listing)
            extras[id(listing)] = _dict(item)
    if unplaced:
        print(
            f'{unplaced} listing(s) from files have no stored position and are not limited by the search area '
            f'(--format map places them)',
            file=sys.stderr,
        )
    if len(sites) == len(args.source):
        return city, listings, extras
    unique: dict[str, Listing] = {}
    for listing in listings:
        first = unique.setdefault(listing.key, listing)
        if first is not listing and id(first) not in extras and id(listing) in extras:
            extras[id(first)] = extras[id(listing)]
    return city, list(unique.values()), extras

def main(argv: list[str] | None = None) -> int:
    forwarded = sys.argv[1:] if argv is None else list(argv)
    parser = build_parser()
    args = parser.parse_args(forwarded)
    try:
        config = load_config(config_path())
        apply_config(args, config, config_path())
    except ConfigError as err:
        parser.error(str(err))
    try:
        if args.list_sources:
            write_output(format_sources(args.format), args.output)
            return 0
        if args.list_areas:
            write_output(format_areas(load_areas(), args.format), args.output)
            return 0
    except (StoreError, MapError) as err:
        print(f'error: {err}', file=sys.stderr)
        return 1
    validate_modes(parser, args)
    stored = bool(args.list_saved or args.unsave)
    if not stored:
        validate_args(parser, args)

    if args.check_args:
        try:
            write_output(json.dumps(vars(args), indent=2), args.output)
        except MapError as err:
            print(f'error: {err}', file=sys.stderr)
            return 1
        return 0

    if aiohttp is None and not stored and site_sources(args.source):
        return reexec_with_uv(forwarded)

    city, extras, more = args.city, [], False
    try:
        if stored:
            city, listings = None, run_saved_command(args)
        else:
            check_stores(args)
            args.area = select_area(args)
            city, listings, held = gather_listings(args)
            listings, more = select_page(args, listings)
            listings = apply_stores(args, listings)
            extras = [held.get(id(listing), {}) for listing in listings] if held else []
        serve = args.format == 'map' and args.output is None
        if args.format == 'map':
            area = args.area if isinstance(args.area, tuple) else ()
            output = format_map(listings, extras, args.rent_bands, city, live=serve, area=area)
        elif args.format == 'json':
            output = format_json(city, listings, page=None if stored else args.page, more=more, extras=extras)
        else:
            output = format_table(listings, with_body=args.details)
        if more and args.format != 'json':
            print(f'more results follow: repeat the search with --page {args.page + 1}', file=sys.stderr)
        if serve:
            show_map(output, listings)
        else:
            write_output(output, args.output)
    except (FetchError, StoreError, DrawError, MapError) as err:
        print(f'error: {err}', file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())

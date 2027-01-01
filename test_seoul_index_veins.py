"""Tests for the six veins added 21 Aug 2026 from the data.seoul.go.kr sweep.

Every test here asserts a GUARD FIRES. That is deliberate: none of the traps
these veins carry announces itself. The feeds do not error, they do not return
nothing, and they do not crash the harvester — they hand back a plausible number
that means something other than what its field name says. A green run of the
bot proves nothing about any of them, which is why they are tested where they
live rather than through a composed card.

No network, no model call, no posting: http_get_json is stubbed per test.
"""
import json, re, sys, types, unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.argv = ['test']
sys.path.insert(0, str(Path(__file__).resolve().parent))
import seoul_index_post as S
# These fixtures are synthetic feeds, which fail the source checks by design;
# the checks themselves are tested in test_seoul_index_source_checks.py.
S.SOURCE_CHECKS = False
import unittest.mock
import tempfile as _tempfile
from pathlib import Path as _Path
# transport_facts() writes the per-route history file; never the real one from a test.
S.BUS_HISTORY = _Path(_tempfile.mkdtemp()) / 'bus_route_history.json'
S.KORAIL_HISTORY = _Path(_tempfile.mkdtemp()) / 'korail_station_history.json'

# ⚠️ compose() ends by checking its labels against the pool's own with a model
# call (see check_labels). These tests promise no network and no model call, so
# the CALL is switched off here: what they exercise is selection and composition, and a
# live checker would make them slow, non-deterministic and quota-hungry. The
# checker's own behavior is tested in test_seoul_index_labels.py.
S.CHECK_LABELS = False
S.REFUSE_UNTRANSLATED = False   # fixtures leave Korean to the selector


class Stub:
    """Swap http_get_json for a canned payload, restoring it afterwards."""

    def __init__(self, payloads):
        self.payloads = payloads      # {substring of URL: payload}
        self.calls = []

    def __enter__(self):
        self.real = S.http_get_json
        S.http_get_json = self._get
        return self

    def __exit__(self, *exc):
        S.http_get_json = self.real

    def _get(self, url):
        self.calls.append(url)
        for key, payload in self.payloads.items():
            if key in url:
                if isinstance(payload, Exception):
                    raise payload
                return payload
        raise RuntimeError(f'no stub for {url}')


def ok(service, rows):
    return {service: {'RESULT': {'CODE': 'INFO-000'}, 'row': rows,
                      'list_total_count': len(rows)}}


# ---------------------------------------------------------------------------
# infant: KOSIS registered children by single year of age (since 7 Oct 2026)
# ---------------------------------------------------------------------------
# Real Seoul figures from DT_1B04006, ages 0 to 5, for the three years a card
# shows (fetched 7 October 2026). The old feed (statInfantNumInfo) posted births as "under 1" and a
# 2025 copied from 2024; see infant_facts().
INFANT_KOSIS = {
    2015: [77668, 78187, 76152, 83046, 78850, 78745],
    2020: [45165, 50482, 53099, 57331, 64404, 68808],
    2025: [43645, 39703, 37268, 39955, 42056, 43053],
}


class InfantFromKosis(unittest.TestCase):
    def facts(self, data=None, state=None):
        import subprocess as real_subprocess
        data = INFANT_KOSIS if data is None else data
        codes = list(S.INFANT_AGE_CODE.values())

        def run(cmd, **kw):
            out = [{'PRD_DE': str(y), 'C2': codes[a], 'DT': str(v)}
                   for y, ages in data.items() for a, v in enumerate(ages)]
            return types.SimpleNamespace(stdout=json.dumps(out), returncode=0)

        S.subprocess.run = run
        try:
            return S.infant_facts('KOSISKEY', state if state is not None else {})
        finally:
            S.subprocess.run = real_subprocess.run

    def test_under_1_is_the_registered_population_aged_0_not_births(self):
        facts = self.facts(state={'infant_i': 0})
        self.assertEqual([f['label_en'] for f in facts], ['2015', '2020', '2025'])
        # 2025: 43,645 children aged 0, where 45,516 were born that year.
        self.assertEqual(facts[-1]['value_en'], '43,645')
        self.assertEqual(S.INFANT_PERIOD['en'], 'Children under 1')

    def test_a_band_sums_its_single_years(self):
        facts = self.facts(state={'infant_i': 3})       # under 6
        self.assertEqual(S.INFANT_PERIOD['en'], 'Children under 6')
        self.assertEqual(facts[-1]['num'], sum(INFANT_KOSIS[2025]))

    def test_the_bands_rotate(self):
        state, seen = {}, []
        for _ in range(len(S.INFANT_SERIES)):
            self.facts(state=state)
            seen.append(S.INFANT_PERIOD['en'])
        self.assertEqual(len(set(seen)), len(S.INFANT_SERIES))

    def test_a_missing_year_means_no_card(self):
        data = {y: v for y, v in INFANT_KOSIS.items() if y != 2015}
        self.assertEqual(self.facts(data), [])

    def test_a_year_missing_an_age_is_not_used(self):
        data = dict(INFANT_KOSIS)
        data[2026] = [1, 2, 3]          # a partial newest year
        facts = self.facts(data, state={'infant_i': 0})
        self.assertEqual([f['label_en'] for f in facts], ['2015', '2020', '2025'])

    def test_no_kosis_key_means_no_card(self):
        self.assertEqual(S.infant_facts(None, {}), [])

    def test_the_card_credits_kosis_and_says_registered(self):
        facts = self.facts(state={'infant_i': 0})
        c = S.compose({'opener_en': 'Seoul’s children, a decade apart',
                       'opener_ko': '10년 사이 서울의 아이들',
                       'picks': [{'id': f['id']} for f in facts]}, facts)
        self.assertIn('Statistics Korea', c['src_en'])
        self.assertNotIn('data.seoul.go.kr', c['src_en'])
        self.assertIn('Registered residents', c['note_en'])


# ---------------------------------------------------------------------------
# SmartUncomfStatMonth: the running year hides a year-to-date total in a month
# ---------------------------------------------------------------------------
def year_row(year, months, total=None):
    r = {'YEAR': year}
    for i, m in enumerate(months, 1):
        r[f'MON_{i:02d}'] = float(m)
    r['MON_TOTAL'] = float(total if total is not None else sum(months))
    return r


COMPLETE = [year_row('2025', [50000] * 12), year_row('2024', [60000] * 12),
            year_row('2023', [70000] * 12)]
# ⚠️ The real 2026 row: MON_07 held 435,518, which was MON_TOTAL and also the
# sum of Jan-Jun. Publishing it as July would have been six times too large.
RUNNING = year_row('2026', [66038, 63038, 73495, 76110, 77418, 79419,
                            435518, 0, 0, 0, 0, 0], total=435518)


# ⚠️ A running year in DECEMBER has no empty months at all, so the zero-month
# check cannot see it and ONLY the arithmetic check does. Without this fixture
# the suite passed with the arithmetic check deleted — found by mutation, not by
# a green run.
DECEMBER_RUNNING = year_row('2027', [10000] * 11 + [110000], total=110000)


class ComplaintRunningYear(unittest.TestCase):
    def facts(self, rows):
        with Stub({'SmartUncomfStatMonth': ok('SmartUncomfStatMonth', rows)}):
            return S.complaint_facts('KEY')

    def test_the_running_year_is_rejected(self):
        labels = {f['label_en'] for f in self.facts([RUNNING] + COMPLETE)}
        self.assertNotIn('2026', labels)

    def test_the_running_years_inflated_month_never_appears(self):
        vals = {f['value_en'] for f in self.facts([RUNNING] + COMPLETE)}
        self.assertNotIn('435,518', vals)

    def test_complete_years_are_kept(self):
        labels = {f['label_en'] for f in self.facts([RUNNING] + COMPLETE)}
        self.assertEqual(labels, {'2025', '2024', '2023'})

    def test_a_year_with_an_empty_month_is_not_complete(self):
        partial = year_row('2022', [1000] * 11 + [0])
        labels = {f['label_en'] for f in self.facts(COMPLETE + [partial])}
        self.assertNotIn('2022', labels)

    def test_a_december_running_year_is_caught_by_arithmetic_alone(self):
        # Every month non-zero, so the empty-month check is blind here: the
        # months sum to 220,000 against a stated total of 110,000.
        labels = {f['label_en'] for f in self.facts([DECEMBER_RUNNING] + COMPLETE)}
        self.assertNotIn('2027', labels)
        self.assertNotIn('110,000', {f['value_en']
                                     for f in self.facts([DECEMBER_RUNNING] + COMPLETE)})

    def test_too_few_complete_years_yields_nothing(self):
        self.assertEqual(self.facts([RUNNING] + COMPLETE[:2]), [])


# ---------------------------------------------------------------------------
# SPOP_DAILYSUM_JACHI_250: a citywide row sits among the districts
# ---------------------------------------------------------------------------
def dn(name, day, night, stamp='20260817'):
    return {'STDR_DE_ID': stamp, 'SIGNGU_NM': name,
            'DAY_LVPOP_CO': str(day), 'NIGHT_LVPOP_CO': str(night)}


DN_ROWS = [dn('서울시', 9_500_000, 9_400_000),      # ⚠️ the whole city
           dn('종로구', 308_329, 207_168), dn('중구', 274_182, 192_273),
           dn('강남구', 744_354, 648_850), dn('송파구', 766_166, 726_820)]


class DaynightCitywideRow(unittest.TestCase):
    def facts(self, state=None):
        with Stub({'SPOP_DAILYSUM': ok('SPOP_DAILYSUM_JACHI_250', DN_ROWS)}):
            return S.daynight_facts('KEY', state if state is not None else {})

    def test_the_citywide_row_never_becomes_a_line(self):
        # Left in, 9.5m would tower over every district and read as one of them.
        self.assertNotIn('9,500,000', {f['value_en'] for f in self.facts()})
        self.assertNotIn('서울시', {f['label_ko'] for f in self.facts()})

    def test_the_citywide_row_is_dropped_even_if_it_gains_an_english_name(self):
        # ⚠️ Without this, the test above passes for the WRONG REASON: '서울시'
        # has no entry in the district table, so en_name's unmapped fallback
        # drops it and the explicit skip is never exercised. Give it a name and
        # only the explicit skip stands between it and the card.
        real = S.en_name
        S.en_name = lambda ko, kind: 'Seoul' if ko == '서울시' else real(ko, kind)
        try:
            facts = self.facts()
        finally:
            S.en_name = real
        self.assertNotIn('Seoul', {f['label_en'] for f in facts})
        self.assertNotIn('9,500,000', {f['value_en'] for f in facts})

    def test_districts_survive(self):
        # The extremes now carry their rank and the district in parentheses,
        # so match on containment rather than equality.
        labels = ' '.join(f['label_ko'] for f in self.facts())
        self.assertIn('종로구', labels)
        self.assertIn('중구', labels)

    def test_the_extremes_lead_with_what_they_mean(self):
        # A reader who cannot place Songpa-gu can still read the line.
        facts = self.facts()
        self.assertTrue(facts[0]['label_en'].startswith('Fullest'))
        self.assertTrue(facts[-1]['label_en'].startswith('Emptiest'))
        self.assertIn('(Songpa-gu)', facts[0]['label_en'])

    def test_day_and_night_are_never_mixed_in_one_card(self):
        state = {}
        first = {f['value_en'] for f in self.facts(state)}
        second = {f['value_en'] for f in self.facts(state)}
        self.assertNotEqual(first, second)       # alternates
        self.assertIn('308,329', first)          # daytime Jongno
        self.assertIn('207,168', second)         # night-time Jongno
        self.assertEqual(first & second, set())  # never both on one card

    def test_lines_are_flagged_estimated(self):
        self.assertTrue(all(f['estimated'] for f in self.facts()))


# ---------------------------------------------------------------------------
# WoWcbsDayStatic: three different measures share one feed
# ---------------------------------------------------------------------------
def wrow(site, measure, val, ymd='20260820'):
    return {'YMD': ymd, 'BUSNP_NM': site, 'ROF_SE_NM': measure,
            'MSRMT_VL': float(val)}


class WaterOneMeasureOnly(unittest.TestCase):
    def facts(self, rows):
        with Stub({'WoWcbsDayStatic': ok('WoWcbsDayStatic', rows)}):
            return S.water_facts('KEY')

    def test_only_intake_is_read(self):
        rows = [wrow('암사', '취수', 1_074_500), wrow('강북', '취수', 840_389),
                wrow('뚝도', '취수', 435_692),
                wrow('암사', '송수', 1_004_800),      # transmission
                wrow('동부', '공급량', 617_983)]      # supplied
        vals = {f['value_en'] for f in self.facts(rows)}
        self.assertIn('1,074,500 m³', vals)
        self.assertNotIn('1,004,800 m³', vals)   # would compare unlike things
        self.assertNotIn('617,983 m³', vals)

    def test_an_uncurated_site_is_skipped_not_romanised(self):
        rows = [wrow('암사', '취수', 1), wrow('강북', '취수', 2),
                wrow('뚝도', '취수', 3), wrow('새이름', '취수', 4)]
        self.assertNotIn('새이름', {f['label_ko'] for f in self.facts(rows)})

    def test_too_few_sites_is_no_card(self):
        self.assertEqual(self.facts([wrow('암사', '취수', 1)]), [])

    def test_only_the_newest_day_is_used(self):
        rows = [wrow('암사', '취수', 111, '20260820'), wrow('강북', '취수', 222, '20260820'),
                wrow('뚝도', '취수', 333, '20260820'), wrow('구의', '취수', 999, '20260819')]
        self.assertNotIn('999 m³', {f['value_en'] for f in self.facts(rows)})


# ---------------------------------------------------------------------------
# ListNecessariesPricesService: a flat spread is not an index
# ---------------------------------------------------------------------------
_PSEQ = iter(range(1, 10**6))


def prow(a_name, price, gu, kind='전통시장', date='2026-08-14', market=None):
    return {'ITEM_NAME': a_name, 'PRC': str(price), 'SGG_NM': gu,
            'MRKT_TYPE_SE_NM': kind, 'CHCK_YMD': date, 'SN': next(_PSEQ),
            'MRKT_MART_NM': market or f'{gu} {kind} 시장'}


# A row older than the window, so the newest-first paging knows the round is
# whole: without one, _price_rows never reaches the round's start and gives up.
def old_row():
    return prow('계란 10개', 1, '종로구', date='2026-08-01')


CABBAGE = '배추(가을) 1포기'


SEOUL_GU = ['종로구', '중구', '용산구', '성동구', '광진구', '동대문구', '중랑구', '성북구',
            '강북구', '도봉구', '노원구', '은평구', '서대문구', '마포구', '양천구', '강서구',
            '구로구', '금천구', '영등포구', '동작구', '관악구', '서초구', '강남구', '송파구',
            '강동구']


# A whole round reaches every district (the source check refuses fewer than
# PRICE_MIN_DISTRICTS), so every fixture carries one row per district for a
# product no test asks about.
def round_filler(date='2026-08-14'):
    return [prow('필러 1개', 1000, gu, date=date) for gu in SEOUL_GU]


class PriceSpreadGuard(unittest.TestCase):
    def facts(self, rows, state=None):
        rows = sorted(rows + round_filler(), key=lambda r: r['CHCK_YMD'], reverse=True) + [old_row()]
        with Stub({'ListNecessariesPrices':
                   ok('ListNecessariesPricesService', rows)}):
            return S.price_facts('KEY', state if state is not None else {})

    def test_a_flat_item_is_skipped(self):
        rows = [prow(CABBAGE, 5000, '종로구'), prow(CABBAGE, 5200, '중구'),
                prow(CABBAGE, 5400, '강남구')]          # 1.08x, far under 1.5
        self.assertEqual(self.facts(rows), [])

    def test_a_real_spread_makes_a_card(self):
        rows = [prow(CABBAGE, 2992, '노원구', '대형마트'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 6900, '동작구')]
        vals = {f['value_en'] for f in self.facts(rows)}
        self.assertIn('₩2,992', vals)
        self.assertIn('₩6,900', vals)       # both ends must survive

    def test_dearest_is_the_dearest_shop_not_a_districts_cheapest(self):
        # Two markets in Dongjak: until 7 October 2026 the district kept its
        # MINIMUM (6,900) and "Dearest" was that, not the 9,000 shop.
        rows = [prow(CABBAGE, 2992, '노원구', '대형마트'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 6900, '동작구', market='a'), prow(CABBAGE, 9000, '동작구', market='b')]
        top = next(f for f in self.facts(rows) if f['label_en'].startswith('Dearest'))
        self.assertEqual(top['value_en'], '₩9,000')

    def test_another_variety_is_never_set_beside_it(self):
        rows = [prow(CABBAGE, 3000, '노원구'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 4600, '동작구'),
                prow('배추(여름) 1포기', 9900, '중구')]   # summer cabbage
        self.assertNotIn('₩9,900', {f['value_en'] for f in self.facts(rows, {'price_i': 1})})

    def test_the_whole_round_counts_and_each_market_its_latest(self):
        rows = [prow(CABBAGE, 2000, '노원구', date='2026-08-10'),
                prow(CABBAGE, 3500, '광진구', date='2026-08-12'),
                prow(CABBAGE, 6900, '동작구', date='2026-08-14'),
                prow(CABBAGE, 1000, '광진구', date='2026-08-11', market='광진구 전통시장 시장')]
        facts = self.facts(rows, {'price_i': 1})
        vals = {f['value_en'] for f in facts}
        self.assertIn('₩2,000', vals)        # four days back, same round
        self.assertNotIn('₩1,000', vals)     # that market's older price
        self.assertEqual(S.PRICE_PERIOD['en'], 'August 10 to 14')

    def test_labels_are_never_repeated(self):
        rows = [prow(CABBAGE, 2992, '노원구', '대형마트', market='x'),
                prow(CABBAGE, 3100, '노원구', '대형마트', market='y'),
                prow(CABBAGE, 3200, '노원구', '대형마트', market='z'),
                prow(CABBAGE, 3500, '광진구'), prow(CABBAGE, 6900, '동작구')]
        labels = [f['label_en'] for f in self.facts(rows, {'price_i': 1})]
        self.assertEqual(len(labels), len(set(labels)))

    def test_an_unmapped_district_is_dropped(self):
        rows = [prow(CABBAGE, 2992, '노원구', '대형마트'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 6900, '동작구'), prow(CABBAGE, 9900, '없는구')]
        self.assertNotIn('₩9,900', {f['value_en'] for f in self.facts(rows, {'price_i': 1})})

    def test_a_zero_price_is_not_a_price(self):
        rows = [prow(CABBAGE, 0, '노원구', '대형마트'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 6900, '동작구'), prow(CABBAGE, 2992, '중구', '대형마트')]
        self.assertNotIn('₩0', {f['value_en'] for f in self.facts(rows, {'price_i': 1})})

    def test_a_noted_price_is_left_out(self):
        rows = [prow(CABBAGE, 3000, '노원구'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 6900, '동작구'), prow(CABBAGE, 1000, '중구')]
        rows[-1]['RMRK'] = '농식품부 할인지원'
        self.assertNotIn('₩1,000', {f['value_en'] for f in self.facts(rows, {'price_i': 1})})

    @unittest.mock.patch.object(S, 'SOURCE_CHECKS', True)
    def test_a_round_reaching_too_few_districts_fails_its_check(self):
        rows = [prow(CABBAGE, 2992, '노원구', '대형마트'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 6900, '동작구'), old_row()]
        with Stub({'ListNecessariesPrices': ok('ListNecessariesPricesService', rows)}):
            with self.assertRaises(S.SourceCheckFailed):
                S.price_facts('KEY', {'price_i': 1})

    def test_a_product_with_two_brands_is_not_compared(self):
        rows = [prow(CABBAGE, 3000, '노원구'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 6900, '동작구')]
        rows[0]['VRTY'] = '다른 품종'
        self.assertEqual(self.facts(rows, {'price_i': 1}), [])

    def test_a_round_that_never_ends_is_not_used(self):
        rows = [prow(CABBAGE, 2992, '노원구', '대형마트'), prow(CABBAGE, 3500, '광진구'),
                prow(CABBAGE, 6900, '동작구')]
        with Stub({'ListNecessariesPrices': ok('ListNecessariesPricesService', rows)}):
            self.assertEqual(S.price_facts('KEY', {'price_i': 1}), [])


# The Open Data Plaza renamed this service's fields between 30 November and
# 4 December 2026. The vein reads the new names only.
class PriceFieldNames(unittest.TestCase):
    ROWS = [(2000, '노원구', '대형마트', '2026-08-10'), (3500, '광진구', '전통시장', '2026-08-12'),
            (6900, '동작구', '전통시장', '2026-08-14')]

    def run_rows(self, rows):
        rows = sorted(rows + round_filler(), key=lambda r: r['CHCK_YMD'], reverse=True) + [old_row()]
        with Stub({'ListNecessariesPrices': ok('ListNecessariesPricesService', rows)}):
            return {f['value_en'] for f in S.price_facts('KEY', {'price_i': 1})}

    def rows(self):
        return [prow(CABBAGE, p, gu, kind, date=d) for p, gu, kind, d in self.ROWS]

    def test_new_names_build_a_card(self):
        vals = self.run_rows(self.rows())
        self.assertIn('₩2,000', vals)
        self.assertIn('₩6,900', vals)
        self.assertEqual(S.PRICE_PERIOD['en'], 'August 10 to 14')

    def test_a_feed_back_on_the_old_names_posts_nothing(self):
        old = {'CHCK_YMD': 'P_DATE', 'PRC': 'A_PRICE', 'ITEM_NAME': 'A_NAME'}
        rows = [{old.get(k, k): v for k, v in r.items()} for r in self.rows()]
        with Stub({'ListNecessariesPrices': ok('ListNecessariesPricesService', rows)}):
            self.assertEqual(S.price_facts('KEY', {'price_i': 1}), [])


# ---------------------------------------------------------------------------
# WPOSInformationTime + KMA: one hour, and the Han must be in it
# ---------------------------------------------------------------------------
def wp(station, watt, hr='13:00', ymd='20260821'):
    return {'MSRSTN_NM': station, 'WATT': str(watt), 'YMD': ymd, 'HR': hr}


def kma(t1h):
    return {'response': {'body': {'items': {'item': [
        {'category': 'T1H', 'obsrValue': str(t1h)}]}}}}


class RiverNeedsTheHanAndASpread(unittest.TestCase):
    def facts(self, rows, air=15.0):
        with Stub({'WPOSInformationTime': ok('WPOSInformationTime', rows),
                   'getUltraSrtNcst': kma(air)}):
            return S.river_facts('KEY', 'GOVKEY')

    def test_an_hour_without_the_han_is_not_used(self):
        # 18:00 has three tributaries; 13:00 has all four. The Han is required.
        rows = [wp('탄천', 28.2, '18:00'), wp('중랑천', 27.1, '18:00'),
                wp('안양천', 28.8, '18:00'),
                wp('선유', 20.0, '13:00'), wp('탄천', 21.0, '13:00'),
                wp('중랑천', 22.0, '13:00')]
        labels = {f['label_en'] for f in self.facts(rows)}
        self.assertIn('The Han at Seonyu', labels)
        # Assert on the KOREAN value: it stays bare metric, while the English
        # one carries an imperial conversion.
        self.assertIn('20.0°C', {f['value_ko'] for f in self.facts(rows)})

    def test_a_flat_summer_reading_makes_no_card(self):
        rows = [wp('선유', 28.1), wp('탄천', 27.4), wp('중랑천', 26.5)]
        self.assertEqual(self.facts(rows, air=26.5), [])   # 1.6°C spread

    def test_an_open_autumn_gap_makes_a_card(self):
        rows = [wp('선유', 20.4), wp('탄천', 20.1), wp('중랑천', 19.6)]
        self.assertTrue(self.facts(rows, air=14.8))        # 5.6°C spread

    def test_the_air_line_is_always_present(self):
        rows = [wp('선유', 20.4), wp('탄천', 20.1), wp('중랑천', 19.6)]
        self.assertIn('The air', {f['label_en'] for f in self.facts(rows, 14.8)})

    def test_no_air_reading_means_no_card(self):
        # Four near-identical river temperatures are not an index on their own.
        rows = [wp('선유', 20.4), wp('탄천', 20.1), wp('중랑천', 19.6)]
        with Stub({'WPOSInformationTime': ok('WPOSInformationTime', rows),
                   'getUltraSrtNcst': RuntimeError('down')}):
            self.assertEqual(S.river_facts('KEY', 'GOVKEY'), [])

    def test_a_station_under_maintenance_is_skipped(self):
        rows = [wp('선유', 20.4), wp('탄천', '점검중'), wp('중랑천', 19.6),
                wp('안양천', 19.9)]
        vals = {f['value_en'] for f in self.facts(rows, 14.8)}
        self.assertNotIn('점검중', vals)


class RiverOpenerAndDateline(unittest.TestCase):
    """Two rules that the noon card of 23 August 2026 broke, both requested
    that day: the opener must name whichever of air and water the sort has put
    on the TOP line, and the dateline must always say which day the hour is.

    These go end to end — river_facts through the real compose() — because both
    rules live on the far side of compose's same-unit sort, and a unit test of
    either half alone would pass while the card still read wrong."""

    HOT = [('선유', 27.2), ('탄천', 26.9), ('중랑천', 25.8), ('안양천', 28.5)]
    COLD = [('선유', 20.4), ('탄천', 20.1), ('중랑천', 19.6), ('안양천', 19.9)]

    def card(self, waters, air, hr, ymd='20260823'):
        rows = [wp(n, v, hr, ymd) for n, v in waters]
        with Stub({'WPOSInformationTime': ok('WPOSInformationTime', rows),
                   'getUltraSrtNcst': kma(air)}):
            facts = S.river_facts('KEY', 'GOVKEY')
        self.assertTrue(facts, 'the vein went inert; check the spread guard')
        # A deliberately wrong opener: the selector's river wording is discarded,
        # so if the override ever stops firing this decoy lands on the card.
        sel = {'opener_en': 'DECOY', 'opener_ko': 'DECOY', 'opener_emoji': '🌡️',
               'picks': [{'id': f['id'], 'label_en': f['label_en'],
                          'label_ko': f['label_ko'], 'emoji': ''}
                         for f in facts]}
        return S.compose(sel, facts)

    def test_air_on_top_puts_air_first_in_the_opener(self):
        c = self.card(self.HOT, 31.3, '12:00')
        self.assertEqual(c['lines'][0]['label_en'], 'The air')
        self.assertEqual(c['opener']['en'], 'Air and water in Seoul')
        self.assertEqual(c['opener']['ko'], '서울의 공기와 물')

    def test_water_on_top_puts_water_first_in_the_opener(self):
        c = self.card(self.COLD, 14.8, '12:00')
        self.assertEqual(c['lines'][0]['label_en'], 'The Han at Seonyu')
        self.assertEqual(c['opener']['en'], 'Water and air in Seoul')
        self.assertEqual(c['opener']['ko'], '서울의 물과 공기')

    def test_noon_and_midnight_are_capitalised(self):
        self.assertTrue(
            self.card(self.HOT, 31.3, '12:00')['dateline_en'].startswith('Noon,'))
        self.assertTrue(
            self.card(self.HOT, 31.3, '00:00')['dateline_en'].startswith('Midnight,'))

    def test_the_numeral_hours_are_left_alone(self):
        # .capitalize() must not touch these: "3 P.m." would be worse than the
        # bare lowercase it replaced.
        # The weekday joins the day (with_weekday, 24 September 2026).
        self.assertRegex(self.card(self.HOT, 31.3, '15:00')['dateline_en'],
                         r'^3 p\.m\., (Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), August 23$')
        self.assertRegex(self.card(self.HOT, 31.3, '08:00')['dateline_en'],
                         r'^8 a\.m\., (Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), August 23$')

    def test_the_date_rides_even_when_the_reading_is_from_today(self):
        # The old rule dated the hour only when it was NOT today, which left the
        # ordinary card headed by a bare "noon". 선유 lags the other stations by
        # about five hours, so "which day" is never safe to leave implied.
        for hr in ('12:00', '00:00', '15:00'):
            c = self.card(self.HOT, 31.3, hr)
            self.assertIn('August 23', c['dateline_en'])
            self.assertIn('8월 23일', c['dateline_ko'])

    def test_a_reading_from_another_day_is_dated_to_that_day(self):
        c = self.card(self.HOT, 31.3, '15:00', ymd='20260821')
        self.assertRegex(c['dateline_en'], r'^3 p\.m\., (Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), August 21$')
        self.assertRegex(c['dateline_ko'], r'^오후 3시, 8월 21일 \(.요일\)$')

    def test_the_footnote_says_what_a_cheon_is(self):
        # Bare names leave an English reader five temperatures and no idea that
        # three of them are waterways feeding the river they have heard of.
        # The card cannot say it on the dateline the way the water card does —
        # the reading hour is already there — so it goes in the footnote.
        c = self.card(self.HOT, 31.3, '12:00')
        self.assertIn(
            'The Anyangcheon, Tancheon and Jungnangcheon are tributaries of the Han',
            c['note_en'])
        self.assertIn('안양천·탄천·중랑천은 한강 지류', c['note_ko'])
        # The air caveat still follows it, in that order.
        self.assertLess(c['note_en'].index('tributaries'),
                        c['note_en'].index('forecast-zone'))

    def test_the_footnote_never_names_a_river_the_card_does_not_show(self):
        # 안양천 under maintenance: it drops off the card, so it must drop out of
        # the footnote too. Naming a river the reader cannot see is worse than
        # saying nothing.
        c = self.card([('선유', 20.4), ('탄천', 20.1), ('중랑천', 19.6)], 14.8, '12:00')
        self.assertIn('The Tancheon and Jungnangcheon are tributaries of the Han',
                      c['note_en'])
        self.assertNotIn('Anyangcheon', c['note_en'])
        self.assertNotIn('안양천', c['note_ko'])

    def test_the_han_is_not_called_its_own_tributary(self):
        c = self.card(self.HOT, 31.3, '12:00')
        self.assertNotIn('Seonyu', c['note_en'])
        self.assertEqual(c['note_en'].count('Han'), 1)   # once, as the parent


class ImperialConversions(unittest.TestCase):
    """Conversions ride the ENGLISH card only, and a difference is not a
    temperature."""

    def test_celsius_carries_fahrenheit_on_the_english_card_only(self):
        rows = [wp('선유', 20.4), wp('탄천', 20.1), wp('중랑천', 19.6)]
        with Stub({'WPOSInformationTime': ok('WPOSInformationTime', rows),
                   'getUltraSrtNcst': kma(14.8)}):
            facts = S.river_facts('KEY', 'GOVKEY')
        self.assertTrue(all('°F' in f['value_en'] for f in facts))
        self.assertFalse(any('°F' in f['value_ko'] for f in facts))

    def test_a_temperature_difference_uses_the_delta_formula(self):
        # ⚠️ The urban heat island runs about 2°C. As a TEMPERATURE that would
        # convert to 35.6°F; as the DIFFERENCE it is, it is 3.6°F. The wrong
        # formula gives a number ten times too large and entirely plausible.
        self.assertEqual(S.to_f_delta(2.0), '2.0°C (3.6°F)')
        self.assertEqual(S.to_f(2.0), '2.0°C (36°F)')

    def test_speed_carries_mph(self):
        self.assertEqual(S.to_mph(26), '26 km/h (16 mph)')

    def test_a_converted_value_still_sorts(self):
        # ⚠️ Without stripping the parenthetical, _sortkey returns None and the
        # card silently stops ordering its lines.
        self.assertEqual(S._sortkey('26.5°C (80°F)'), ('u:°C', 26.5))
        self.assertEqual(S._sortkey('26 km/h (16 mph)'), ('u:km/h', 26.0))

    def test_converted_lines_of_one_unit_still_share_a_sort_class(self):
        keys = [S._sortkey(v) for v in ('20.4°C (69°F)', '14.8°C (59°F)')]
        self.assertEqual(len({k[0] for k in keys}), 1)


# ---------------------------------------------------------------------------
# HRFCO: conditional, and the range comes back newest-first
# ---------------------------------------------------------------------------
def hr_level(pairs):
    return {'content': [{'ymdhm': t, 'wl': str(v)} for t, v in pairs]}


HR_TIERS = {'content': [{'wlobscd': '1018680', 'attwl': '3.9', 'wrnwl': '5.5',
                         'almwl': '6.2', 'srswl': '6.5'}]}


class LevelIsConditional(unittest.TestCase):
    def facts(self, pairs):
        with Stub({'waterlevel/list': hr_level(pairs),
                   'waterlevel/info': HR_TIERS}):
            return S.level_facts('KEY')

    def test_an_ordinary_river_is_silence(self):
        self.assertEqual(self.facts([('202608211900', 2.68)]), [])

    def test_a_high_river_speaks(self):
        facts = self.facts([('202608211900', 4.62)])
        self.assertIn('4.62 m', {f['value_en'] for f in facts})

    def test_newest_first_ordering_does_not_yield_a_stale_reading(self):
        # ⚠️ HRFCO returns the range NEWEST-FIRST. Reading the LAST row takes
        # the OLDEST — here a 2.10 m reading hours old, which would silence a
        # river that is actually at 4.62 m.
        pairs = [('202608211900', 4.62), ('202608211800', 3.10),
                 ('202608211700', 2.10)]
        vals = {f['value_en'] for f in self.facts(pairs)}
        self.assertIn('4.62 m', vals)
        self.assertNotIn('2.10 m', vals)

    def test_blank_current_slots_are_skipped_not_zeroed(self):
        with Stub({'waterlevel/list': {'content': [
                       {'ymdhm': '202608211910', 'wl': ''},
                       {'ymdhm': '202608211900', 'wl': '4.62'}]},
                   'waterlevel/info': HR_TIERS}):
            vals = {f['value_en'] for f in S.level_facts('KEY')}
        self.assertIn('4.62 m', vals)

    def test_tiers_are_read_live_not_hardcoded(self):
        tiers = {'content': [{'wlobscd': '1018680', 'attwl': '3.0',
                              'wrnwl': '4.0', 'almwl': '5.0', 'srswl': '6.0'}]}
        with Stub({'waterlevel/list': hr_level([('202608211900', 4.62)]),
                   'waterlevel/info': tiers}):
            vals = {f['value_en'] for f in S.level_facts('KEY')}
        self.assertIn('4.00 m', vals)       # the revised tier, not 5.50
        self.assertNotIn('5.50 m', vals)

    def test_a_partial_tier_set_is_refused(self):
        tiers = {'content': [{'wlobscd': '1018680', 'attwl': '3.9',
                              'wrnwl': '', 'almwl': '6.2', 'srswl': '6.5'}]}
        with Stub({'waterlevel/list': hr_level([('202608211900', 4.62)]),
                   'waterlevel/info': tiers}):
            self.assertEqual(S.level_facts('KEY'), [])

    def test_no_key_is_silence_not_a_crash(self):
        self.assertEqual(S.level_facts(None), [])

    def test_the_hour_is_dated_and_capitalised(self):
        # This period is the card's only datable one, so it is always lifted to
        # the masthead dateline. It read a bare lowercase "7 p.m." until
        # 23 August 2026 — no day at all, on the one card a reader may come back
        # to weeks later asking exactly that. See RiverOpenerAndDateline.
        self.facts([('202608211900', 4.62)])
        self.assertEqual(S.LEVEL_PERIOD['en'], '7 p.m., August 21')
        self.assertEqual(S.LEVEL_PERIOD['ko'], '오후 7시, 8월 21일')

    def test_the_word_hours_lift_but_the_numerals_do_not(self):
        self.facts([('202608210000', 4.62)])
        self.assertEqual(S.LEVEL_PERIOD['en'], 'Midnight, August 21')
        self.facts([('202608211200', 4.62)])
        self.assertEqual(S.LEVEL_PERIOD['en'], 'Noon, August 21')
        self.facts([('202608210800', 4.62)])
        self.assertEqual(S.LEVEL_PERIOD['en'], '8 a.m., August 21')


# ---------------------------------------------------------------------------
# SeoulLibraryMemberInfo
# ---------------------------------------------------------------------------
class LibraryBands(unittest.TestCase):
    def facts(self, rows):
        with Stub({'SeoulLibraryMemberInfo':
                   ok('SeoulLibraryMemberInfo', rows)}):
            return S.library_facts('KEY')

    def test_bands_outside_the_map_are_dropped(self):
        rows = [{'AGE_RANGE': '0', 'MBR_CNT': '268'},
                {'AGE_RANGE': '90', 'MBR_CNT': '50'},
                {'AGE_RANGE': '30', 'MBR_CNT': '70348'},
                {'AGE_RANGE': '40', 'MBR_CNT': '60143'},
                {'AGE_RANGE': '20', 'MBR_CNT': '49854'}]
        facts = self.facts(rows)
        # Assert on the IDS, not the formatted values: a guard that merges the
        # tiny bands into a real one also makes '268' vanish from the values,
        # which is how a broken guard passed this test at first.
        ids = {f['id'] for f in facts}
        self.assertNotIn('library_0', ids)
        self.assertNotIn('library_90', ids)
        self.assertEqual(ids, {'library_30', 'library_40', 'library_20'})
        self.assertEqual({f['value_en'] for f in facts},
                         {'70,348', '60,143', '49,854'})   # nothing absorbed

    def test_birth_years_within_a_band_are_summed(self):
        rows = [{'AGE_RANGE': '30', 'MBR_CNT': '40000'},
                {'AGE_RANGE': '30', 'MBR_CNT': '30348'},
                {'AGE_RANGE': '40', 'MBR_CNT': '60143'},
                {'AGE_RANGE': '20', 'MBR_CNT': '49854'}]
        vals = {f['value_en'] for f in self.facts(rows)}
        self.assertIn('70,348', vals)

    def test_teens_head_the_bands_not_ten_s(self):
        self.assertEqual(S.LIBRARY_BANDS['10'][0], 'Teens')
        self.assertEqual(S.LIBRARY_BANDS['20'][0], '20s')


# ---------------------------------------------------------------------------
# The library "1 in N": one publisher's numerator over another's denominator
# ---------------------------------------------------------------------------
# Every failure mode here is silent. A KOSIS outage returns a well-formed JSON
# OBJECT rather than a list; an off-by-one in the five-year band codes divides
# the teens by the twenty-somethings and prints a plausible number; and a stale
# LIBRARY_POP puts a footnote on a card whose values carry no ratio at all.
# None of those looks wrong in the output, so each is asserted here.

MEMBER_ROWS = [{'AGE_RANGE': '10', 'MBR_CNT': '10921'},
               {'AGE_RANGE': '20', 'MBR_CNT': '49876'},
               {'AGE_RANGE': '30', 'MBR_CNT': '70339'}]

# Real July 2026 figures. The teens are 342,321 + 372,808 = 715,129, and
# 715,129 / 10,921 rounds to 65 — a fixture of one band per decade would let a
# half-built denominator pass.
POP_BANDS = {'15': 342321, '20': 372808,        # 10-14 + 15-19 = the teens
             '25': 600000, '30': 627845,        # 20s: 1,227,845
             '35': 700000, '40': 769932}        # 30s: 1,469,932


class LibraryRatio(unittest.TestCase):
    def pop_rows(self, bands=None, prd='202607'):
        return [{'C1': '11', 'C2': c, 'DT': str(v), 'PRD_DE': prd}
                for c, v in (POP_BANDS if bands is None else bands).items()]

    def facts(self, kosis_payload, key='KOSIS-KEY'):
        # Seed the module dict with a lie: every test then proves the run
        # either replaced it or cleared it, never that it merely survived.
        S.LIBRARY_POP['en'], S.LIBRARY_POP['ko'] = 'STALE', 'STALE'
        payloads = {'SeoulLibraryMemberInfo': ok('SeoulLibraryMemberInfo', MEMBER_ROWS)}
        if kosis_payload is not None:
            payloads['kosis.kr'] = kosis_payload
        with Stub(payloads):
            return {f['id']: f for f in S.library_facts('KEY', key)}

    def test_a_decade_is_the_sum_of_two_published_five_year_bands(self):
        f = self.facts(self.pop_rows())
        # 715,129 / 10,921 = 65.5. Dividing by either half alone gives 31 or 34,
        # which is what an off-by-one in LIBRARY_POP_BANDS would print.
        self.assertEqual(f['library_10']['value_en'], '10,921 (1 in 65)')
        self.assertEqual(f['library_30']['value_en'], '70,339 (1 in 21)')
        self.assertEqual(S.LIBRARY_POP['en'], 'July 2026')

    def test_the_five_year_band_codes_are_the_ones_kosis_publishes(self):
        # KOSIS names a band by where the NEXT one starts: '15' is 10-14세.
        self.assertEqual(S.LIBRARY_POP_BANDS['10'], ('15', '20'))
        self.assertEqual(S.LIBRARY_POP_BANDS['80'], ('85', '90'))

    def test_the_ratio_is_a_trailing_parenthetical_so_the_card_still_sorts(self):
        f = self.facts(self.pop_rows())
        # _sortkey strips one trailing parenthetical. A "10,921 · 1 in 65" form
        # would return None here and silently drop the size sort on the card.
        self.assertEqual(S._sortkey(f['library_10']['value_en']), ('num', 10921.0))
        # No num/unit, deliberately, since 30 August 2026: library membership
        # is a static, undated running total, and cross_vein_pairs() used to
        # collide it against unrelated live crowd counts purely because both
        # landed in the same range. See seoul_index_post.py's library_facts().
        self.assertIsNone(f['library_10']['num'])
        self.assertIsNone(f['library_10']['unit'])

    def test_korean_counts_people_rather_than_translating_the_english(self):
        f = self.facts(self.pop_rows())
        self.assertEqual(f['library_10']['value_ko'], '10,921 (65명 중 1명)')

    def test_no_kosis_key_leaves_bare_counts_and_claims_nothing(self):
        f = self.facts(None, key=None)
        self.assertEqual(f['library_10']['value_en'], '10,921')
        self.assertEqual(S.LIBRARY_POP['en'], '')       # the seeded lie is gone

    def test_a_kosis_error_object_is_not_a_population(self):
        # KOSIS answers an outage, a dead key or a moved table with a DICT, not
        # a list, and with HTTP 200. Iterating it yields its keys as strings.
        f = self.facts({'err': '30', 'errMsg': '데이터가 존재하지 않습니다.'})
        self.assertEqual(f['library_10']['value_en'], '10,921')
        self.assertEqual(S.LIBRARY_POP['en'], '')

    def test_a_ratio_whose_month_cannot_be_stated_is_not_published(self):
        f = self.facts(self.pop_rows(prd='2026'))
        self.assertEqual(f['library_10']['value_en'], '10,921')
        self.assertEqual(S.LIBRARY_POP['en'], '')

    def test_a_decade_missing_half_its_population_gets_no_ratio(self):
        # Drop 15-19세 and nothing else: the teens must lose their ratio rather
        # than quietly divide by the 10-14 half, and every other decade keeps
        # its own. Halving the denominator would print "1 in 31" and look fine.
        half = {c: v for c, v in POP_BANDS.items() if c != '20'}
        f = self.facts(self.pop_rows(half))
        self.assertEqual(f['library_10']['value_en'], '10,921')
        self.assertEqual(f['library_30']['value_en'], '70,339 (1 in 21)')
        self.assertEqual(S.LIBRARY_POP['en'], 'July 2026')   # ratios did go out


# ---------------------------------------------------------------------------
# Card ordering
# ---------------------------------------------------------------------------
class SequenceVeinsKeepTheirOrder(unittest.TestCase):
    def test_year_and_level_veins_are_sequences_not_rankings(self):
        self.assertTrue({'level', 'complaint', 'infant'} <= S.ORDERED_CATS)

    def test_ranking_veins_are_not_in_the_set(self):
        # These are genuinely rankings and must keep the value sort.
        self.assertFalse({'price', 'water', 'daynight', 'library'} & S.ORDERED_CATS)

# ---------------------------------------------------------------------------
# boxoffice: the Seoul cut is the whole vein, and nothing announces its absence
# ---------------------------------------------------------------------------
# Drop wideAreaCd and KOBIS answers with national rows in the identical shape:
# same fields, same ranks, plausible numbers, no error. A card built on those
# would say Seoul and print the country, and every check short of comparing the
# two calls would pass. Hence a test that reads the URL rather than the output.
def _bo_rows(rows):
    return {'boxOfficeResult': {'boxofficeType': '일별 박스오피스',
                                'showRange': '20260822~20260822',
                                'dailyBoxOfficeList': rows}}


def _bo_row(cd, ko, audi, rank):
    return {'rank': str(rank), 'movieCd': cd, 'movieNm': ko,
            'audiCnt': str(audi), 'audiAcc': str(audi * 9),
            'salesAmt': str(audi * 11000), 'scrnCnt': '100', 'showCnt': '300'}


def _bo_info(en):
    return {'movieInfoResult': {'movieInfo': {'movieNmEn': en}}}


FIVE = [_bo_row('1', '오디세이', 132555, 1), _bo_row('2', '스파이더맨', 40901, 2),
        _bo_row('3', '인시디어스', 6438, 3), _bo_row('4', '코난', 6391, 4),
        _bo_row('5', '하츄핑', 4796, 5)]
TITLES = {'movieCd=1': _bo_info('The Odyssey'), 'movieCd=2': _bo_info('Spider-Man'),
          'movieCd=3': _bo_info('Insidious'), 'movieCd=4': _bo_info('Conan'),
          'movieCd=5': _bo_info('Hachupin')}


class BoxOfficeIsSeoulOnly(unittest.TestCase):

    def test_the_seoul_region_is_actually_requested(self):
        """Without this the vein silently posts national figures as Seoul's."""
        with Stub({'searchDailyBoxOfficeList': _bo_rows(FIVE), **TITLES}) as stub:
            S.boxoffice_facts('KEY')
        box = [u for u in stub.calls if 'searchDailyBoxOfficeList' in u]
        self.assertTrue(box, 'the box office was never called')
        for url in box:
            self.assertIn(f'wideAreaCd={S.KOBIS_SEOUL}', url)

    def test_it_walks_back_to_the_newest_day_with_rows(self):
        """A run before KOFIC posts must not date a card on an empty day."""
        state = {'n': 0}

        def rows(url):
            if 'searchMovieInfo' in url:
                return TITLES[[k for k in TITLES if k in url][0]]
            state['n'] += 1
            return _bo_rows([] if state['n'] == 1 else FIVE)

        real = S.http_get_json
        S.http_get_json = rows
        try:
            facts = S.boxoffice_facts('KEY')
        finally:
            S.http_get_json = real
        self.assertTrue(facts)
        self.assertGreaterEqual(state['n'], 2, 'it gave up on the first empty day')

    def test_a_film_without_an_english_title_silences_the_day(self):
        """The English card carries no Hangul and a romanization is a guess, so
        a film KOFIC has no English title for cannot go on the card. Since the
        card is the complete top four, that means no card at all: promoting the
        fifth film would fill the gap and hide it, which is the fault this vein
        was rebuilt to remove. The run must say why, or a vein that quietly
        stops posting looks like one that is simply never chosen."""
        titles = dict(TITLES, **{'movieCd=2': _bo_info('')})
        import io, contextlib
        out = io.StringIO()
        with Stub({'searchDailyBoxOfficeList': _bo_rows(FIVE), **titles}):
            with contextlib.redirect_stdout(out):
                facts = S.boxoffice_facts('KEY')
        self.assertEqual(facts, [])
        self.assertIn('no English title', out.getvalue())
        self.assertIn('스파이더맨', out.getvalue())

    def test_both_titles_are_pinned_as_published(self):
        """A film's Korean title is not a translation of its English one, so
        the selector must never be handed the job of producing it."""
        with Stub({'searchDailyBoxOfficeList': _bo_rows(FIVE), **TITLES}):
            facts = S.boxoffice_facts('KEY')
        f = next(f for f in facts if f['label_en'] == '"The Odyssey"')
        self.assertEqual(f['label_ko'], '"오디세이"')
        self.assertTrue(f['pin'])

    def test_the_card_can_be_dated(self):
        """boxoffice is in DATED_PERIOD_CATS, so compose() expects a period."""
        S.BOXOFFICE_D['en'] = S.BOXOFFICE_D['ko'] = None
        with Stub({'searchDailyBoxOfficeList': _bo_rows(FIVE), **TITLES}):
            S.boxoffice_facts('KEY')
        self.assertTrue(S.BOXOFFICE_D['en'] and S.BOXOFFICE_D['ko'])
        self.assertIn('boxoffice', S.DATED_PERIOD_CATS)

    def test_no_key_means_silence_not_an_error(self):
        self.assertEqual(S.boxoffice_facts(None), [])

    def test_a_short_day_produces_no_card(self):
        """Three films is not this card. The card IS the day's top four, so a
        short set is not a smaller card but a misleading one: a reader takes
        four lines with a hole in them for the ranking itself."""
        with Stub({'searchDailyBoxOfficeList': _bo_rows(FIVE[:3]), **TITLES}):
            self.assertEqual(S.boxoffice_facts('KEY'), [])

    def test_exactly_the_top_four_and_no_pair_facts(self):
        """Sales and tourism offer ten-odd candidates and a pair is a reason to
        choose two. This vein offers only what goes on the card, so a pair
        would be the same films again under another id."""
        with Stub({'searchDailyBoxOfficeList': _bo_rows(FIVE), **TITLES}):
            facts = [f for f in S.boxoffice_facts('KEY') if f['cat'] == 'boxoffice']
        self.assertEqual(len(facts), S.BOXOFFICE_N)
        self.assertTrue(all(f['pair'] is None for f in facts))
        self.assertEqual([f['label_en'] for f in facts],
                         ['"The Odyssey"', '"Spider-Man"', '"Insidious"',
                          '"Conan"'])


class ShoutedKobisTitlesAreFixed(unittest.TestCase):
    """KOFIC's own movieNmEn field is inconsistently cased: "The Odyssey" but
    also "THE END OF OAK STREET" (confirmed live against movieCd 20264557,
    27 Aug 2026), which reached a real card shouting. isupper() catches only
    the genuinely shouted titles and re-cases them, minor words lowercase
    except first and last."""

    def test_a_shouted_title_is_recased(self):
        self.assertEqual(S._fix_shouted_title('THE END OF OAK STREET'),
                         'The End of Oak Street')

    def test_a_properly_cased_title_is_left_alone(self):
        for t in ('The Odyssey', 'Spider-Man: Brand New Day',
                  'The Journey to Gyeongju'):
            self.assertEqual(S._fix_shouted_title(t), t)

    def test_an_internal_hyphen_is_recased_on_both_sides(self):
        self.assertEqual(S._fix_shouted_title('SPIDER-MAN RETURNS'),
                         'Spider-Man Returns')

    def test_first_and_last_word_stay_capitalised_even_if_minor(self):
        self.assertEqual(S._fix_shouted_title('OF MICE AND MEN'),
                         'Of Mice and Men')

    def test_empty_and_non_shouted_strings_pass_through(self):
        self.assertEqual(S._fix_shouted_title(''), '')
        self.assertEqual(S._fix_shouted_title('1987'), '1987')

    def test_the_fix_applies_through_kobis_title_en(self):
        """End to end, not just the helper: this is what actually reaches the
        card, via boxoffice_facts's own call to _kobis_title_en."""
        with Stub({'searchMovieInfo': _bo_info('THE END OF OAK STREET')}):
            self.assertEqual(S._kobis_title_en('KEY', '1'), 'The End of Oak Street')


class BoxOfficeCardIsAlwaysComplete(unittest.TestCase):
    """A selector that returns three films must not produce a three-film card.

    The hole is invisible on the card: four titles in descending order read as
    the ranking whether or not one is missing, which is why this is enforced
    rather than asked for.
    """

    def _pool(self):
        """Only the admissions frame: boxoffice_facts also returns the screens
        lines, and they belong to a different card."""
        with Stub({'searchDailyBoxOfficeList': _bo_rows(FIVE), **TITLES}):
            return [f for f in S.boxoffice_facts('KEY') if f['cat'] == 'boxoffice']

    def test_a_missing_film_is_added_back(self):
        pool = self._pool()
        picks = [{'id': f['id'], 'emoji': '🎬'} for f in pool[:3]]
        out = S.complete_boxoffice(picks, pool)
        self.assertEqual({p['id'] for p in out}, {f['id'] for f in pool})

    def test_a_film_added_back_carries_no_emoji(self):
        """So even_out_emoji strips the rest: a complete card with no emoji
        beats a partial one that looks styled."""
        pool = self._pool()
        picks = [{'id': f['id'], 'emoji': '🎬'} for f in pool[:3]]
        added = [p for p in S.complete_boxoffice(picks, pool)
                 if p['id'] == pool[3]['id']]
        self.assertEqual(added[0]['emoji'], '')

    def test_a_complete_card_is_untouched(self):
        pool = self._pool()
        picks = [{'id': f['id'], 'emoji': ''} for f in pool]
        self.assertEqual(S.complete_boxoffice(picks, pool), picks)

    def test_a_cross_pair_card_is_left_alone(self):
        """One film beside another vein's line is a legitimate cross pair, and
        completing the chart there would wreck the pairing."""
        pool = self._pool() + [S.fact('crowd_x', 'crowd', 'Hongdae', '1', '1')]
        picks = [{'id': pool[0]['id'], 'emoji': ''}, {'id': 'crowd_x', 'emoji': ''}]
        self.assertEqual(S.complete_boxoffice(picks, pool), picks)

class BoxOfficeEmojiAreAllOrNone(unittest.TestCase):
    """Every film carries an emoji or none does.

    The selector is told to tag a line only where an obvious emoji exists,
    which is right on a mixed card and wrong on a card of four films: the
    second live preview came back 🕷 Spider-Man, 👻 Insidious, 🕵️ Conan and a
    bare The Odyssey. Consistency across lines is a rule, not a judgement, so
    it is enforced here rather than asked for in the prompt.
    """

    def _lines(self, emoji, cat='boxoffice'):
        return [{'emoji': e, 'cat': cat} for e in emoji]

    def test_a_partial_set_is_cleared(self):
        lines = self._lines(['', '🕷', '👻', '🕵️'])
        S.even_out_emoji(lines, {'boxoffice'})
        self.assertEqual([l['emoji'] for l in lines], ['', '', '', ''])

    def test_a_complete_set_is_kept(self):
        lines = self._lines(['🎬', '🕷', '👻', '🕵️'])
        S.even_out_emoji(lines, {'boxoffice'})
        self.assertEqual([l['emoji'] for l in lines], ['🎬', '🕷', '👻', '🕵️'])

    def test_other_veins_are_evened_out_too(self):
        """Generalised to every category on 31 Aug 2026: a partial set on a
        spending card is cleared exactly like a partial set of films."""
        lines = self._lines(['☕', '', '📚'], cat='spending')
        S.even_out_emoji(lines, {'spending'})
        self.assertEqual([l['emoji'] for l in lines], ['', '', ''])

    def test_a_cross_pair_card_only_evens_out_its_films(self):
        """A boxoffice line can share a card with another vein on a cross pair,
        and the other vein's emoji are none of this rule's business."""
        lines = [{'emoji': '', 'cat': 'boxoffice'}, {'emoji': '🎬', 'cat': 'boxoffice'},
                 {'emoji': '👥', 'cat': 'crowd'}]
        S.even_out_emoji(lines, {'boxoffice', 'crowd'})
        self.assertEqual([l['emoji'] for l in lines], ['', '', '👥'])

class TextPresentationGlyphsAreRefused(unittest.TestCase):
    """_valid_emoji refuses a bare text-presentation glyph (22 September 2026,
    his call, after the selector put a bare ☎ on the screens card and Chrome
    drew it as a small black telephone from the text font). The same glyph
    with VS16 is the colour emoji and passes. Only the BMP half of the set is
    enforced, because every SMP one was measured to render in colour bare on
    this Mac; refusing 🌧 or 🎟 would strip emoji from cards that are fine.
    """

    def test_a_bare_bmp_text_glyph_is_refused(self):
        for glyph in ('☎', '☀', '✈', '❤', '⬆', '©', '⛹'):
            self.assertEqual(S._valid_emoji(glyph), '', glyph)

    def test_the_same_glyph_with_vs16_passes(self):
        for glyph in ('☎️', '☀️', '✈️', '❤️', '⬆️', '⛹️'):
            self.assertEqual(S._valid_emoji(glyph), glyph, glyph)

    def test_vs16_must_follow_the_glyph_itself(self):
        # A VS16 elsewhere in a ZWJ sequence does not rescue a bare heart.
        self.assertEqual(S._valid_emoji('❤\u200d🔥'), '')
        self.assertEqual(S._valid_emoji('❤️\u200d🔥'), '❤️\u200d🔥')

    def test_smp_text_presentation_glyphs_pass_bare(self):
        """The wxday and KOPIS registries and the selector prompt's own
        examples carry these bare, and they render in colour: refusing them
        would take the emoji off every one of those cards."""
        for glyph in ('🌧', '🌨', '🌤', '🎟', '🕷', '🏛', '🎞'):
            self.assertEqual(S._valid_emoji(glyph), glyph, glyph)

    def test_emoji_presentation_glyphs_are_untouched(self):
        for glyph in ('📞', '⚡', '⚡️', '🔺', '☕', '⛔'):
            self.assertEqual(S._valid_emoji(glyph), glyph, glyph)

    def test_the_set_is_unicodes_not_a_guess(self):
        """207 code points: Unicode 18's Emoji=Yes minus Emoji_Presentation=Yes,
        minus the three ASCII keycap bases. Pinned so a hand edit that drops
        a range is noticed."""
        self.assertEqual(len(S._TEXT_PRESENTATION), 207)
        self.assertIn(0x260E, S._TEXT_PRESENTATION)
        self.assertNotIn(0x1F4DE, S._TEXT_PRESENTATION)
        self.assertNotIn(0x26A1, S._TEXT_PRESENTATION)


def _scr_rows(scrn, cd, ko):
    r = _bo_row(cd, ko, 50000, 1)
    r['scrnCnt'] = str(scrn)
    return _bo_rows([r])


class ScreensFrameComparesLikeWithLike(unittest.TestCase):
    """The screens card sets today's top film against the same date five and
    ten years back. Two things can go wrong silently: the wrong dates, and the
    Seoul filter falling off one of the historical calls, either of which
    yields a plausible card that compares something else.
    """

    def _run(self, stub_extra=None):
        payloads = {'searchDailyBoxOfficeList': _bo_rows(FIVE), **TITLES}
        payloads.update(stub_extra or {})
        with Stub(payloads) as stub:
            facts = S.boxoffice_facts('KEY')
        return facts, stub

    def test_it_asks_for_the_same_date_five_and_ten_years_back(self):
        facts, stub = self._run()
        years = [f['id'].split('_')[-1] for f in facts if f['cat'] == 'boxhist']
        self.assertEqual(len(years), 3)
        newest = int(years[0])
        self.assertEqual([int(y) for y in years], [newest, newest - 5, newest - 10])

    def test_every_historical_call_keeps_the_seoul_filter(self):
        """Without it the older years quietly become national numbers, which
        are three to four times larger and would read as a collapse."""
        _, stub = self._run()
        box = [u for u in stub.calls if 'searchDailyBoxOfficeList' in u]
        self.assertGreaterEqual(len(box), 3)
        for url in box:
            self.assertIn(f'wideAreaCd={S.KOBIS_SEOUL}', url)

    def test_the_lines_are_a_sequence_not_a_ranking(self):
        """Value-sorting would scramble the years the moment a middle one came
        out highest, which is exactly what happened to the complaints card."""
        self.assertIn('boxhist', S.ORDERED_CATS)

    def test_the_label_carries_the_title_and_the_year(self):
        facts, _ = self._run()
        hist = [f for f in facts if f['cat'] == 'boxhist']
        for f in hist:
            # Year first, colon, then the title: the renderer bolds a leading
            # "YYYY:" and that only fires if the label is built this way.
            self.assertRegex(f['label_en'], r'^(19|20)\d\d: .')
            self.assertRegex(f['label_ko'], r'^(19|20)\d\d: .')
            self.assertTrue(f['pin'])

    def test_the_renderer_bolds_a_leading_year(self):
        import seoul_index_card as C
        row = C._row_html({'emoji': '', 'label': '2026: The Odyssey', 'value': '382'})
        self.assertIn('<b>2026:</b>', row)
        plain = C._row_html({'emoji': '', 'label': 'The Odyssey', 'value': '382'})
        self.assertNotIn('<b>', plain)

    def test_two_years_is_not_a_card(self):
        """A year that returns nothing drops out, and two lines is a
        comparison rather than a card."""
        state = {'n': 0}

        def get(url):
            if 'searchMovieInfo' in url:
                return TITLES[[k for k in TITLES if k in url][0]]
            state['n'] += 1
            return _bo_rows(FIVE) if state['n'] <= 2 else _bo_rows([])

        real = S.http_get_json
        S.http_get_json = get
        try:
            facts = S.boxoffice_facts('KEY')
        finally:
            S.http_get_json = real
        self.assertEqual([f for f in facts if f['cat'] == 'boxhist'], [])
        self.assertTrue([f for f in facts if f['cat'] == 'boxoffice'],
                        'the admissions frame should survive on its own')

    def test_a_leap_day_falls_back_to_the_28th(self):
        """29 Feb 2028 has no counterpart in 2023, and replace() would raise."""
        import datetime
        leap = datetime.date(2028, 2, 29)
        self.assertEqual(S._same_date(leap, 5), datetime.date(2023, 2, 28))
        self.assertEqual(S._same_date(datetime.date(2026, 8, 22), 10),
                         datetime.date(2016, 8, 22))

    def test_the_years_compared_are_inside_the_reliable_era(self):
        """⚠️ The ticketing network covered about half of screens in 2005 and
        86% in 2006, so a twenty-year comparison would measure how many cinemas
        reported rather than how many screens ran the film. Both offsets must
        stay small enough to keep every year at ≥98% coverage, i.e. 2008 on.
        """
        self.assertEqual(S.SCREENS_YEARS, (5, 10))
        self.assertLessEqual(max(S.SCREENS_YEARS), 17)

class ScreensCardCreditRidesTheFootnote(unittest.TestCase):
    """The boxhist card is the one card whose credit rides the card itself
    rather than a threaded source reply, and since 22 September 2026 it rides
    the FOOTNOTE, his call: "On cards like this, the source should be in the
    footnote." Until then it flew as the red masthead (from 28 August 2026),
    over a footnote reading "Screens showing each year's most-watched film",
    which repeats the title the selector is required to write, so that line
    went at the same time ("it repeats the title").

    The alt text is built from the same pieces as the card, so it is what
    these tests read: the credit must appear exactly once, at the end, and
    the masthead must be empty, as on any other card with no single period.
    """

    def card(self):
        with Stub({'searchDailyBoxOfficeList': _bo_rows(FIVE), **TITLES}):
            facts = S.boxoffice_facts('KEY')
        hist = [f for f in facts if f['cat'] == 'boxhist']
        self.assertEqual(len(hist), 3, 'the fixture should give three years')
        sel = {'opener_en': 'Screens for Seoul’s most-watched film, same date',
               'opener_ko': '서울에서 가장 많이 본 영화의 상영관 수, 같은 날짜',
               'opener_emoji': '🎬',
               'picks': [{'id': f['id'], 'emoji': ''} for f in hist]}
        return S.compose(sel, hist)

    def test_the_credit_is_the_footnote_and_the_date_is_the_second_line(self):
        # The date joined the second line on 3 November 2026, his rule that a
        # card's date sits under the title. "each year", never a weekday: the
        # rows are three different years.
        c = self.card()
        self.assertTrue(c['credit_on_card'])
        self.assertEqual(c['note_en'], c['src_en'])
        self.assertEqual(c['note_ko'], c['src_ko'])
        self.assertTrue(c['src_en'].startswith('Source: kobis.or.kr'))
        self.assertEqual(c['dateline_en'], f'{S.BOXOFFICE_D["en"]}, each year')
        self.assertEqual(c['dateline_ko'], f'해마다 {S.BOXOFFICE_D["ko"]}')
        for w in S.WEEKDAY_NAMES_EN:
            self.assertNotIn(w, c['dateline_en'])
        self.assertNotIn('요일', c['dateline_ko'])

    def test_the_opener_is_fixed_and_says_screens(self):
        op_en, op_ko = S.FIXED_OPENERS['boxhist']
        self.assertIn('screens', op_en)
        self.assertIn('Seoul', op_en)
        self.assertIn('스크린', op_ko)

    def test_the_credit_reaches_the_alt_exactly_once_and_last(self):
        c = self.card()
        for body, src in ((c['en_body'], c['src_en']), (c['ko_body'], c['src_ko'])):
            self.assertEqual(body.count(src), 1, body)
            self.assertTrue(body.endswith(src), body)
            # Never a bare trailing line where the dropped source tail was.
            self.assertFalse(body.endswith('\n'))

    def test_the_line_that_repeated_the_title_is_gone(self):
        c = self.card()
        self.assertNotIn('Screens showing', c['note_en'])
        self.assertNotIn('Screens showing', c['en_body'])
        self.assertNotIn('관객수 1위 영화의 상영 스크린 수', c['ko_body'])

    def test_the_rendered_card_reads_the_same_way(self):
        """_card_payload is what render_pair draws from: footnote carries the
        credit, dateline slot is empty."""
        c = self.card()
        _, _, note, dl = S._card_payload(c, 'en')
        self.assertEqual(note, c['src_en'])
        self.assertEqual(dl, c['dateline_en'])


class AirportMonthRidesTheMasthead(unittest.TestCase):
    """The month a Gimpo card covers belongs on the masthead when the card is one
    month, and on every row when it is two.

    The card of 27 August 2026 got this backwards: three rows each ending
    "July 2026" and no dateline at all, where the property card the same week
    flew "June 2026" in red under its title. But the fix cannot simply move the
    month, because the twenty-year frame puts July 2026 beside July 2006 and
    there the month IS the discriminator — a masthead over that card would be a
    claim about a line it does not cover.

    End to end through kac_facts and the real compose(), because the rule spans
    both: the harvester writes the labels and compose decides what lifts, and a
    unit test of either half alone passes while the card still reads wrong.
    """

    NOW_PAX, DOM, INTL, FLIGHTS, THEN_PAX = 1856656, 1412573, 444083, 10434, 733168

    def facts(self):
        import subprocess as real_subprocess
        from datetime import datetime

        today = datetime.now(S.SEOUL_TZ).date()
        prev = (today.replace(day=1) - timedelta(days=1))
        self.y, self.m = prev.year, prev.month

        def run(cmd, **kw):
            url = cmd[-1]
            ym = re.search(r'startDePd=(\d{6})', url).group(1)
            route = re.search(r'routeBe=(\d)', url)
            year = int(ym[:4])
            if year == self.y:
                pax = (self.DOM if route and route.group(1) == '0'
                       else self.INTL if route else self.NOW_PAX)
            else:
                pax = self.THEN_PAX
            xml = ('<response><body><items><item>'
                   '<Airport>김포</Airport>'
                   f'<subpassenger>{pax}</subpassenger>'
                   f'<Arrpassenger>{pax // 2}</Arrpassenger>'
                   f'<Deppassenger>{pax - pax // 2}</Deppassenger>'
                   f'<Subflgt>{self.FLIGHTS}</Subflgt>'
                   '</item></items></body></response>')
            return types.SimpleNamespace(stdout=xml, returncode=0)

        S.subprocess.run = run
        try:
            facts = S.kac_facts('KEY')
        finally:
            S.subprocess.run = real_subprocess.run
        self.assertTrue(facts, 'the airport vein returned nothing')
        return {f['id']: f for f in facts}

    def card(self, ids):
        by_id = self.facts()
        pool = [by_id[i] for i in ids]
        sel = {'opener_en': 'Through Gimpo airport', 'opener_ko': '김포공항에서',
               'opener_emoji': '✈️', 'picks': [{'id': i} for i in ids]}
        return S.compose(sel, pool)

    def test_one_month_lifts_to_the_dateline_and_leaves_the_rows_bare(self):
        c = self.card(['kac_dom', 'kac_intl', 'kac_flights_now'])
        self.assertEqual(c['dateline_en'], f'{S.MONTHS_EN[self.m - 1]} {self.y}')
        self.assertEqual(c['dateline_ko'], f'{self.y}년 {self.m}월')
        self.assertEqual([l['label_en'] for l in c['lines']],
                         ['Domestic passengers', 'International passengers',
                          'Flights in and out'])
        # Both languages, or a card is stripped in one and repeating itself in
        # the other — and only the English reader would ever see the difference.
        for l in c['lines']:
            self.assertNotIn(str(self.y), l['label_en'])
            self.assertNotIn(str(self.y), l['label_ko'])
        # The masthead is the ONLY place the month appears: not the footnote too.
        self.assertNotIn(str(self.y), c['note_en'])
        self.assertNotIn(str(self.y), c['note_ko'])
        # The alt text carries it as its own line, so a screen-reader user is
        # told the month exactly once, as a sighted reader is.
        self.assertIn(f'\n{c["dateline_en"]}\n', c['en_body'])

    def test_two_months_lift_nothing_and_every_row_keeps_its_own(self):
        c = self.card(['kac_pax_now', 'kac_pax_then', 'kac_flights_now'])
        self.assertEqual(c['dateline_en'], '')
        self.assertEqual(c['dateline_ko'], '')
        then = self.y - S.KAC_YEARS_BACK
        self.assertEqual(
            [l['label_en'] for l in c['lines']],
            [f'Passengers through Gimpo International Airport, {S.MONTHS_EN[self.m - 1]} {self.y}',
             f'Passengers through Gimpo International Airport, {S.MONTHS_EN[self.m - 1]} {then}',
             f'Flights in and out, {S.MONTHS_EN[self.m - 1]} {self.y}'])
        self.assertEqual(
            [l['label_ko'] for l in c['lines']],
            # Bare 이용객: this card's Korean opener (김포공항에서) names the
            # airport, though its English one does not spell it out in full.
            [f'이용객, {self.y}년 {self.m}월',
             f'이용객, {then}년 {self.m}월',
             f'운항 편수, {self.y}년 {self.m}월'])

    def test_the_airport_is_not_named_twice_under_an_opener_naming_it(self):
        ids = ['kac_pax_now', 'kac_pax_then', 'kac_flights_now']
        by_id = self.facts()
        sel = {'opener_en': 'Through Gimpo International Airport',
               'opener_ko': '김포공항에서', 'opener_emoji': '✈️',
               'picks': [{'id': i} for i in ids]}
        c = S.compose(sel, [by_id[i] for i in ids])
        mon, then = S.MONTHS_EN[self.m - 1], self.y - S.KAC_YEARS_BACK
        self.assertEqual([l['label_en'] for l in c['lines']],
                         [f'Passengers, {mon} {self.y}', f'Passengers, {mon} {then}',
                          f'Flights in and out, {mon} {self.y}'])
        self.assertEqual([l['label_ko'] for l in c['lines']],
                         [f'이용객, {self.y}년 {self.m}월', f'이용객, {then}년 {self.m}월',
                          f'운항 편수, {self.y}년 {self.m}월'])


class MastheadCheckIsNotVeinSpecific(unittest.TestCase):
    """check_masthead asks the finished card whether a date is on every row and
    nowhere above them.

    The airport vein was fixed where it lives, but the SHAPE is not
    vein-specific: the next vein to bake a month into a label would repeat it in
    silence, because that is not a card that looks broken. It renders perfectly
    and merely says the same four words three times.

    ⚠️ The false-negative tests matter as much as the positive one. Four veins
    here deliberately keep a date OFF the masthead — the weather season span,
    the books window, the OECD vintage, the library-ratio population month —
    each commented with its reason, so a check that argued for lifting every
    shared clause would fight four decisions made on purpose. This one reports
    and repairs nothing.
    """

    def lines(self, *labels_en, ko=None):
        ko = ko or [''] * len(labels_en)
        return [{'label_en': e, 'label_ko': k} for e, k in zip(labels_en, ko)]

    def check(self, lines, dl_en='', dl_ko='', grouped=False):
        return S.check_masthead(lines, dl_en, dl_ko, grouped, log=lambda m: None)

    def test_the_card_that_shipped_is_found(self):
        found = self.check(self.lines('Domestic passengers, July 2026',
                                      'International passengers, July 2026',
                                      'Flights in and out, July 2026'))
        self.assertEqual([f['lang'] for f in found], ['en'])
        self.assertEqual(found[0]['tail'], 'July 2026')

    def test_a_lifted_dateline_is_clean(self):
        # Not merely because the labels were stripped: a card that HAS a
        # masthead is short-circuited before the labels are looked at, since
        # whatever they say the date is already above them.
        self.assertEqual(
            self.check(self.lines('Domestic passengers', 'International passengers',
                                  'Flights in and out'), dl_en='July 2026'), [])

    def test_a_grouped_card_is_clean(self):
        # A live+dated cross pair carries its date on a group subhead and
        # correctly flies no masthead. Judging it would raise a finding on the
        # layout working.
        self.assertEqual(
            self.check(self.lines('Domestic passengers, July 2026',
                                  'International passengers, July 2026'),
                       grouped=True), [])

    def test_a_date_per_row_is_a_discriminator(self):
        # The twenty-year frame: a masthead over it would be a claim about a
        # line it does not cover.
        self.assertEqual(
            self.check(self.lines('Passengers through Gimpo International Airport, July 2026',
                                  'Passengers through Gimpo International Airport, July 2006',
                                  'Flights in and out, July 2026')), [])

    def test_one_undated_row_means_no_masthead_was_possible(self):
        self.assertEqual(
            self.check(self.lines('Domestic passengers, July 2026',
                                  'International passengers, July 2026',
                                  'Flights in and out')), [])

    def test_a_year_that_leads_a_label_is_left_alone(self):
        # boxhist writes "2026: The Odyssey". The year is the row's whole point.
        self.assertEqual(
            self.check(self.lines('2026: The Odyssey', '2021: Escape from Mogadishu',
                                  '2016: Train to Busan')), [])

    def test_the_pattern_itself_refuses_a_leading_year(self):
        # ⚠️ Pinned at the REGEX, because no card can pin it: the boxhist rows
        # above are three different years, so they fail the shared-tail test for
        # a reason that has nothing to do with the anchor, and a mutation
        # removing it passes the whole class. This is the only place the anchor
        # is decidable, and an untested guard is a guard that quietly leaves.
        self.assertIsNone(S._TRAILING_YEAR.search('2026: The Odyssey'))
        self.assertIsNone(S._TRAILING_YEAR.search('Summer 2026'))
        self.assertEqual(
            S._TRAILING_YEAR.search('Domestic passengers, July 2026').group(1),
            'July 2026')
        # The date must TRAIL. A year mid-label is the label's own business.
        self.assertIsNone(
            S._TRAILING_YEAR.search('Passengers, July 2026, both terminals'))

    def test_each_language_is_judged_alone(self):
        # ⚠️ Python writes the English and the selector writes some of the
        # Korean, so a card can be tidy in one and repeating itself in the
        # other. A both-languages test would pass this card.
        found = self.check(self.lines(
            'Domestic passengers', 'International passengers', 'Flights in and out',
            ko=['국내선 이용객, 2026년 7월', '국제선 이용객, 2026년 7월',
                '운항 편수, 2026년 7월']))
        self.assertEqual([f['lang'] for f in found], ['ko'])

    def test_a_bare_period_row_is_not_a_repeated_date(self):
        # The weather then-and-now layout draws the metric as a subhead and the
        # PERIODS as the rows. They are bare and they differ, so nothing here
        # could match — but if the regex ever lost its comma anchor it would
        # flag every then-and-now card the account has ever posted.
        self.assertEqual(self.check(self.lines('Summer 2026', 'Summer 1976')), [])

    def test_the_published_history_is_clean_but_for_the_one_card(self):
        # ⚠️ Measured, not asserted from taste: every card the account has
        # posted, replayed through the check under the WORST assumption (that
        # none of them flew a dateline, which is the loudest this can be). One
        # hit, and it is the Gimpo card. A second hit here means either a new
        # fault or a check that has started crying wolf, and both want reading.
        log = Path(__file__).resolve().parent / 'card_history.jsonl'
        if not log.exists():                 # a fresh checkout has no history
            self.skipTest('no card_history.jsonl in this checkout')
        hits = []
        for ln in log.read_text(encoding='utf-8').splitlines():
            if not ln.strip():
                continue
            rec = json.loads(ln)
            rows = [{'label_en': x.get('label', ''), 'label_ko': ''}
                    for x in rec.get('lines', [])]
            if self.check(rows):
                hits.append(rec.get('url') or rec.get('at'))
        self.assertEqual(
            len(hits), 1,
            f'expected only the Gimpo card of 27 August 2026; got {hits}')


class IncheonCardLabels(unittest.TestCase):
    """iiac_facts(): Incheon's totals from KOSIS (both directions, every
    flight), the same month a year earlier beside them, and the busiest origin
    country from the IIAC feed, which is scheduled ARRIVALS only (found
    6 October 2026, when the card had been posting arrivals as the airport's
    whole traffic)."""

    KOSIS = {'202608': (7072244, 38624), '202508': (6595805, 37553),
             '202607': (6564738, 37221)}

    def facts(self, iiac_rows=None, iiac_ym='202608', kosis=None):
        import subprocess as real_subprocess
        kosis = self.KOSIS if kosis is None else kosis

        def run(cmd, **kw):
            url = cmd[-1]
            if 'kosis.kr' in url:
                out = []
                for ym, (pax, fl) in kosis.items():
                    out.append({'PRD_DE': ym, 'ITM_ID': 'T002', 'DT': str(pax)})
                    out.append({'PRD_DE': ym, 'ITM_ID': 'T001', 'DT': str(fl)})
                return types.SimpleNamespace(stdout=json.dumps(out), returncode=0)
            items = [dict(r, paxCode=r.get('paxCode', '여객'), yearMonth=iiac_ym,
                          regularCode=r.get('regularCode', '정기'),
                          departuresOrArrivals=r.get('departuresOrArrivals', '도착'))
                     for r in (iiac_rows or [])]
            body = json.dumps({'response': {'body': {'items': items}}})
            return types.SimpleNamespace(stdout=body, returncode=0)

        S.subprocess.run = run
        try:
            facts = S.iiac_facts('KEY', 'KOSISKEY')
        finally:
            S.subprocess.run = real_subprocess.run
        return {f['id']: f for f in facts}

    def test_totals_are_kosis_both_directions_with_the_year_before(self):
        by_id = self.facts()
        self.assertEqual(by_id['icn_pax_now']['value_en'], '7,072,244')
        # (7,072,244 - 6,595,805) / 6,595,805 = 7.22 percent
        self.assertEqual(by_id['icn_pax_change']['value_en'], '+7.2%')
        self.assertEqual(by_id['icn_pax_change']['label_en'],
                         'Change from a year earlier, August 2026')
        self.assertEqual(by_id['icn_flights_now']['value_en'], '38,624')

    def test_a_fall_carries_a_real_minus_sign(self):
        by_id = self.facts(kosis={'202608': (90, 1), '202508': (100, 1)})
        self.assertEqual(by_id['icn_pax_change']['value_en'], '−10.0%')

    def test_no_year_earlier_month_means_no_card(self):
        self.assertEqual(self.facts(kosis={'202608': (1, 1)}), {})

    def test_no_kosis_key_means_no_card(self):
        self.assertEqual(S.iiac_facts('KEY', None), [])

    def test_the_country_line_counts_arrivals_and_says_so(self):
        by_id = self.facts([
            {'nationName': '일본', 'totalEff': '100', 'flightCount': '5'},
            {'nationName': '일본', 'totalEff': '50', 'flightCount': '3',
             'departuresOrArrivals': '출발'},
            {'nationName': '중국', 'totalEff': '120', 'flightCount': '4',
             'departuresOrArrivals': '출발'},
            {'nationName': '중국', 'totalEff': '80', 'flightCount': '4'},
        ])
        top = by_id['iiac_top_country']
        self.assertEqual(top['label_en'], 'Scheduled arrivals from Japan, August 2026')
        self.assertEqual(top['label_ko'], '일본발 정기편 도착 여객, 2026년 8월')
        self.assertEqual(top['value_en'], '100')

    def test_the_country_line_counts_every_passenger_on_scheduled_flights(self):
        by_id = self.facts([
            {'nationName': '일본', 'totalEff': '100', 'totalNff': '5', 'totalTrf': '20',
             'flightCount': '5'},
            {'nationName': '일본', 'totalEff': '900', 'flightCount': '9', 'regularCode': '부정기'},
            {'nationName': '중국', 'totalEff': '110', 'flightCount': '4'}])
        top = by_id['iiac_top_country']
        self.assertEqual(top['label_en'], 'Scheduled arrivals from Japan, August 2026')
        self.assertEqual(top['value_en'], '125')

    def test_a_country_line_from_another_month_is_dropped(self):
        by_id = self.facts([{'nationName': '일본', 'totalEff': '100', 'flightCount': '5'}],
                           iiac_ym='202607')
        self.assertNotIn('iiac_top_country', by_id)

    def test_an_unmapped_country_falls_back_to_korean_and_warns(self):
        with unittest.mock.patch('builtins.print') as p:
            by_id = self.facts([{'nationName': '네팔', 'totalEff': '9', 'flightCount': '1'}])
        self.assertEqual(by_id['iiac_top_country']['label_en'],
                         'Scheduled arrivals from 네팔, August 2026')
        self.assertTrue(any('네팔' in str(c) for c in p.call_args_list))

    def card(self, ids, opener_en='Through Incheon International Airport',
             opener_ko='인천공항에서'):
        by_id = self.facts([{'nationName': '일본', 'totalEff': '100', 'flightCount': '5'}])
        sel = {'opener_en': opener_en, 'opener_ko': opener_ko, 'opener_emoji': '✈️',
               'picks': [{'id': i} for i in ids]}
        return S.compose(sel, [by_id[i] for i in ids])

    def test_one_month_lifts_to_the_dateline_and_the_airport_is_named_once(self):
        c = self.card(list(S.FIXED_CARDS['incheon'][0]))
        self.assertEqual(c['dateline_en'], 'August 2026')
        self.assertEqual([l['label_en'] for l in c['lines']],
                         ['Passengers', 'Change from a year earlier',
                          'Scheduled arrivals from Japan', 'Flights in and out'])
        self.assertEqual([l['label_ko'] for l in c['lines']],
                         ['이용객', '전년 같은 달 대비', '일본발 정기편 도착 여객', '운항 편수'])
        self.assertIn('Korea Airports Corporation', c['en_body'])
        self.assertIn('Incheon International Airport Corporation', c['en_body'])

    def test_a_card_without_the_country_line_credits_only_kosis_publisher(self):
        c = self.card(['icn_pax_now', 'icn_pax_change', 'icn_flights_now'])
        self.assertIn('Korea Airports Corporation', c['en_body'])
        self.assertNotIn('Incheon International Airport Corporation', c['en_body'])
        self.assertNotIn('airport.kr', c['en_body'].replace('airport.co.kr', ''))


class CultureCardLabels(unittest.TestCase):
    """A museum card's own opener already says "A year at Seoul's museums"
    (서울 박물관의 1년), so a per-line "A year's visitors to..." (연간 관람객)
    repeated the year a third time — caught on the 28 Aug 2026 card
    (3mu3yywrhdj2x). Same fix in both languages, and 'culture' also became
    subject to even_out_emoji the same day: the card mixes visitor totals
    and facility counts, so an obvious emoji exists for some lines and not
    others, which is the "three of four" look that rule exists to prevent.
    Generalised from a 3-category allowlist to every category on 31 Aug
    2026, so this is now no different from any other vein — see
    BoxOfficeEmojiAreAllOrNone.test_other_veins_are_evened_out_too.
    """

    def facts(self):
        import subprocess as real_subprocess

        def run(cmd, **kw):
            url = cmd[-1]
            if 'clifMsmv1' in url:
                rows = [{'sggCd': '11110', 'crtrYr': '2023',
                         'msmNm': '국립중앙박물관', 'fyerVwngNope': '4180285'}]
            elif 'clifArglv1' in url:
                rows = [{'sggCd': '11110', 'arglNm': '서울시립미술관',
                         'fyerVwngNope': '2096952'}]
            else:
                rows = []
            body = json.dumps({'response': {'body': {'data': rows}}})
            return types.SimpleNamespace(stdout=body, returncode=0)

        S.subprocess.run = run
        try:
            facts = S.culture_facts('KEY')
        finally:
            S.subprocess.run = real_subprocess.run
        self.assertTrue(facts, 'the culture vein returned nothing')
        return {f['id']: f for f in facts}

    def test_no_redundant_a_years_prefix(self):
        top = self.facts()['culture_top_msm']
        self.assertEqual(top['label_en'], 'Visitors to the National Museum of Korea')
        self.assertNotIn('year', top['label_en'].lower())
        self.assertEqual(top['label_ko'], '국립중앙박물관 관람객')
        self.assertNotIn('연간', top['label_ko'])

    def test_culture_is_emoji_all_or_none(self):
        lines = [{'emoji': '🏛', 'cat': 'culture'}, {'emoji': '', 'cat': 'culture'}]
        S.even_out_emoji(lines, {'culture'})
        self.assertEqual([l['emoji'] for l in lines], ['', ''])


class NothingFilesFromATestRun(unittest.TestCase):
    """⚠️ THE TEST SUITE MUST NOT WRITE TO THE ESTATE'S SHARED LOG, and for two
    months it did.

    Every `_observe_*` here refused a `--dry-run` and still filed from a test,
    because DRY_RUN reads `sys.argv` and a test process's argv says nothing
    about --dry-run. Measured 27 August 2026: 148 `seoul-index-korean` findings
    in memory/observations.jsonl, six per suite run, every one of them a
    synthetic label from a fixture — and the Sunday estate-review reads that key
    as one fault recurring for weeks. The check whose job is to keep that log
    honest was the thing filling it with noise.

    Pinned here rather than left to each author's memory, because it is exactly
    the kind of rule the next test file forgets.
    """

    def state(self, name, dry, observe):
        old = (S.__name__, S.DRY_RUN, S.OBSERVE)
        S.__dict__['__name__'], S.DRY_RUN, S.OBSERVE = name, dry, observe
        try:
            return S.reporting()
        finally:
            S.__dict__['__name__'], S.DRY_RUN, S.OBSERVE = old

    def test_an_imported_module_never_reports(self):
        # This is the case that was broken, and it is how the suite sees it.
        self.assertFalse(self.state('seoul_index_post', False, S.OBSERVE))

    def test_a_dry_run_never_reports(self):
        self.assertFalse(self.state('__main__', True, S.OBSERVE))

    def test_a_missing_observe_never_reports(self):
        self.assertFalse(self.state('__main__', False, Path('/nonexistent')))

    def test_a_real_run_does_report(self):
        # ⚠️ The positive case matters as much: a guard that refuses everything
        # silences the checks it is protecting, and a log nobody writes to reads
        # exactly like an estate with nothing wrong in it.
        if not S.OBSERVE.exists():
            self.skipTest('observe.py not installed in this checkout')
        self.assertTrue(self.state('__main__', False, S.OBSERVE))

    def test_this_module_is_actually_imported_right_now(self):
        # Belt: if the suite ever ran the bot as __main__, every test above
        # would still pass while the real log filled up again.
        self.assertNotEqual(S.__name__, '__main__')


class OpenersAreNotCutMidPhrase(unittest.TestCase):
    """A hard slice at the cap shipped "…film, the same :" to a live render.

    This is not a box office bug: every vein's opener went through it, and a
    truncated opener reads as a broken bot rather than as a terse one.
    """

    def test_a_long_opener_keeps_whole_words(self):
        long = 'Screens for Seoul’s most-watched film, the same date every year'
        out = S.clean_opener(long, 'fallback')
        self.assertLessEqual(len(out), S.OPENER_MAX)
        self.assertTrue(long.startswith(out), 'the trim must be a prefix')
        self.assertFalse(out.endswith(' '))
        self.assertTrue(out.split()[-1] in long.split(),
                        f'{out!r} ends mid-word')

    def test_no_dangling_punctuation(self):
        out = S.clean_opener('Screens for Seoul’s most-watched film, the same date', 'x')
        self.assertFalse(out.rstrip().endswith((',', ':', ';', '·', '-')))

    def test_a_short_opener_is_untouched(self):
        for s in ('Cinema admissions in Seoul', 'Seoul by the numbers'):
            self.assertEqual(S.clean_opener(s, 'x'), s)

    def test_an_empty_opener_falls_back(self):
        self.assertEqual(S.clean_opener('   ', 'Seoul by the numbers'),
                         'Seoul by the numbers')


class BusRoutesVein(unittest.TestCase):
    """Added 9 Sep 2026; rebuilt 10 Sep 2026 on BOARDINGS PER STOP SERVED,
    from the history file, at the user's direction, after 63 days showed
    the raw ranking fixed at both ends (143, the longest route, busiest
    every day; 1226 quietest every day). These tests cover what would ship
    the ranking wrong rather than not at all: a route split across two
    RTE_IDs double-counted or halved, a Hangul route number or a tailored/
    night/express route reaching the ranking, a short shuttle leading on
    two stops, and the fourth line drifting off the card's one unit.
    """

    SUB_ROWS = [{'SBWY_STNS_NM': '홍대입구', 'GTON_TNOPE': '71953'},
                {'SBWY_STNS_NM': '임진강', 'GTON_TNOPE': '57'}]

    @staticmethod
    def _rows(no, rte_id, per_stop, stops, first=0):
        # Stop ids are distinct per (route, index) — `first` offsets them so a
        # second direction gets its own stops rather than re-serving the same.
        return [{'RTE_ID': rte_id, 'RTE_NO': no, 'RTE_NM': f'{no}번(A~B)',
                 'STOPS_ID': f'{no}-{first + i}', 'GTON_TNOPE': per_stop} for i in range(stops)]

    # Four rankable routes: 100 at 30 a stop (300 over 10), 1129 at 25 (split
    # across two RTE_IDs, 5 stops each — the real verified split is N13, one
    # RTE_ID per direction; night routes left the ranking, so the split is
    # carried on a branch number, the grouping being by RTE_NO regardless),
    # 272 at 9 (108 over 12) and 7719 at 1 (10 over 10).
    FIVE_ROUTES = (_rows.__func__('100', '11110001', 30, 10) + _rows.__func__('1129', '11110363', 25, 5)
                   + _rows.__func__('1129', '11110364', 25, 5, first=5) + _rows.__func__('272', '2', 9, 12)
                   + _rows.__func__('7719', '3', 1, 10))

    def setUp(self):
        # transport_facts() records the stubbed day into the history and the
        # card is built from it, so every test needs a fresh, empty history.
        S.BUS_HISTORY = _Path(_tempfile.mkdtemp()) / 'bus_route_history.json'

    def _facts(self, bus_rows, state=None):
        with Stub({'CardSubwayStatsNew': ok('CardSubwayStatsNew', self.SUB_ROWS),
                   'CardBusStatisticsServiceNew': ok('CardBusStatisticsServiceNew', bus_rows)}):
            return S.transport_facts('unused-key', state if state is not None else {})

    def by_id(self, facts, fid):
        return next((f for f in facts if f['id'] == fid), None)

    def test_a_route_split_across_two_directions_sums_not_doubles(self):
        facts = self._facts(self.FIVE_ROUTES)
        second = self.by_id(facts, 'bus_second_route')
        self.assertIsNotNone(second, 'busroutes withheld')
        # 250 boardings over 10 stops across both RTE_IDs: 25 a stop.
        self.assertEqual(second['label_en'], '2nd-busiest: 1129')
        self.assertEqual(second['value_en'], '25')
        self.assertEqual(second['cat'], 'busroutes'); self.assertTrue(second['pin'])

    def _day_feeds(self, no_bus_on):
        """Stub whose bus feed has nothing for the `no_bus_on` newest days."""
        today = datetime.now(S.SEOUL_TZ).date()
        missing = {(today - timedelta(days=2 + i)).strftime('%Y%m%d') for i in range(no_bus_on)}
        stub = Stub({'CardSubwayStatsNew': ok('CardSubwayStatsNew', self.SUB_ROWS),
                     'CardBusStatisticsServiceNew': ok('CardBusStatisticsServiceNew', self.FIVE_ROUTES)})
        get = stub._get
        stub._get = lambda url: (
            {'RESULT': {'CODE': 'INFO-200'}}
            if 'CardBusStatisticsServiceNew' in url and url.rsplit('/', 1)[1] in missing else get(url))
        return stub, (today - timedelta(days=2 + no_bus_on)).strftime('%Y%m%d')

    def test_a_day_whose_buses_are_not_out_yet_falls_back_to_the_day_before(self):
        # 22 December 2026: 19 December had subway rows and no bus rows, and
        # the 20:30 run died on a KeyError.
        stub, want = self._day_feeds(1)
        state = {}
        with stub:
            facts = S.transport_facts('unused-key', state)
        self.assertEqual(state['transport_cache']['date'], want)
        self.assertIsNotNone(self.by_id(facts, 'bus_total'))

    def test_no_bus_day_in_reach_withholds_the_vein(self):
        stub, _ = self._day_feeds(8)
        with stub:
            self.assertEqual(S.transport_facts('unused-key', {}), [])

    def test_bus_rows_gone_after_the_day_was_chosen_fail_the_check_not_the_run(self):
        with unittest.mock.patch.object(S, '_latest_daily', return_value=('20261219', 2)), \
                unittest.mock.patch.object(S, 'require', side_effect=lambda c, m: None if c or 'no bus rows' not in m
                                           else (_ for _ in ()).throw(S.SourceCheckFailed(m))), \
                Stub({'CardSubwayStatsNew': ok('CardSubwayStatsNew', self.SUB_ROWS),
                      'CardBusStatisticsServiceNew': {'RESULT': {'CODE': 'INFO-200'}}}), \
                unittest.mock.patch('builtins.print'):
            self.assertEqual(S.guarded(S.transport_facts, 'unused-key', {}), [])

    def test_ranked_by_boardings_per_stop_with_the_average_as_fourth_line(self):
        facts = self._facts(self.FIVE_ROUTES)
        top = self.by_id(facts, 'bus_busiest_route')
        self.assertEqual(top['label_en'], 'Busiest: 100')
        self.assertEqual(top['value_en'], '30')
        self.assertEqual(top['label_ko'], '가장 붐빔: 100번')
        # The stop counts ride the footnote, and the measure the dateline
        # (his layout, 11 September 2026).
        info = S.RANKED_CARD_INFO['busroutes']
        self.assertTrue(info['dateline_en'].startswith('Boardings per stop served on '), info['dateline_en'])
        self.assertIn('Number of stops: Route 100 (10), 1129 (10), 7719 (10).', info['note_en'])
        self.assertTrue(info['note_en'].startswith('Trunk and branch routes with 10 or more stops. '))
        # Last sentence of the footnote, after the stop counts and any streak.
        self.assertTrue(info['note_en'].endswith(f"{info['day_en']} is the latest date for which data is available."))
        self.assertTrue(info['note_ko'].endswith(f"{info['day_ko']}은 데이터가 공개된 가장 최근 날짜."))
        quiet = self.by_id(facts, 'bus_quietest_route')
        self.assertEqual(quiet['label_en'], 'Quietest: 7719')
        self.assertEqual(quiet['value_en'], '1')
        avg = self.by_id(facts, 'bus_route_total')
        self.assertEqual(avg['label_en'], 'Average per stop, all routes')
        self.assertEqual(avg['value_en'], '16')      # 668 boardings over 42 stops
        info = S.RANKED_CARD_INFO['busroutes']
        self.assertTrue(info['note_en'].startswith('Trunk and branch routes with 10 or more stops.'))
        self.assertEqual([no for _, _, no in info['map_routes']], ['100', '1129', '7719'])

    def test_hangul_tailored_night_and_express_routes_never_rank(self):
        # Each would lead (or trail) if counted: village bus and rush variant
        # at 1,000 a stop, 8641 and N13 at 500, 9401 at 400, all on 12 stops.
        rows = self.FIVE_ROUTES
        for no, per in (('마포01', 1000), ('8442퇴근', 1000), ('8641', 500), ('N13', 500), ('9401', 400)):
            rows = rows + self._rows(no, no, per, 12)
        facts = self._facts(rows)
        self.assertEqual(self.by_id(facts, 'bus_busiest_route')['label_en'], 'Busiest: 100')
        for f in facts:
            self.assertNotIn('마포', f['label_en']); self.assertNotIn('퇴근', f['label_en'])
        # The average is over ranked routes only, so it is unchanged too.
        self.assertEqual(self.by_id(facts, 'bus_route_total')['value_en'], '16')

    def test_a_route_with_too_few_stops_served_never_ranks(self):
        # 150 at 1 a stop on 5 stops would be the quietest if counted.
        rows = self.FIVE_ROUTES + self._rows('150', '9', 1, 5)
        facts = self._facts(rows)
        self.assertEqual(self.by_id(facts, 'bus_quietest_route')['label_en'], 'Quietest: 7719')

    def test_no_bus_data_at_all_withholds_the_whole_ranking(self):
        S.RANKED_CARD_INFO.pop('busroutes', None)   # another test's; a run starts empty
        facts = self._facts([])
        for fid in ('bus_busiest_route', 'bus_second_route',
                    'bus_quietest_route', 'bus_route_total'):
            self.assertIsNone(self.by_id(facts, fid))
        self.assertNotIn('busroutes', S.RANKED_CARD_INFO)

    def test_fewer_than_three_rankable_routes_withholds_rather_than_crashes(self):
        rows = self._rows('100', '1', 30, 10) + self._rows('272', '2', 9, 12)
        facts = self._facts(rows)
        self.assertIsNone(self.by_id(facts, 'bus_busiest_route'))
        # The rest of the vein still posts.
        self.assertIsNotNone(self.by_id(facts, 'bus_total'))

    def test_a_stop_served_twice_counts_once(self):
        # 62 of 326 routes carry more rows than distinct stops on a day
        # (2211: 51 rows, 40 stops, 7 Sep 2026); counting rows halved its
        # boardings per stop. Route 100 here re-serves each of its 10 stops.
        rows = self.FIVE_ROUTES + self._rows('100', '11110001', 30, 10)   # same STOPS_IDs again
        facts = self._facts(rows)
        top = self.by_id(facts, 'bus_busiest_route')
        self.assertEqual(top['label_en'], 'Busiest: 100')
        self.assertEqual(top['value_en'], '60')      # 600 over 10, not 20 rows

    def test_a_history_stamped_with_an_older_stop_rule_drops_its_stop_counts(self):
        S.BUS_HISTORY.write_text('{"days": {"20260907": {"100": 1}}, "stops": {"20260907": {"100": 9}}}')
        h = S.load_bus_history()
        self.assertEqual(h['stops'], {}); self.assertEqual(h['stops_rule'], S.STOPS_RULE)
        self.assertEqual(h['days']['20260907'], {'100': 1})

    def test_the_stubbed_day_lands_in_the_history_with_stop_counts(self):
        self._facts(self.FIVE_ROUTES)
        h = S.load_bus_history()
        (day, totals), = h['days'].items()
        self.assertEqual(totals['100'], 300); self.assertEqual(totals['1129'], 250)
        self.assertEqual(h['stops'][day]['1129'], 10); self.assertEqual(h['stops'][day]['272'], 12)


class StationsVein(unittest.TestCase):
    """The subway analogue of busroutes, added 10 Sep 2026 at the user's
    direction. Two apples-to-apples rules, both measured before they were
    written and both pinned here because their failure is a plausible wrong
    name in the right-looking place: rows are summed PER STATION across
    lines (the feed is one row per station per line, so Seoul Station is
    split five ways and loses to Gangnam on any single row), and only
    stations inside Seoul rank (the feed reaches Paju and Gapyeong, whose
    Korail halts are the raw quietest). The total counts every row.
    """

    # Two Seoul stops (ids beginning '1') near the Seoul stations, and one
    # Gyeonggi stop ('2') near the far station, which must NOT confer
    # membership.
    STOP_ROWS = [
        {'STOPS_NO': '100000001', 'STOPS_NM': 'a', 'XCRD': '126.972', 'YCRD': '37.556'},
        {'STOPS_NO': '100000002', 'STOPS_NM': 'b', 'XCRD': '127.100', 'YCRD': '37.513'},
        {'STOPS_NO': '100000003', 'STOPS_NM': 'c', 'XCRD': '127.017', 'YCRD': '37.540'},
        {'STOPS_NO': '100000004', 'STOPS_NM': 'e', 'XCRD': '127.028', 'YCRD': '37.498'},
        {'STOPS_NO': '200000001', 'STOPS_NM': 'd', 'XCRD': '126.746', 'YCRD': '37.888'},
    ]
    MASTER = [
        {'BLDN_NM': '서울역', 'ROUTE': '1호선', 'LAT': '37.5562', 'LOT': '126.9721'},
        {'BLDN_NM': '서울역', 'ROUTE': '4호선', 'LAT': '37.5528', 'LOT': '126.9725'},
        {'BLDN_NM': '잠실', 'ROUTE': '2호선', 'LAT': '37.5133', 'LOT': '127.1001'},
        {'BLDN_NM': '옥수', 'ROUTE': '3호선', 'LAT': '37.5403', 'LOT': '127.0175'},
        {'BLDN_NM': '강남', 'ROUTE': '2호선', 'LAT': '37.4980', 'LOT': '127.0279'},
        {'BLDN_NM': '임진강', 'ROUTE': '경의중앙선', 'LAT': '37.8884', 'LOT': '126.7468'},
    ]
    SUB_ROWS = [
        {'SBWY_ROUT_LN_NM': '2호선', 'SBWY_STNS_NM': '강남', 'GTON_TNOPE': '50000'},
        {'SBWY_ROUT_LN_NM': '1호선', 'SBWY_STNS_NM': '서울역', 'GTON_TNOPE': '30000'},
        {'SBWY_ROUT_LN_NM': '4호선', 'SBWY_STNS_NM': '서울역', 'GTON_TNOPE': '30000'},
        {'SBWY_ROUT_LN_NM': '경부선', 'SBWY_STNS_NM': '서울역', 'GTON_TNOPE': '25000'},
        {'SBWY_ROUT_LN_NM': '2호선', 'SBWY_STNS_NM': '잠실(송파구청)', 'GTON_TNOPE': '40000'},
        {'SBWY_ROUT_LN_NM': '8호선', 'SBWY_STNS_NM': '잠실', 'GTON_TNOPE': '20000'},
        {'SBWY_ROUT_LN_NM': '3호선', 'SBWY_STNS_NM': '옥수', 'GTON_TNOPE': '5000'},
        {'SBWY_ROUT_LN_NM': '경원선', 'SBWY_STNS_NM': '옥수', 'GTON_TNOPE': '50'},
        {'SBWY_ROUT_LN_NM': '경의선', 'SBWY_STNS_NM': '임진강', 'GTON_TNOPE': '9'},
    ]
    BUS_ROWS = BusRoutesVein.FIVE_ROUTES

    def _facts(self, sub_rows=None, master=None, stops=None, state=None, stub_extra=None):
        payloads = {'CardSubwayStatsNew': ok('CardSubwayStatsNew', sub_rows or self.SUB_ROWS),
                    'CardBusStatisticsServiceNew': ok('CardBusStatisticsServiceNew', self.BUS_ROWS),
                    'subwayStationMaster': ok('subwayStationMaster', master or self.MASTER),
                    'busStopLocationXyInfo': ok('busStopLocationXyInfo', stops or self.STOP_ROWS)}
        payloads.update(stub_extra or {})
        with Stub(payloads):
            return S.transport_facts('unused-key', state if state is not None else {})

    def by_id(self, facts, fid):
        return next((f for f in facts if f['id'] == fid), None)

    def test_rows_are_summed_per_station_across_lines(self):
        facts = self._facts()
        top = self.by_id(facts, 'st_busiest')
        self.assertIsNotNone(top, 'stations card withheld')
        # 30,000 + 30,000 + 25,000 across three lines beats Gangnam's single
        # 50,000 row — the per-row reading the transport vein still gives.
        self.assertEqual(top['label_en'], 'Busiest: Seoul Station')
        self.assertEqual(top['value_en'], '85,000')
        second = self.by_id(facts, 'st_second')
        self.assertEqual(second['label_en'], '2nd-busiest: Jamsil')
        self.assertEqual(second['value_en'], '60,000')   # 잠실(송파구청) + 잠실
        self.assertEqual(second['label_ko'], '두 번째로 붐빔: 잠실')
        quiet = self.by_id(facts, 'st_quietest')
        self.assertEqual(quiet['label_en'], 'Quietest: Oksu')
        self.assertEqual(quiet['value_en'], '5,050')     # the 50-boarding row folded in
        for f in (top, second, quiet):
            self.assertEqual(f['cat'], 'stations'); self.assertTrue(f['pin'])
            self.assertEqual(f['unit'], 'people')

    def test_the_transport_veins_station_lines_agree_with_the_stations_card(self):
        # Until 10 Sep 2026 the transport vein read busiest/quietest per ROW,
        # so it said Gangnam while the summed ranking said Seoul Station and
        # named a Paju halt as quietest. Both cards now read one ranking.
        facts = self._facts()
        self.assertEqual(self.by_id(facts, 'sub_busiest')['label_en'],
                         'Busiest subway station, Seoul Station, ' + S.STATION_DAY['en'])
        self.assertEqual(self.by_id(facts, 'sub_busiest')['value_en'], '85,000')
        self.assertIn('Oksu', self.by_id(facts, 'sub_quietest')['label_en'])
        self.assertEqual(self.by_id(facts, 'sub_quietest')['value_en'], '5,050')

    def test_a_station_outside_seoul_neither_ranks_nor_counts_in_the_total(self):
        # Until 6 October 2026 the total summed every row, Korail lines to
        # Cheonan and Ilsan included (6,375,751 on 3 October against 4,823,150
        # inside Seoul). 임진강's 9 is outside and is not counted.
        facts = self._facts()
        quiet = self.by_id(facts, 'st_quietest')
        self.assertNotIn('임진강', quiet['label_ko'])
        total = self.by_id(facts, 'st_total')
        self.assertEqual(total['label_en'], 'Total subway boardings')
        self.assertEqual(total['value_en'], '200,050')
        self.assertEqual(self.by_id(facts, 'sub_total')['value_en'], '200,050')

    def test_two_stations_of_one_name_are_judged_by_their_own_line(self):
        # 양평: Line 5's in Yeongdeungpo-gu, the Jungang line's in Gyeonggi,
        # 53 km apart. The name alone once put both outside.
        master = self.MASTER + [
            {'BLDN_NM': '양평', 'ROUTE': '5호선', 'LAT': '37.5402', 'LOT': '127.0170'},
            {'BLDN_NM': '양평', 'ROUTE': '중앙선', 'LAT': '37.4928', 'LOT': '127.4918'}]
        rows = self.SUB_ROWS + [
            {'SBWY_ROUT_LN_NM': '5호선', 'SBWY_STNS_NM': '양평', 'GTON_TNOPE': '4000'},
            {'SBWY_ROUT_LN_NM': '중앙선', 'SBWY_STNS_NM': '양평', 'GTON_TNOPE': '5000'}]
        facts = self._facts(sub_rows=rows, master=master)
        self.assertEqual(self.by_id(facts, 'sub_total')['value_en'], '204,050')
        self.assertEqual(self.by_id(facts, 'st_quietest')['label_ko'], '가장 한산함: 양평')
        self.assertEqual(self.by_id(facts, 'st_quietest')['value_en'], '4,000')

    def test_a_renamed_station_is_found_under_its_old_name(self):
        # 자양 is listed as 뚝섬유원지 in subwayStationMaster.
        master = self.MASTER + [
            {'BLDN_NM': '뚝섬유원지', 'ROUTE': '7호선', 'LAT': '37.5403', 'LOT': '127.0175'}]
        rows = self.SUB_ROWS + [
            {'SBWY_ROUT_LN_NM': '7호선', 'SBWY_STNS_NM': '자양', 'GTON_TNOPE': '20000'}]
        facts = self._facts(sub_rows=rows, master=master)
        self.assertEqual(self.by_id(facts, 'sub_total')['value_en'], '220,050')

    def test_a_row_that_cannot_be_placed_is_left_out_and_said(self):
        rows = self.SUB_ROWS + [
            {'SBWY_ROUT_LN_NM': '경의선', 'SBWY_STNS_NM': '어딘가', 'GTON_TNOPE': '7000'}]
        with unittest.mock.patch('builtins.print') as p:
            facts = self._facts(sub_rows=rows)
        self.assertEqual(self.by_id(facts, 'sub_total')['value_en'], '200,050')
        self.assertTrue(any('어딘가' in str(c) for c in p.call_args_list))

    def test_a_card_with_the_subway_total_says_what_it_counts(self):
        facts = self._facts()
        pool = [self.by_id(facts, i) for i in ('sub_total', 'bus_total', 'sub_busiest')]
        c = S.compose({'opener_en': 'Seoul on the move', 'opener_ko': '움직이는 서울',
                       'picks': [{'id': f['id']} for f in pool]}, pool)
        self.assertIn('except Shinbundang and GTX-A', c['note_en'])
        self.assertIn('신분당선과 GTX-A 제외', c['note_ko'])

    def test_no_membership_withholds_the_subway_total_not_the_bus_one(self):
        facts = self._facts(stub_extra={'subwayStationMaster': RuntimeError('down')})
        self.assertIsNone(self.by_id(facts, 'sub_total'))
        self.assertIsNotNone(self.by_id(facts, 'bus_total'))

    def test_a_gyeonggi_bus_stop_does_not_confer_membership(self):
        # 임진강 has a '2'-prefixed stop 20 m away; only '1' stops count.
        rows = [r for r in self.SUB_ROWS if r['SBWY_STNS_NM'] != '옥수'] + [
            {'SBWY_ROUT_LN_NM': '경의선', 'SBWY_STNS_NM': '임진강', 'GTON_TNOPE': '3000'}]
        facts = self._facts(sub_rows=rows)
        quiet = self.by_id(facts, 'st_quietest')
        self.assertEqual(quiet['label_en'], 'Quietest: Gangnam')

    def test_a_station_under_the_floor_is_not_the_quietest(self):
        rows = self.SUB_ROWS + [
            {'SBWY_ROUT_LN_NM': '3호선', 'SBWY_STNS_NM': '강남', 'GTON_TNOPE': '0'}]
        rows = [r for r in rows if r['SBWY_STNS_NM'] != '옥수'] + [
            {'SBWY_ROUT_LN_NM': '3호선', 'SBWY_STNS_NM': '옥수', 'GTON_TNOPE': '4'}]
        facts = self._facts(sub_rows=rows)
        self.assertEqual(self.by_id(facts, 'st_quietest')['label_en'], 'Quietest: Gangnam')

    def test_a_ranked_station_with_no_english_name_withholds_the_whole_card(self):
        master = self.MASTER + [
            {'BLDN_NM': '가상역', 'ROUTE': '3호선', 'LAT': '37.5403', 'LOT': '127.0175'}]
        rows = self.SUB_ROWS + [
            {'SBWY_ROUT_LN_NM': '3호선', 'SBWY_STNS_NM': '가상역', 'GTON_TNOPE': '100'}]
        facts = self._facts(sub_rows=rows, master=master)
        for fid in ('st_busiest', 'st_second', 'st_quietest', 'st_total'):
            self.assertIsNone(self.by_id(facts, fid), fid)
        self.assertIsNone(S.STATION_DAY['en'])
        # transport and busroutes are untouched by it.
        self.assertIsNotNone(self.by_id(facts, 'sub_total'))
        self.assertIsNotNone(self.by_id(facts, 'bus_busiest_route'))

    def test_coordinate_feeds_failing_withholds_stations_and_nothing_else(self):
        facts = self._facts(stub_extra={'subwayStationMaster': RuntimeError('down')})
        self.assertIsNone(self.by_id(facts, 'st_busiest'))
        self.assertIsNotNone(self.by_id(facts, 'sub_busiest'))
        # Without membership the transport lines fall back to the whole
        # network, still summed per station: Seoul Station, not Gangnam.
        self.assertIn('Seoul Station', self.by_id(facts, 'sub_busiest')['label_en'])
        self.assertIsNotNone(self.by_id(facts, 'bus_busiest_route'))

    def test_the_registry_carries_the_three_stations_pins_in_rank_order(self):
        # The pins ride RANKED_CARD_INFO like the busstops card's, so the one
        # generic fifth-reply block in main() draws the station map too; a
        # separate stations block would post it twice.
        self._facts()
        pins = S.RANKED_CARD_INFO['stations']['map_pins']
        self.assertEqual([x[0] for x in pins], ['Busiest: Seoul Station', '2nd-busiest: Jamsil', 'Quietest: Oksu'])
        self.assertEqual([x[1] for x in pins], list(S.MAP_COLOURS[:3]))
        lon, lat = pins[0][2]
        self.assertAlmostEqual(lon, 126.9721); self.assertAlmostEqual(lat, 37.5562)
        self.assertIn('Map of three Seoul subway stations', S.RANKED_CARD_INFO['stations']['map_alt'])
        self.assertEqual(S.RANKED_CARD_INFO['stations']['cross_emoji'], '🚇')
        src = open(S.__file__, encoding='utf-8').read()
        self.assertNotIn("if primary == 'stations' and STATION_MAP_INFO", src)

    def test_a_same_day_cache_without_the_station_rule_is_refetched(self):
        with Stub({'CardSubwayStatsNew': ok('CardSubwayStatsNew', self.SUB_ROWS)}):
            day = S._latest_daily('unused-key', 'CardSubwayStatsNew', True)[0]
        stale = {'transport_cache': {'date': day, 'sub_total': 1, 'bus_total': 1,
                                     'busiest_st': 'x', 'busiest_v': 1, 'quietest_st': 'y',
                                     'quietest_v': 1, 'bus_ranked': [('143', 9), ('160', 8)],
                                     'bus_bottom': ('1226', 400), 'bus_streak_days': 1,
                                     'bus_rank_rule': S.BUS_RANK_RULE}}
        facts = self._facts(state=stale)
        self.assertIsNotNone(self.by_id(facts, 'st_busiest'), 'stale cache was served')
        self.assertEqual(stale['transport_cache']['st_rule'], S.STATION_RANK_RULE)

    def test_stations_in_seoul_uses_the_measured_cut(self):
        coords = {'near': (127.000, 37.500), 'edge': (127.0034, 37.500), 'far': (127.010, 37.500)}
        stops = [(127.000, 37.500)]
        inside = S.stations_in_seoul(coords, stops, within_km=0.3)
        self.assertIn('near', inside)
        self.assertIn('edge', inside)       # ~300 m east at this latitude
        self.assertNotIn('far', inside)     # ~885 m


class WeekdayOnTheSecondLine(unittest.TestCase):
    """with_weekday(): any single day on a card's second line or group
    subhead carries its weekday, his call on 24 September 2026 ("Do the
    same for the other Seoul Index cards"). Pinned against a fixed today."""

    T = S.date(2026, 9, 24)

    def w(self, en, ko, today=None):
        return S.with_weekday(en, ko, today or self.T)

    def test_the_shapes_the_feed_flies(self):
        for (en, ko), want in [
            (('September 18', '9월 18일'), ('Friday, September 18', '9월 18일 (금요일)')),
            (('Noon, September 19', '정오, 9월 19일'),
             ('Noon, Saturday, September 19', '정오, 9월 19일 (토요일)')),
            (('Bus boardings on September 10', '9월 10일 버스 승차'),
             ('Bus boardings on Thursday, September 10', '9월 10일 (목요일) 버스 승차')),
        ]:
            self.assertEqual(self.w(en, ko), want)

    def test_weeks_months_ranges_and_a_weekday_already_there_are_untouched(self):
        for en, ko in [('September 6 to 12', '9월 6일~12일'), ('July 2026', '2026년 7월'),
                       ('Wednesday, September 9', '9월 9일 (수요일)'), ('', ''),
                       ('September 25 was a holiday, Chuseok', '9월 25일은 추석 연휴'),
                       ('September 9', '9월 10일')]:   # the languages disagree
            self.assertEqual(self.w(en, ko), (en, ko))

    def test_the_year_is_the_one_nearest_today(self):
        self.assertEqual(self.w('January 2', '1월 2일', S.date(2026, 12, 30))[0],
                         'Saturday, January 2')      # 2027
        self.assertEqual(self.w('December 30', '12월 30일', S.date(2027, 1, 3))[0],
                         'Wednesday, December 30')   # 2026


# Coincidence cards are off (COINCIDENCE_CARDS); this class tests the
# dormant layout, so it switches them on for its own tests only.
@unittest.mock.patch.object(S, 'COINCIDENCE_CARDS', True)
class TransportCardDateline(unittest.TestCase):
    """The transport vein's own card flies its day on the second line and
    leaves the rows bare, his call on 24 September 2026 on 3mw6a3puoio2v,
    which said "September 19" in three of four labels and flew nothing. On
    a card it shares, the rows keep the date (see transport_facts())."""

    def _pool(self):
        return StationsVein()._facts()

    def _compose(self, pool, ids, extra=()):
        by = {f['id']: f for f in pool}
        facts = [by[i] for i in ids] + list(extra)
        picks = [{'id': f['id'], 'label_en': '', 'label_ko': '', 'emoji': ''} for f in facts]
        sel = {'opener_en': 'Through the turnstiles', 'opener_ko': '개찰구를 지나서',
               'opener_emoji': '🚇', 'picks': picks}
        return S.compose(sel, facts)

    IDS = ['sub_total', 'bus_total', 'sub_busiest', 'sub_quietest']

    def test_own_card_lifts_the_day_and_strips_every_row(self):
        pool = self._pool()
        d_en = next(f for f in pool if f['id'] == 'sub_total')['period_en']
        d_ko = next(f for f in pool if f['id'] == 'sub_total')['period_ko']
        c = self._compose(pool, self.IDS)
        dt = S.TRANSPORT_DAY['dt']
        self.assertEqual(S.en_date(dt), d_en)
        # The weekday rides the masthead, his call on 24 September 2026.
        self.assertEqual(c['dateline_en'], S.en_date_dow(dt))
        self.assertEqual(c['dateline_ko'], S.ko_date_dow(d_ko, dt))
        self.assertTrue(c['dateline_en'].endswith(', ' + d_en))
        labels_en = [it['label'] for it in c['items_en'] if 'label' in it]
        labels_ko = [it['label'] for it in c['items_ko'] if 'label' in it]
        self.assertEqual(sorted(labels_en), sorted([
            'Subway boardings', 'Bus boardings',
            'Busiest subway station, Seoul Station', 'Quietest subway station, Oksu']))
        self.assertEqual(sorted(labels_ko), sorted([
            '지하철 승차 인원', '버스 승차 인원',
            '가장 붐빈 지하철역, 서울역', '가장 한산한 지하철역, 옥수']))

    def test_a_shared_card_keeps_the_date_on_the_row(self):
        pool = self._pool()
        d_en = next(f for f in pool if f['id'] == 'sub_busiest')['period_en']
        # A cross pair: another vein's head-count within a whisker of the
        # busiest station's, which is what lets one station line travel.
        busiest = next(f for f in pool if f['id'] == 'sub_busiest')
        other = [S.fact('tour_x', 'tourism', 'Lotte World', '85,010', '85,010',
                        pin=True, label_ko='롯데월드', num=busiest['num'] + 10,
                        unit='people', period_en='July 2026', period_ko='2026년 7월')]
        c = self._compose(pool, ['sub_busiest', 'sub_quietest'], other)
        labels_en = [it.get('label', '') for it in c['items_en']]
        self.assertTrue(any(l.endswith(d_en) for l in labels_en), labels_en)


class NationalCardDateline(unittest.TestCase):
    """The KOSIS year rides the second line, not the footnote, his rule on
    24 September 2026 (the card said "2025 figures" at its foot)."""

    def test_year_is_the_dateline_and_leaves_the_footnote(self):
        facts = [
            S.fact('fert_korea', 'national', 'Births the average South Korean woman will have',
                   '0.799', '0.799', pair='fertility_gap', year='2025'),
            S.fact('fert_seoul', 'national', 'Births the average Seoul woman will have',
                   '0.632', '0.632', pair='fertility_gap', year='2025'),
            S.fact('pop_share', 'national', 'Share of all South Koreans who live in Seoul',
                   '18.2%', '18.2%', year='2025', label_ko='서울에 사는 전국민의 비율'),
        ]
        picks = [{'id': f['id'], 'label_en': '', 'label_ko': '한국어', 'emoji': ''}
                 for f in facts]
        sel = {'opener_en': 'Seoul and the nation', 'opener_ko': '서울과 전국',
               'opener_emoji': '', 'picks': picks}
        c = S.compose(sel, facts)
        self.assertEqual(c['dateline_en'], '2025')
        self.assertEqual(c['dateline_ko'], '2025년')
        self.assertNotIn('2025', c['note_en'])
        self.assertNotIn('2025', c['note_ko'])


class StationsCard(unittest.TestCase):
    """compose()-level checks for the stations card: identical shape to the
    busroutes card (no per-line emoji, rank word bold, total bold, harvester
    order kept, day on the dateline) plus its own footnote naming what the
    ranking counts. Same _pool()/_card() pattern as BusRoutesCard.
    """

    def _pool(self):
        return [
            S.fact('st_busiest', 'stations', 'Busiest: Seoul Station', '129,032', '129,032',
                   pin=True, label_ko='가장 붐빔: 서울역', place_en='Busiest', place_ko='가장 붐빔',
                   num=129032, unit='people'),
            S.fact('st_second', 'stations', '2nd-busiest: Jamsil', '94,554', '94,554',
                   pin=True, label_ko='두 번째로 붐빔: 잠실', place_en='2nd-busiest',
                   place_ko='두 번째로 붐빔', num=94554, unit='people'),
            S.fact('st_quietest', 'stations', 'Quietest: Oksu', '5,050', '5,050',
                   pin=True, label_ko='가장 한산함: 옥수', place_en='Quietest', place_ko='가장 한산함',
                   num=5050, unit='people'),
            S.fact('st_total', 'stations', 'Total subway boardings', '8,037,403', '8,037,403',
                   pin=True, label_ko='전체 지하철 승차 인원', num=8037403, unit='people'),
        ]

    def _card(self, ids=None):
        pool = self._pool()
        ids = ids or [f['id'] for f in pool]
        sel = {'opener_en': "Seoul's subway, station by station", 'opener_ko': '역으로 보는 서울 지하철',
               'picks': [{'id': i} for i in ids]}
        return S.compose(sel, pool)

    def setUp(self):
        S.STATION_DAY['en'], S.STATION_DAY['ko'] = '7 September', '9월 7일'
        # The masthead reads the real date off here for the day of the
        # week (see en_date_dow()); 20260907 is a Monday.
        S.STATION_MAP_INFO['day'] = '20260907'

    def tearDown(self):
        S.STATION_MAP_INFO['day'] = None
        S.STATION_STREAK['en'] = S.STATION_STREAK['ko'] = ''

    def test_shape_matches_the_busroutes_card(self):
        c = self._card()
        self.assertTrue(all(l['emoji'] == '' for l in c['lines']))
        self.assertEqual([l['emph_en'] for l in c['lines'][:3]], ['Busiest', '2nd-busiest', 'Quietest'])
        self.assertTrue(c['lines'][3].get('bold'))
        self.assertEqual([l['label_en'] for l in c['lines']],
                         ['Busiest: Seoul Station', '2nd-busiest: Jamsil', 'Quietest: Oksu',
                          # "subway" is in the title (On the subway), 6 Oct 2026.
                          'Total boardings'])
        # The masthead carries the day of the week, his call, 13 September
        # 2026; day_en (STATION_DAY, used by the footnote below) stays bare.
        self.assertEqual(c['dateline_en'], 'Monday, September 7')
        self.assertEqual(c['opener']['emoji'], '🚇')

    def test_the_footnote_says_what_the_ranking_counts(self):
        c = self._card()
        # The bus cards' closing sentence, on this card too: his call,
        # 12 September 2026. The footnote keeps the bare date even though
        # the masthead above now carries the day of the week.
        self.assertEqual(c['note_en'], S.STATION_CAVEAT_EN + '. '
                                       '7 September is the latest date for which data is available.')
        self.assertEqual(c['note_ko'], S.STATION_CAVEAT_KO + '. 9월 7일은 데이터가 공개된 가장 최근 날짜.')

    def test_the_streak_follows_the_latest_date_sentence_with_one_period(self):
        # The 16 September 2026 card (posted 20 September) read
        # "...for which data is available.. Seoul Station was..." — the
        # latest-date clause closes its sentence and the streak appender
        # closed it again. His catch; one period, never two.
        S.STATION_STREAK['en'], S.STATION_STREAK['ko'] = S._station_streak_note(
            ('서울역', 10, '도림천', 10, 10, '20260907'),
            'Seoul Station', 'Dorimcheon', '서울역', '도림천')
        c = self._card()
        self.assertEqual(c['note_en'],
                         S.STATION_CAVEAT_EN + '. '
                         '7 September is the latest date for which data is available. '
                         'Seoul Station was the busiest and Dorimcheon the quietest on every day '
                         'recorded, 10 since September 7.')
        self.assertNotIn('..', c['note_en'])
        self.assertNotIn('..', c['note_ko'])
        self.assertEqual(c['note_ko'],
                         S.STATION_CAVEAT_KO + '. 9월 7일은 데이터가 공개된 가장 최근 날짜. '
                         '기록된 10일(9월 7일부터) 내내 가장 붐빈 역은 서울역이었다. '
                         '가장 한산한 역은 도림천이었다.')

    def test_the_streak_alone_still_gets_its_period_from_the_caveat(self):
        # A day too fresh for the latest-date sentence: the caveat has no
        # closing period and the streak must supply exactly one.
        S.STATION_DAY['en'] = None
        S.STATION_STREAK['en'], S.STATION_STREAK['ko'] = S._station_streak_note(
            ('서울역', 10, '도림천', 10, 10, '20260907'),
            'Seoul Station', 'Dorimcheon', '서울역', '도림천')
        c = self._card()
        self.assertTrue(c['note_en'].startswith(
            S.STATION_CAVEAT_EN + '. Seoul Station was the busiest'))
        self.assertNotIn('..', c['note_en'])

    def test_picking_two_of_four_completes_the_ranking(self):
        c = self._card(ids=['st_busiest', 'st_quietest'])
        self.assertEqual(len(c['items_en']), 4)

    def test_seoul_station_has_an_official_english_name(self):
        # The busiest station in the city; without this line the card
        # would withhold every day.
        self.assertEqual(S.en_lookup('서울역', 'stations'), 'Seoul Station')


class BusHistoryCards(unittest.TestCase):
    """The three cards read from bus_route_history.json (10 Sep 2026): the
    day's movers against each route's own same-weekday median, the weekend
    swing over a complete week, and the night-bus ranking. Pure functions,
    synthetic history. The withholds are the point: a holiday compared with
    ordinary weekdays, a baseline too short to mean anything, a route under
    the floor swinging 40 percent on a school trip — each is a plausible
    wrong card, not a crash.
    """

    def _hist(self, days):
        # Four Mondays of 25 Aug..15 Sep 2026 plus the surrounding week, with
        # route 100 steady at 10,000, 200 doubling on the last Monday, 300
        # halving, 400 tiny (under the floor), N13 a night route, 8641 tailored.
        from datetime import date, timedelta
        h = {'days': {}, 'holidays': {'2026': ['20260907']}}
        d0 = date(2026, 8, 10)
        for i in range(days):
            d = d0 + timedelta(days=i); key = d.strftime('%Y%m%d')
            last = (i == days - 1)
            we = d.weekday() >= 5
            h['days'][key] = {
                '100': 10000, '200': 20000 if last else 10000, '300': 5000 if last else 10000,
                '150': 11000 if last else 10000, '250': 9000 if last else 10000,
                '400': 900 if not last else 300,
                '500': 4000 if we else 10000,     # weekend loser
                '600': 8000 if we else 4000,      # weekend gainer
                '700': 2000 if we else 5000, '750': 3000 if we else 2000,   # ('800' is not a trunk number)
                'N13': 1500, 'N26': 900, 'N30': 50, '8641': 200, '마포01': 100}
        return h

    def test_movers_compare_against_the_same_weekday_only(self):
        h = self._hist(29)   # 10 Aug .. 7 Sep, last day Monday 7 Sep
        h['holidays'] = {'2026': []}
        mv, why = S.bus_movers(h, '20260907', set())
        self.assertIsNone(why)
        # One of each since 11 September 2026: the largest rise and the
        # largest fall, so 150 (second rise) and 250 (second fall) drop out.
        self.assertEqual([r[0] for r in mv['ups']], ['200'])
        self.assertEqual([r[0] for r in mv['downs']], ['300'])
        self.assertEqual(mv['n_prior'], 4)     # 10, 17, 24, 31 Aug
        self.assertEqual(mv['wd'], 0)
        self.assertNotIn('400', [r[0] for r in mv['ups'] + mv['downs']])   # under the floor

    def test_a_holiday_is_neither_compared_nor_in_a_baseline(self):
        h = self._hist(29)
        mv, why = S.bus_movers(h, '20260907', {'20260907'})
        self.assertIsNone(mv); self.assertIn('holiday', why)
        h2 = self._hist(36)   # to Monday 14 Sep; 7 Sep is a holiday
        mv, why = S.bus_movers(h2, '20260914', {'20260907'})
        self.assertIsNone(why)
        self.assertEqual(mv['n_prior'], 4)     # 10, 17, 24, 31 Aug — not 7 Sep

    def test_no_holiday_table_withholds_rather_than_compares(self):
        h = self._hist(29)
        self.assertEqual(S.bus_movers(h, '20260907', None)[0], None)
        self.assertEqual(S.weekend_swing(h, '20260907', None)[0], None)

    def test_too_short_a_baseline_withholds(self):
        h = self._hist(15)   # 10..24 Aug: only two prior Mondays for 24 Aug
        mv, why = S.bus_movers(h, '20260824', set())
        self.assertIsNone(mv); self.assertIn('need 3', why)

    def test_night_bus_ranks_n_routes_only(self):
        h = self._hist(3)
        nb, why = S.night_bus_rank(h, '20260812')
        self.assertIsNone(why)
        self.assertEqual([r[0] for r in nb['ranked']], ['N13', 'N26', 'N30'])
        self.assertEqual(nb['total'], 2450)

    def test_weekend_swing_uses_the_latest_complete_holiday_free_week(self):
        h = self._hist(29)
        ws, why = S.weekend_swing(h, '20260907', {'20260907'})
        self.assertIsNone(why)
        self.assertEqual(ws['week'][0], '20260831'); self.assertEqual(ws['week'][6], '20260906')
        # One of each since 11 September 2026: 600 holds up best; 500 and
        # 700 tie for the biggest fall (both 0.4), so either may be the one.
        self.assertEqual([r[0] for r in ws['ups']], ['600'])
        self.assertEqual(len(ws['downs']), 1)
        self.assertIn(ws['downs'][0][0], {'500', '700'})
        # A holiday inside the newest week pushes it back a week.
        ws2, _ = S.weekend_swing(h, '20260907', {'20260903'})
        self.assertEqual(ws2['week'][6], '20260830')

    def test_pct_formats_with_a_real_minus_sign(self):
        self.assertEqual(S._pct(1.4), '+40%'); self.assertEqual(S._pct(0.93), '−7%')
        self.assertEqual(S._pct(1.0), '+0%')

    def test_history_add_is_idempotent_and_ascii_only(self):
        h = {'days': {}, 'holidays': {}}
        self.assertTrue(S.bus_history_add(h, '20260907', {'143': 1, '마포01': 2, 'N13': 3}))
        self.assertEqual(h['days']['20260907'], {'143': 1, 'N13': 3})
        self.assertFalse(S.bus_history_add(h, '20260907', {'143': 999}))
        self.assertEqual(h['days']['20260907']['143'], 1)

    def test_history_facts_fill_the_registry_and_keep_harvester_order(self):
        h = self._hist(29); h['holidays'] = {'2026': [], '2025': []}
        facts = S.history_bus_facts(h, '20260907', '7 September', '9월 7일')
        ids = [f['id'] for f in facts]
        # One up, one down since 11 September 2026 (two of each before).
        self.assertEqual(ids[:2], ['busmv_up1', 'busmv_down1'])
        self.assertEqual(len([i for i in ids if i.startswith('busmv_')]), 2)
        self.assertEqual(facts[0]['label_en'], 'Up the most: 200, 20,000 boardings')
        self.assertEqual(facts[0]['value_en'], '+100%')
        self.assertEqual(facts[1]['label_ko'], '가장 많이 감소: 300번, 5,000명 승차')
        self.assertIn('busnight_total', ids); self.assertIn('buswk_top1', ids)
        self.assertEqual([i for i in ids if i.startswith('buswk_')], ['buswk_top1', 'buswk_bottom1'])
        # "Route" rides on this card's lines, his call, 11 September 2026.
        wk = [f for f in facts if f['cat'] == 'busweekend']
        self.assertTrue(wk[0]['label_en'].startswith('Holds up best: Route 600, '), wk[0]['label_en'])
        self.assertTrue(wk[1]['label_en'].startswith('Falls most: Route '), wk[1]['label_en'])
        info = S.RANKED_CARD_INFO
        self.assertEqual(info['busmovers']['day_en'], '7 September')
        # Opener and dateline are Python's, his wording, 11 September 2026;
        # the weekday in the opener is the day's own (7 September: Monday).
        self.assertEqual(info['busmovers']['opener_en'],
                         'Seoul’s bus routes, against their usual Monday')
        self.assertEqual(info['busmovers']['opener_ko'], '서울의 버스 노선, 평소 월요일 대비')
        self.assertEqual(info['busmovers']['dateline_en'], 'Boardings on Monday, September 7')
        self.assertIn('previous 4 Mondays', info['busmovers']['note_en'])
        # Every bus card's footnote names its dateline as the newest day (or
        # week) published, his call, 12 September 2026.
        self.assertTrue(info['busmovers']['note_en'].endswith(
            ' · 7 September is the latest date for which data is available'), info['busmovers']['note_en'])
        self.assertTrue(info['busmovers']['note_ko'].endswith(' · 9월 7일은 데이터가 공개된 가장 최근 날짜'))
        # (Whether this card's own "is the latest week" sentence shows
        # depends on how far its fixed week (ending 6 September) sits
        # behind the real calendar day the suite runs on -- see
        # LatestNoteFreshness for the mechanism pinned independent of that.)
        self.assertEqual([no for _, _, no in info['busmovers']['map_routes']][:1], ['200'])
        self.assertEqual([l.split(':')[0] for l, _, _ in info['busmovers']['map_routes']],
                         ['Up the most', 'Down the most'])
        self.assertEqual(info['busweekend']['day_en'], 'August 31 to September 6')
        self.assertEqual(info['busweekend']['map_day'], '20260905')
        # Fixed opener, his call, 11 September 2026, same mechanism as busmovers.
        self.assertEqual(info['busweekend']['opener_en'], 'Seoul’s bus routes, weekend against weekday')
        self.assertEqual(info['busweekend']['opener_ko'], '서울의 버스 노선, 주말 대 평일')
        # The footnote names the dateline as the newest day published, his
        # call, 12 September 2026.
        self.assertEqual(info['nightbus']['note_en'],
                         'Night routes only. 7 September is the latest date for which data is available.')
        self.assertEqual(info['nightbus']['note_ko'], '심야 노선만. 9월 7일은 데이터가 공개된 가장 최근 날짜.')
        # His wording, 11 September 2026: the dateline says what the figures
        # are, while day_en stays the bare date the map title and alt read.
        self.assertEqual(info['nightbus']['dateline_en'], 'Boardings in the early hours of Monday, September 7')
        self.assertEqual(info['nightbus']['dateline_ko'], '9월 7일 (월요일) 새벽 승차')
        self.assertEqual(info['nightbus']['day_en'], '7 September')

    def test_the_cards_compose_like_busroutes(self):
        h = self._hist(29); h['holidays'] = {'2026': [], '2025': []}
        pool = S.history_bus_facts(h, '20260907', '7 September', '9월 7일')
        for cat, opener, first_place in (('busmovers', 'Where the buses moved', 'Up the most'),
                                          ('nightbus', 'The night buses', 'Busiest'),
                                          ('busweekend', 'Weekends on the buses', 'Holds up best')):
            sub = [f for f in pool if f['cat'] == cat]
            sel = {'opener_en': opener, 'opener_ko': '버스', 'picks': [{'id': sub[0]['id']}]}
            c = S.compose(sel, pool)
            # completed from one pick: two lines for the two-line cards, four otherwise
            self.assertEqual(len(c['items_en']), 2 if cat in S.TWO_LINE_CATS else 4, cat)
            self.assertTrue(all(l['emoji'] == '' for l in c['lines']), cat)
            self.assertEqual(c['lines'][0]['emph_en'], first_place, cat)
            info = S.RANKED_CARD_INFO[cat]
            self.assertEqual(c['dateline_en'], info.get('dateline_en') or info['day_en'], cat)
            self.assertEqual(c['dateline_ko'], info.get('dateline_ko') or info['day_ko'], cat)
            self.assertEqual(c['note_en'], S.RANKED_CARD_INFO[cat]['note_en'], cat)
            self.assertEqual(c['opener']['emoji'], '🚌', cat)

    def _crowd_plus_nightbus(self, d='September 7', d_ko='9월 7일'):
        """The card of 22 September 2026 (3mw3c5qj2zy2z): three live crowd
        lines beside the night-bus total, a cross pair the selector may
        build whenever the magnitudes coincide."""
        h = self._hist(29); h['holidays'] = {'2026': []}
        pool = S.history_bus_facts(h, '20260907', d, d_ko)
        crowd = [S.fact(f'crowd_{en}', 'crowd', f'Estimated crowd, {en}', v, v,
                        estimated=True, pin=True, label_ko=f'{ko} 추정 인파',
                        place_en=en, place_ko=ko, num=int(v.replace(',', '')),
                        unit='people')
                 for en, ko, v in (('Insadong', '인사동', '25,000'),
                                   ('Namdaemun Market', '남대문시장', '21,000'),
                                   ('the Seongsu cafe strip', '성수카페거리', '33,000'))]
        pool += crowd
        picks = [{'id': f['id'], 'label_en': '', 'label_ko': '', 'emoji': e}
                 for f, e in zip(crowd, ('🏮', '🛍️', '☕'))]
        picks.append({'id': 'busnight_total', 'label_en': '', 'label_ko': '', 'emoji': ''})
        sel = {'opener_en': 'Seoul by the numbers', 'opener_ko': '숫자로 보는 서울',
               'opener_emoji': '🏙', 'picks': picks}
        return S.compose(sel, pool)

    def test_a_nightbus_line_on_a_crowd_card_heads_its_own_group_under_the_bare_day(self):
        """His call, 22 September 2026, on the card that flew "Boardings on
        Friday, September 18" as a masthead over three live crowd lines:
        "Second line should be just Friday, September 18". The vein groups
        as tourism does beside crowd: its line under the bare day with its
        weekday, the crowd lines under "Right now", no masthead."""
        c = self._crowd_plus_nightbus()
        self.assertTrue(c['grouped'])
        heads = [it.get('subhead') for it in c['items_en'] if 'subhead' in it]
        self.assertEqual(heads, ['Early hours of Monday, September 7', 'Right now'])
        self.assertEqual([it.get('subhead') for it in c['items_ko'] if 'subhead' in it],
                         ['9월 7일 (월요일) 새벽', '지금'])
        self.assertNotIn('Boardings', c['en_body'])
        # The night-bus line is the one under the date; the crowd lines follow.
        self.assertEqual(c['items_en'][1]['label'], 'Total night-bus boardings')
        self.assertEqual([it['label'] for it in c['items_en'][3:]],
                         ['The crowd in Insadong', 'In Namdaemun Market',
                          'In the Seongsu cafe strip'])

    def test_the_shared_card_keeps_the_crowd_caveat_after_the_night_note(self):
        """The live card's footnote read "Night routes only. ..." and nothing
        about how three crowd figures were counted. The caveat follows the
        night note since 30 September 2026, his call: the footnote reads in
        the card's order, and the crowd rows are drawn second."""
        c = self._crowd_plus_nightbus()
        self.assertTrue(c['note_en'].startswith('Night routes only.'), c['note_en'])
        self.assertTrue(c['note_en'].endswith('. Crowds are KT-estimated.'), c['note_en'])
        self.assertTrue(c['note_ko'].startswith('심야 노선만.'), c['note_ko'])
        self.assertTrue(c['note_ko'].endswith('. 인구는 KT 추정.'), c['note_ko'])

    def test_the_shared_night_bus_line_carries_a_bus_and_the_opener_keeps_its_own(self):
        """"The night bus boardings needs a bus emoji, to match the emojis on
        the other lines" (same call). The opener stays the selector's 🏙:
        with the dated line sorted first, the transport-mode override would
        otherwise put a second bus over a card that is three-quarters crowd."""
        c = self._crowd_plus_nightbus()
        self.assertEqual(c['items_en'][1]['emoji'], '🚌')
        self.assertEqual(c['items_ko'][1]['emoji'], '🚌')
        self.assertEqual(c['opener']['emoji'], '🏙')
        # And no bold: the own card bolds the total among three routes, and
        # here there is nothing for it to be the total of ("Drop the bold").
        self.assertNotIn('bold', c['items_en'][1])
        self.assertNotIn('bold', c['items_ko'][1])

    def test_the_own_vein_night_bus_card_is_unchanged(self):
        """The worded dateline, bare lines and bus opener of the own card are
        his (11 September 2026) and only the SHARED card changed."""
        h = self._hist(29); h['holidays'] = {'2026': []}
        pool = S.history_bus_facts(h, '20260907', 'September 7', '9월 7일')
        sel = {'opener_en': 'The night buses', 'opener_ko': '심야버스',
               'opener_emoji': '🏙', 'picks': [{'id': 'busnight_total'}]}
        c = S.compose(sel, pool)
        self.assertFalse(c['grouped'])
        self.assertEqual(c['dateline_en'], 'Boardings in the early hours of Monday, September 7')
        self.assertTrue(all(l['emoji'] == '' for l in c['lines']))
        self.assertEqual(c['opener']['emoji'], '🚌')
        self.assertTrue(c['note_en'].startswith('Night routes only.'))


class RankedVeinsOnACrowdCard(unittest.TestCase):
    """The five other ranked veins with people-count facts, treated as
    nightbus was on 22 September 2026 ("Do the same for the other five
    ranked veins"): beside live crowd lines each heads its own group, under
    a subhead that says what the own opener would have said, its lines
    carry a glyph and lose the own card's bold, the crowd caveat leads the
    footnote and the opener keeps the selector's glyph. Registry entries are
    written by hand here in the shape each harvester writes (the harvester
    tests below pin that they do write these keys)."""

    CROWD = (('Insadong', '인사동', '25,000'), ('Namdaemun Market', '남대문시장', '21,000'))

    def setUp(self):
        self._info = dict(S.RANKED_CARD_INFO)
        self._station = (S.STATION_DAY['en'], S.STATION_DAY['ko'], S.STATION_MAP_INFO['day'])
        S.RANKED_CARD_INFO.clear()

    def tearDown(self):
        S.RANKED_CARD_INFO.clear(); S.RANKED_CARD_INFO.update(self._info)
        S.STATION_DAY['en'], S.STATION_DAY['ko'], S.STATION_MAP_INFO['day'] = self._station
        S.STATION_STREAK['en'] = S.STATION_STREAK['ko'] = ''

    def _card(self, facts):
        crowd = [S.fact(f'crowd_{en}', 'crowd', f'Estimated crowd, {en}', v, v,
                        estimated=True, pin=True, label_ko=f'{ko} 추정 인파',
                        place_en=en, place_ko=ko, num=int(v.replace(',', '')), unit='people')
                 for en, ko, v in self.CROWD]
        picks = [{'id': f['id'], 'label_en': '', 'label_ko': '', 'emoji': e}
                 for f, e in zip(crowd, ('🏮', '🛍️'))]
        picks += [{'id': f['id'], 'label_en': '', 'label_ko': '', 'emoji': ''} for f in facts]
        sel = {'opener_en': 'Seoul by the numbers', 'opener_ko': '숫자로 보는 서울',
               'opener_emoji': '🏙', 'picks': picks}
        return S.compose(sel, crowd + facts)

    def _check(self, c, head_en, head_ko, emoji, n_ranked):
        self.assertTrue(c['grouped'])
        self.assertEqual([it.get('subhead') for it in c['items_en'] if 'subhead' in it],
                         [head_en, 'Right now'])
        self.assertEqual([it.get('subhead') for it in c['items_ko'] if 'subhead' in it],
                         [head_ko, '지금'])
        ranked = c['items_en'][1:1 + n_ranked]
        self.assertEqual([it['emoji'] for it in ranked], [emoji] * n_ranked)
        self.assertTrue(all('bold' not in it for it in ranked))
        self.assertEqual(c['items_en'][2 + n_ranked]['label'], 'The crowd in Insadong')
        # Last, since the crowd rows are drawn last (30 September 2026).
        self.assertTrue(c['note_en'].endswith('. Crowds are KT-estimated.'), c['note_en'])
        self.assertTrue(c['note_ko'].endswith('. 인구는 KT 추정.'), c['note_ko'])
        self.assertEqual(c['opener']['emoji'], '🏙')
        self.assertEqual(c['dateline_en'], head_en)   # lifted, then suppressed as a masthead

    def test_stations(self):
        S.STATION_DAY['en'], S.STATION_DAY['ko'] = 'September 7', '9월 7일'
        S.STATION_MAP_INFO['day'] = '20260907'
        S.RANKED_CARD_INFO['stations'] = {'cross_emoji': '🚇', 'note_en': '', 'note_ko': ''}
        facts = [S.fact('st_quietest', 'stations', 'Quietest: Oksu', '5,050', '5,050', pin=True,
                        label_ko='가장 한산함: 옥수', place_en='Quietest', place_ko='가장 한산함',
                        num=5050, unit='people')]
        c = self._card(facts)
        self._check(c, 'Subway boardings, Monday, September 7', '9월 7일 (월요일) 지하철 승차', '🚇', 1)
        self.assertEqual(c['items_en'][1]['emph'], 'Quietest')
        self.assertTrue(c['note_en'].startswith(S.STATION_CAVEAT_EN + '.'), c['note_en'])

    def test_stationgap(self):
        S.RANKED_CARD_INFO['stationgap'] = {
            'day_en': 'September 7', 'day_ko': '9월 7일',
            'dateline_en': 'Monday, September 7', 'dateline_ko': '9월 7일 (월요일)',
            'cross_dateline_en': 'Monday, September 7', 'cross_dateline_ko': '9월 7일 (월요일)',
            'cross_emoji': '🚇',
            'note_en': 'The station with the day’s widest gap. ' + S.STATION_CAVEAT_EN + '.',
            'note_ko': '하차와 승차의 차이가 그날 가장 큰 역. ' + S.STATION_CAVEAT_KO + '.'}
        facts = [S.fact('st_gap_off', 'stationgap', 'Got off at Yeouinaru', '24,991', '24,991',
                        pin=True, label_ko='여의나루 하차', place_en='Yeouinaru', place_ko='여의나루',
                        num=24991, unit='people')]
        c = self._card(facts)
        self._check(c, 'Monday, September 7', '9월 7일 (월요일)', '🚇', 1)
        self.assertEqual(c['items_en'][1]['label'], 'Got off at Yeouinaru')

    def test_seoulstation_rows_keep_their_own_icons_under_a_subhead_naming_the_station(self):
        S.RANKED_CARD_INFO['seoulstation'] = {
            'day_en': 'September 8', 'day_ko': '9월 8일',
            'dateline_en': 'Tuesday, September 8', 'dateline_ko': '9월 8일 (화요일)',
            'cross_dateline_en': 'Seoul Station, Tuesday, September 8',
            'cross_dateline_ko': '서울역, 9월 8일 (화요일)',
            'line_emoji': {'Boarded': '⬆️', 'Got off': '⬇️'},
            'note_en': 'Korail trains only; SRT is a separate operator.',
            'note_ko': '코레일 열차 기준, SRT는 별도 운영사.'}
        facts = [S.fact('railss_boarded', 'seoulstation', 'Boarded', '49,068', '49,068', pin=True,
                        label_ko='승차', num=49068, unit='people'),
                 S.fact('railss_alighted', 'seoulstation', 'Got off', '24,364', '24,364', pin=True,
                        label_ko='하차', num=24364, unit='people')]
        c = self._card(facts)
        self.assertTrue(c['grouped'])
        self.assertEqual([it.get('subhead') for it in c['items_en'] if 'subhead' in it],
                         ['Seoul Station, Tuesday, September 8', 'Right now'])
        self.assertEqual([it['emoji'] for it in c['items_en'][1:3]], ['⬆️', '⬇️'])
        self.assertTrue(c['note_en'].startswith('Korail trains only'), c['note_en'])
        self.assertEqual(c['opener']['emoji'], '🏙')

    def test_railstations_note_stops_counting_four(self):
        S.RANKED_CARD_INFO['railstations'] = {
            'day_en': 'September 8', 'day_ko': '9월 8일',
            'dateline_en': 'Intercity rail boardings on September 8', 'dateline_ko': '9월 8일 열차 승차',
            'cross_dateline_en': 'Intercity rail boardings, Tuesday, September 8',
            'cross_dateline_ko': '9월 8일 (화요일) 열차 승차',
            'cross_emoji': '🚆',
            'cross_note_en': 'Ranked among Seoul’s 8 Korail stations. Korail trains only.',
            'cross_note_ko': '서울의 코레일 역 8곳 중 순위. 코레일 열차 기준.',
            'note_en': 'The four busiest of Seoul’s 8 Korail stations. Korail trains only.',
            'note_ko': '서울의 코레일 역 8곳 중 승차가 많은 네 곳. 코레일 열차 기준.'}
        facts = [S.fact('railst_1', 'railstations', 'Yongsan', '17,925', '17,925', pin=True,
                        label_ko='용산역', place_en='Yongsan', place_ko='용산역', num=17925, unit='people')]
        c = self._card(facts)
        self._check(c, 'Intercity rail boardings, Tuesday, September 8', '9월 8일 (화요일) 열차 승차', '🚆', 1)
        self.assertNotIn('four busiest', c['note_en'])
        self.assertIn('Ranked among Seoul’s 8 Korail stations.', c['note_en'])
        # The own card bolds every station name, the whole label; beside
        # plain crowd lines that is emphasis for no reason, so it goes.
        self.assertNotIn('emph', c['items_en'][1])
        self.assertNotIn('emph', c['items_ko'][1])

    def test_railcommuter(self):
        S.RANKED_CARD_INFO['railcommuter'] = {
            'day_en': 'July 2026', 'day_ko': '2026년 7월',
            'dateline_en': 'Boardings in July 2026', 'dateline_ko': '2026년 7월 승차',
            'cross_dateline_en': 'Commuter rail boardings, July 2026',
            'cross_dateline_ko': '2026년 7월 광역철도 승차',
            'cross_emoji': '🚆',
            'note_en': 'Korail’s commuter lines only. Stations inside Seoul.',
            'note_ko': '코레일 광역철도만. 서울 시내 역.'}
        facts = [S.fact('railcom_2', 'railcommuter', '3rd-busiest: Hoegi', '25,793', '25,793',
                        pin=True, label_ko='세 번째로 붐빔: 회기역', place_en='Hoegi', place_ko='회기역',
                        num=25793, unit='people')]
        c = self._card(facts)
        self._check(c, 'Commuter rail boardings, July 2026', '2026년 7월 광역철도 승차', '🚆', 1)

    def test_two_ranked_veins_beside_crowd_keep_their_own_subheads_out_of_the_masthead(self):
        """crowd + nightbus + stations: the live layout wants one dated
        subhead and there are two, so nothing lifts and nothing groups (the
        "merely cramped" case test_two_scoped_veins_do_not_group already
        pins for library + complaint); both dates stay in the footnote and
        no masthead flies. Pinned so a change here is a decision."""
        S.STATION_DAY['en'], S.STATION_DAY['ko'] = 'September 7', '9월 7일'
        S.STATION_MAP_INFO['day'] = '20260907'
        S.RANKED_CARD_INFO['stations'] = {'cross_emoji': '🚇', 'note_en': '', 'note_ko': ''}
        S.RANKED_CARD_INFO['nightbus'] = dict(TwoRankedVeinsOnOneCard.NIGHTBUS)
        facts = [S.fact('st_quietest', 'stations', 'Quietest: Oksu', '5,050', '5,050', pin=True,
                        label_ko='가장 한산함: 옥수', place_en='Quietest', place_ko='가장 한산함',
                        num=5050, unit='people'),
                 S.fact('busnight_total', 'nightbus', 'Total night-bus boardings', '32,451', '32,451',
                        pin=True, label_ko='심야버스 전체 승차 인원', num=32451, unit='people')]
        c = self._card(facts)
        self.assertFalse(c['grouped']); self.assertFalse(c['period_grouped'])
        self.assertEqual(c['dateline_en'], '')
        self.assertIn('Subway boardings, Monday, September 7', c['note_en'])
        self.assertIn('Monday, September 7', c['note_en'])

    def test_every_ranked_people_vein_is_a_scoped_vein(self):
        """The set that makes a live+ranked card group. A ranked vein with
        people-count facts left out of it flies its own dateline as a
        masthead over the crowd lines, the 22 September 2026 fault."""
        self.assertEqual(S.RANKED_CROSS_CATS, {'nightbus', 'stations', 'stationgap',
                                               'seoulstation', 'railstations', 'railcommuter'})
        self.assertTrue(S.RANKED_CROSS_CATS <= S.SCOPED_CATS)


# Coincidence cards are off (COINCIDENCE_CARDS); this class tests the
# dormant layout, so it switches them on for its own tests only.
@unittest.mock.patch.object(S, 'COINCIDENCE_CARDS', True)
class TwoRankedVeinsOnOneCard(unittest.TestCase):
    """Two ranked veins crossing each other with no live line, his call,
    22 September 2026 ("Handle two ranked veins crossing each other too").
    No "Right now" to group against, so they take the period_grouped
    layout tourism + boxoffice uses: each vein under the subhead it flies
    beside a crowd line. Keyed on the SUBHEAD string: two bare-date veins
    on one day fly it once as the masthead instead.
    """

    NIGHTBUS = {'day_en': 'September 7', 'day_ko': '9월 7일',
                'dateline_en': 'Boardings on Monday, September 7', 'dateline_ko': '9월 7일 (월요일) 승차',
                'cross_dateline_en': 'Monday, September 7', 'cross_dateline_ko': '9월 7일 (월요일)',
                'cross_emoji': '🚌',
                'note_en': 'Night routes only. September 7 is the latest date for which data is available.',
                'note_ko': '심야 노선만. 9월 7일은 데이터가 공개된 가장 최근 날짜.'}
    STATIONGAP = {'day_en': 'September 7', 'day_ko': '9월 7일',
                  'dateline_en': 'Monday, September 7', 'dateline_ko': '9월 7일 (월요일)',
                  'cross_dateline_en': 'Monday, September 7', 'cross_dateline_ko': '9월 7일 (월요일)',
                  'cross_emoji': '🚇',
                  'note_en': S.STATION_CAVEAT_EN + '. September 7 is the latest date for which data is available.',
                  'note_ko': S.STATION_CAVEAT_KO + '. 9월 7일은 데이터가 공개된 가장 최근 날짜.'}
    RAIL = {'day_en': 'September 10', 'day_ko': '9월 10일',
            'dateline_en': 'Intercity rail boardings on September 10', 'dateline_ko': '9월 10일 열차 승차',
            'cross_dateline_en': 'Intercity rail boardings, Thursday, September 10',
            'cross_dateline_ko': '9월 10일 (목요일) 열차 승차',
            'cross_emoji': '🚆',
            'cross_note_en': 'Ranked among Seoul’s 8 Korail stations. September 10 is the latest date for which data is available.',
            'cross_note_ko': '서울의 코레일 역 8곳 중 순위. 9월 10일은 데이터가 공개된 가장 최근 날짜.',
            'note_en': 'The four busiest of Seoul’s 8 Korail stations.', 'note_ko': '네 곳.'}

    def setUp(self):
        self._info = dict(S.RANKED_CARD_INFO)
        self._station = (S.STATION_DAY['en'], S.STATION_DAY['ko'], S.STATION_MAP_INFO['day'])
        S.RANKED_CARD_INFO.clear()
        S.STATION_DAY['en'] = None
        S.STATION_STREAK['en'] = S.STATION_STREAK['ko'] = ''

    def tearDown(self):
        S.RANKED_CARD_INFO.clear(); S.RANKED_CARD_INFO.update(self._info)
        S.STATION_DAY['en'], S.STATION_DAY['ko'], S.STATION_MAP_INFO['day'] = self._station
        S.STATION_STREAK['en'] = S.STATION_STREAK['ko'] = ''

    def _nb(self):
        return [S.fact('busnight_busiest', 'nightbus', 'Busiest: N13', '1,500', '1,500', pin=True,
                       label_ko='가장 붐빔: N13번', place_en='Busiest', place_ko='가장 붐빔',
                       num=1500, unit='people'),
                S.fact('busnight_total', 'nightbus', 'Total night-bus boardings', '32,451', '32,451',
                       pin=True, label_ko='심야버스 전체 승차 인원', num=32451, unit='people')]

    def _card(self, facts):
        sel = {'opener_en': 'Seoul by the numbers', 'opener_ko': '숫자로 보는 서울',
               'opener_emoji': '🏙',
               'picks': [{'id': f['id'], 'label_en': '', 'label_ko': '', 'emoji': ''} for f in facts]}
        return S.compose(sel, facts)

    def test_different_days_group_under_two_subheads_with_both_notes(self):
        S.RANKED_CARD_INFO['nightbus'] = dict(self.NIGHTBUS)
        S.RANKED_CARD_INFO['railstations'] = dict(self.RAIL)
        facts = self._nb() + [S.fact('railst_1', 'railstations', 'Yongsan', '32,925', '32,925', pin=True,
                                     label_ko='용산역', place_en='Yongsan', place_ko='용산역',
                                     num=32925, unit='people')]
        c = self._card(facts)
        self.assertTrue(c['period_grouped']); self.assertFalse(c['grouped'])
        self.assertEqual(c['dateline_en'], '')
        self.assertEqual([it.get('subhead') for it in c['items_en'] if 'subhead' in it],
                         ['Monday, September 7', 'Intercity rail boardings, Thursday, September 10'])
        self.assertEqual([it.get('subhead') for it in c['items_ko'] if 'subhead' in it],
                         ['9월 7일 (월요일)', '9월 10일 (목요일) 열차 승차'])
        self.assertEqual([it['emoji'] for it in c['items_en'] if 'subhead' not in it], ['🚌', '🚌', '🚆'])
        self.assertEqual(c['note_en'],
                         'Night routes only. September 7 is the latest date for which data is available. '
                         'Ranked among Seoul’s 8 Korail stations. '
                         'September 10 is the latest date for which data is available.')
        # The subheads are not repeated in the footnote, and no crowd caveat
        # on a card with no crowd line.
        self.assertNotIn('Intercity rail boardings,', c['note_en'])
        self.assertNotIn('KT-estimated', c['note_en'])
        self.assertEqual(c['opener']['emoji'], '🏙')
        # "Busiest:" keeps its run; the bare "Yongsan" and the total lose
        # their whole-label emphasis and bold, as on any shared card.
        rows = [it for it in c['items_en'] if 'subhead' not in it]
        self.assertEqual(rows[0].get('emph'), 'Busiest')
        self.assertTrue(all('bold' not in it and 'emph' not in it for it in rows[1:]))

    def test_two_bare_date_veins_on_one_day_fly_it_once_as_the_masthead(self):
        S.RANKED_CARD_INFO['nightbus'] = dict(self.NIGHTBUS)
        S.RANKED_CARD_INFO['stationgap'] = dict(self.STATIONGAP)
        facts = self._nb() + [S.fact('st_gap_on', 'stationgap', 'Got on at Yeouinaru', '32,074', '32,074',
                                     pin=True, label_ko='여의나루 승차', place_en='Yeouinaru',
                                     place_ko='여의나루', num=32074, unit='people')]
        c = self._card(facts)
        self.assertFalse(c['period_grouped']); self.assertFalse(c['grouped'])
        self.assertEqual(c['dateline_en'], 'Monday, September 7')
        self.assertEqual(c['dateline_ko'], '9월 7일 (월요일)')
        self.assertTrue(all('subhead' not in it for it in c['items_en']))
        # The latest-date sentence, true of both, is said once.
        self.assertEqual(c['note_en'],
                         'Night routes only. September 7 is the latest date for which data is available. '
                         + S.STATION_CAVEAT_EN + '.')
        self.assertEqual(c['note_ko'], '심야 노선만. 9월 7일은 데이터가 공개된 가장 최근 날짜. ' + S.STATION_CAVEAT_KO + '.')
        self.assertEqual(c['opener']['emoji'], '🏙')
        self.assertEqual([it['emoji'] for it in c['items_en']], ['🚌', '🚌', '🚇'])

    def test_a_worded_subhead_beside_a_bare_one_on_the_same_day_groups(self):
        S.STATION_DAY['en'], S.STATION_DAY['ko'] = 'September 7', '9월 7일'
        S.STATION_MAP_INFO['day'] = '20260907'
        S.RANKED_CARD_INFO['stations'] = {'cross_emoji': '🚇', 'note_en': '', 'note_ko': ''}
        S.RANKED_CARD_INFO['nightbus'] = dict(self.NIGHTBUS)
        facts = self._nb() + [S.fact('st_quietest', 'stations', 'Quietest: Oksu', '32,050', '32,050',
                                     pin=True, label_ko='가장 한산함: 옥수', place_en='Quietest',
                                     place_ko='가장 한산함', num=32050, unit='people')]
        c = self._card(facts)
        self.assertTrue(c['period_grouped'])
        self.assertEqual([it.get('subhead') for it in c['items_en'] if 'subhead' in it],
                         ['Monday, September 7', 'Subway boardings, Monday, September 7'])
        # Notes follow the card's line order (nightbus first here), not
        # RANKED_CATS order, and the shared latest-date sentence is said once.
        self.assertEqual(c['note_en'],
                         'Night routes only. September 7 is the latest date for which data is available. '
                         + S.STATION_CAVEAT_EN + '.')
        self.assertEqual(c['items_en'][4]['emph'], 'Quietest')
        # Neither subhead is repeated in the footnote.
        self.assertNotIn('Subway boardings', c['note_en'])
        self.assertNotIn('지하철 승차', c['note_ko'])

    def test_merge_ranked_notes(self):
        latest = 'September 7 is the latest date for which data is available.'
        self.assertEqual(S.merge_ranked_notes([f'A. {latest}', f'B. {latest}']), f'A. {latest} B.')
        self.assertEqual(S.merge_ranked_notes([f'A. {latest}', 'B. September 8 is the latest date for which data is available.']),
                         f'A. {latest} B. September 8 is the latest date for which data is available.')
        self.assertEqual(S.merge_ranked_notes(['', 'A.', '', 'B']), 'A. B')
        self.assertEqual(S.merge_ranked_notes(['A · B', 'C · D']), 'A · B · C · D')
        self.assertEqual(S.merge_ranked_notes([f'A. {latest}', latest]), f'A. {latest}')
        ko = '9월 7일은 데이터가 공개된 가장 최근 날짜.'
        self.assertEqual(S.merge_ranked_notes([f'가. {ko}', f'나. {ko}']), f'가. {ko} 나.')

    def test_ranked_cross_dateline_reads_the_registry_and_station_day(self):
        self.assertIsNone(S.ranked_cross_dateline('stations'))
        self.assertIsNone(S.ranked_cross_dateline('nightbus'))
        S.RANKED_CARD_INFO['nightbus'] = dict(self.NIGHTBUS)
        self.assertEqual(S.ranked_cross_dateline('nightbus'), ('Monday, September 7', '9월 7일 (월요일)'))
        S.RANKED_CARD_INFO['kopis'] = {'day_en': 'a week', 'day_ko': '한 주'}
        self.assertEqual(S.ranked_cross_dateline('kopis'), ('a week', '한 주'))   # no cross form: the bare day
        S.STATION_DAY['en'], S.STATION_DAY['ko'] = 'September 7', '9월 7일'
        S.STATION_MAP_INFO['day'] = '20260907'
        self.assertEqual(S.ranked_cross_dateline('stations'),
                         ('Subway boardings, Monday, September 7', '9월 7일 (월요일) 지하철 승차'))


class OnlyFlagGuard(unittest.TestCase):
    """--only skips its own vein's cooldown (so a hand-run can show a vein
    the day after it posted) but refuses a vein that posted within
    ONLY_MIN_HOURS unless --force: the duplicate stations thread of
    10 Sep 2026, 30 minutes after the scheduled run had chosen it.
    """

    def setUp(self):
        self._only, self._force = S.ONLY_CAT, S.FORCE
        S.ONLY_CAT, S.FORCE = 'stations', False

    def tearDown(self):
        S.ONLY_CAT, S.FORCE = self._only, self._force

    def _pool(self):
        return [{'cat': 'stations', 'id': f's{i}'} for i in range(4)] + \
               [{'cat': 'other', 'id': f'o{i}'} for i in range(6)]

    def _stamp(self, hours_ago):
        from datetime import datetime, timedelta, timezone
        return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()

    def test_a_post_minutes_ago_is_refused(self):
        state = {'last_stations_at': self._stamp(0.5)}
        with self.assertRaises(SystemExit) as cm:
            S.apply_cooldown(self._pool(), state, 'last_stations_at', 'stations', 3, 'Stations')
        self.assertIn('refusing a duplicate', str(cm.exception))

    def test_a_post_a_day_ago_is_allowed_through_its_cooldown(self):
        state = {'last_stations_at': self._stamp(26)}
        pool = S.apply_cooldown(self._pool(), state, 'last_stations_at', 'stations', 3, 'Stations')
        self.assertEqual(sum(f['cat'] == 'stations' for f in pool), 4)

    def test_force_overrides(self):
        S.FORCE = True
        state = {'last_stations_at': self._stamp(0.5)}
        pool = S.apply_cooldown(self._pool(), state, 'last_stations_at', 'stations', 3, 'Stations')
        self.assertEqual(sum(f['cat'] == 'stations' for f in pool), 4)

    def test_the_scheduled_path_is_untouched(self):
        S.ONLY_CAT = None
        state = {'last_stations_at': self._stamp(0.5)}
        pool = S.apply_cooldown(self._pool(), state, 'last_stations_at', 'stations', 3, 'Stations')
        self.assertEqual(sum(f['cat'] == 'stations' for f in pool), 0)   # ordinary cooldown


class HeldVeins(unittest.TestCase):
    """HELD_CATS keeps a vein out of the pool until he decides (busroutes,
    10 Sep 2026, after the per-stop rebuild). It must hold against selection
    AND the vein floor, and still let a hand-run --only show the vein."""

    def setUp(self):
        self._held, self._only = set(S.HELD_CATS), S.ONLY_CAT
        S.HELD_CATS, S.ONLY_CAT = {'busroutes'}, None

    def tearDown(self):
        S.HELD_CATS, S.ONLY_CAT = self._held, self._only

    def _pool(self):
        return [{'cat': 'busroutes', 'id': f'b{i}'} for i in range(4)] + \
               [{'cat': 'other', 'id': f'o{i}'} for i in range(6)]

    def test_a_held_vein_leaves_the_pool(self):
        pool = S.apply_holds(self._pool())
        self.assertEqual({f['cat'] for f in pool}, {'other'})

    def test_only_still_shows_a_held_vein(self):
        S.ONLY_CAT = 'busroutes'
        pool = S.apply_holds(self._pool())
        self.assertEqual(sum(f['cat'] == 'busroutes' for f in pool), 4)

    def test_the_live_hold_is_the_one_he_asked_for(self):
        # Pins the current instruction; change this test when he decides.
        # busroutes was held 10-11 September 2026 and released on the 11th;
        # busstops held and released the same day, 11 September, once its
        # wording was settled; railstations likewise, held and released the same
        # day; seoulstation and stationgap likewise; air and wxday held for
        # the mock-ups and released the same day; rescue likewise, held for
        # its mock-up and released on 11 September; kopis likewise, the
        # same afternoon; kepco and kepcohist likewise, that evening.
        # kepcohouse and railcommuter held for his look and released the
        # same afternoon, 12 September 2026. kepco held 25 September 2026
        # while its Hong Kong rows move to a card of their own, and that
        # card, kepcohk, held for his look the same day; both released
        # 26 September 2026. Twelve held 6 October 2026 after the source
        # audit, until each is fixed.
        # stations and transport released 7 October 2026.
        # infant released 7 October 2026.
        # rail retired, not held, 7 October 2026.
        # kepco and kepcohk released 7 October 2026.
        # price released 7 October 2026.
        # spending and avgbill released 7 October 2026.
        # daynight, spotlight, busmovers, nightbus held 7 October 2026 (provenance pass).
        # seasonal held for its mock-up and released 23 October 2026.
        # the four KCTI cards held for their mock-ups and released 24 October 2026.
        self.assertEqual(self._held, {'infra', 'air', 'tourism', 'daynight', 'spotlight'})

class SpotlightHold(unittest.TestCase):
    """A held spotlight must not post: the draw sits outside the pool that
    apply_holds() filters, so HELD_CATS never reached it (14 spotlight
    posts while held, 7 to 23 October 2026)."""

    def setUp(self):
        self._held, self._force, self._only = set(S.HELD_CATS), S.FORCE_SPOTLIGHT, S.ONLY_CAT
        S.FORCE_SPOTLIGHT, S.ONLY_CAT = False, None

    def tearDown(self):
        S.HELD_CATS.clear(); S.HELD_CATS.update(self._held)
        S.FORCE_SPOTLIGHT, S.ONLY_CAT = self._force, self._only

    def test_held_never_posts_however_the_draw_falls(self):
        S.HELD_CATS.add('spotlight')
        self.assertFalse(S.spotlight_due({}, 0.0))

    def test_released_posts_on_a_winning_draw_only(self):
        S.HELD_CATS.discard('spotlight')
        self.assertTrue(S.spotlight_due({}, 0.0))
        self.assertFalse(S.spotlight_due({}, 0.99))
        self.assertFalse(S.spotlight_due({'last_cat': 'spotlight'}, 0.0))

    def test_only_suppresses_and_force_previews_even_while_held(self):
        S.HELD_CATS.discard('spotlight')
        S.ONLY_CAT = 'kopis'
        self.assertFalse(S.spotlight_due({}, 0.0))
        S.HELD_CATS.add('spotlight'); S.ONLY_CAT = None; S.FORCE_SPOTLIGHT = True
        self.assertTrue(S.spotlight_due({}, 0.99))


class InfraCooldown(unittest.TestCase):
    """The infrastructure counts are registry sizes and barely move, so the
    vein posts about once a month (his call, 11 Sep 2026). Pins the span and
    that the ordinary cooldown path actually drops the vein."""

    def _pool(self):
        return [{'cat': 'infra', 'id': f'i{i}'} for i in range(4)] + \
               [{'cat': 'other', 'id': f'o{i}'} for i in range(6)]

    def test_the_span_is_about_a_month(self):
        self.assertGreaterEqual(S.INFRA_COOLDOWN_DAYS, 28)

    def test_a_post_three_weeks_ago_still_holds_the_vein(self):
        only = S.ONLY_CAT
        S.ONLY_CAT = None
        try:
            from datetime import datetime, timezone
            stamp = (datetime.now(timezone.utc) - timedelta(days=21)).isoformat()
            pool = S.apply_cooldown(self._pool(), {'last_infra_at': stamp}, 'last_infra_at',
                                    'infra', S.INFRA_COOLDOWN_DAYS, 'Infrastructure')
        finally:
            S.ONLY_CAT = only
        self.assertEqual(sum(f['cat'] == 'infra' for f in pool), 0)

    def test_the_stamp_the_poster_writes_is_the_one_the_cooldown_reads(self):
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('infra', S.COOLDOWNS)
        self.assertIn('infra', S.COOLDOWNS)  # cooled AND stamped through the one table


class ChangeOverridesCooldown(unittest.TestCase):
    """apply_cooldown_unless_changed(): busroutes and busstops, pulled off
    their own daily slots and back into the general rotation on 14 September
    2026, his ask, except that a genuine change in who's busiest is let
    through the cooldown early rather than stuck waiting out the clock."""

    CAT = 'busroutes'
    STAMP_KEY = 'last_busroutes_at'
    LEADER_KEY = 'last_busroutes_leader'

    def setUp(self):
        self._only, self._force = S.ONLY_CAT, S.FORCE
        S.ONLY_CAT, S.FORCE = None, False
        self._info = dict(S.RANKED_CARD_INFO)

    def tearDown(self):
        S.ONLY_CAT, S.FORCE = self._only, self._force
        S.RANKED_CARD_INFO.clear()
        S.RANKED_CARD_INFO.update(self._info)

    def _pool(self):
        return [{'cat': self.CAT, 'id': f'x{i}'} for i in range(4)] + \
               [{'cat': 'other', 'id': f'o{i}'} for i in range(6)]

    def _stamp(self, hours_ago):
        from datetime import datetime, timezone
        return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()

    def _card(self, leader):
        S.RANKED_CARD_INFO.clear()
        S.RANKED_CARD_INFO[self.CAT] = {'leader': leader, 'note_en': 'Trunk and branch routes only.',
                                        'note_ko': '간선·지선만.'}

    def _run(self, state):
        return S.apply_cooldown_unless_changed(
            self._pool(), state, self.STAMP_KEY, self.CAT, 3, 'Bus routes',
            'Posted early: the busiest route changed.', '조기 게시: 1위 노선이 바뀌어 게시.')

    def test_an_unchanged_leader_inside_cooldown_is_still_held(self):
        self._card('2211')
        state = {self.STAMP_KEY: self._stamp(6), self.LEADER_KEY: '2211'}
        pool = self._run(state)
        self.assertEqual(sum(f['cat'] == self.CAT for f in pool), 0)
        self.assertEqual(S.RANKED_CARD_INFO[self.CAT]['note_en'], 'Trunk and branch routes only.')

    def test_a_changed_leader_inside_cooldown_is_let_through_and_explained(self):
        self._card('5515')
        state = {self.STAMP_KEY: self._stamp(6), self.LEADER_KEY: '2211'}
        pool = self._run(state)
        self.assertEqual(sum(f['cat'] == self.CAT for f in pool), 4)
        self.assertEqual(S.RANKED_CARD_INFO[self.CAT]['note_en'],
                         'Trunk and branch routes only. Posted early: the busiest route changed.')
        self.assertEqual(S.RANKED_CARD_INFO[self.CAT]['note_ko'],
                         '간선·지선만. 조기 게시: 1위 노선이 바뀌어 게시.')

    def test_no_prior_leader_on_record_falls_back_to_the_plain_cooldown(self):
        # First run after this shipped: nothing to compare against yet, so a
        # missing prior value must never read as "changed".
        self._card('5515')
        state = {self.STAMP_KEY: self._stamp(6)}
        pool = self._run(state)
        self.assertEqual(sum(f['cat'] == self.CAT for f in pool), 0)

    def test_an_expired_cooldown_passes_through_regardless_of_the_leader(self):
        self._card('2211')
        state = {self.STAMP_KEY: self._stamp(26 * 3), self.LEADER_KEY: '2211'}
        pool = self._run(state)
        self.assertEqual(sum(f['cat'] == self.CAT for f in pool), 4)
        # Unchanged, so no early-post note was ever considered.
        self.assertEqual(S.RANKED_CARD_INFO[self.CAT]['note_en'], 'Trunk and branch routes only.')

    def test_only_cat_still_defers_to_the_plain_duplicate_guard(self):
        self._card('5515')
        S.ONLY_CAT = self.CAT
        state = {self.STAMP_KEY: self._stamp(0.5), self.LEADER_KEY: '2211'}
        with self.assertRaises(SystemExit) as cm:
            self._run(state)
        self.assertIn('refusing a duplicate', str(cm.exception))

    def test_busstops_carries_the_same_wiring(self):
        S.RANKED_CARD_INFO.clear()
        S.RANKED_CARD_INFO['busstops'] = {'leader': 'Gangnam Station',
                                          'note_en': 'x.', 'note_ko': 'x.'}
        state = {'last_busstops_at': self._stamp(6),
                 'last_busstops_leader': 'Hongik University Station'}
        pool = S.apply_cooldown_unless_changed(
            [{'cat': 'busstops', 'id': f'b{i}'} for i in range(4)]
            + [{'cat': 'other', 'id': f'o{i}'} for i in range(6)],
            state, 'last_busstops_at', 'busstops', 3, 'Bus stops',
            'Posted early: the busiest stop changed.', '조기 게시: 1위 정류장이 바뀌어 게시.')
        self.assertEqual(sum(f['cat'] == 'busstops' for f in pool), 4)
        self.assertIn('Posted early', S.RANKED_CARD_INFO['busstops']['note_en'])

    def test_a_changed_station_leader_posts_early_with_the_sentence(self):
        # stations joined the override on 22 September 2026 when its daily
        # slot went. Its registry entry starts with EMPTY notes, since the
        # footnote is assembled in compose() from STATION_CAVEAT/STATION_DAY/
        # STATION_STREAK; the override appends here and compose() reads it.
        S.RANKED_CARD_INFO['stations'] = {'leader': 'Jamsil', 'note_en': '', 'note_ko': ''}
        state = {'last_stations_at': self._stamp(6), 'last_stations_leader': 'Seoul Station'}
        days, label, en, ko = S.COOLDOWNS['stations']
        pool = S.apply_cooldown_unless_changed(
            [{'cat': 'stations', 'id': f's{i}'} for i in range(4)]
            + [{'cat': 'other', 'id': f'o{i}'} for i in range(6)],
            state, 'last_stations_at', 'stations', days, label, en, ko)
        self.assertEqual(sum(f['cat'] == 'stations' for f in pool), 4)
        self.assertEqual(S.RANKED_CARD_INFO['stations']['note_en'], en)
        self.assertEqual(S.RANKED_CARD_INFO['stations']['note_ko'], ko)
        # compose()'s stations branch appends whatever the override left.
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn("early = RANKED_CARD_INFO.get('stations') or {}", src)
        self.assertIn("'leader': names[0], 'note_en': '', 'note_ko': ''", src)

    def test_the_leader_state_is_written_only_on_an_actual_post(self):
        src = open(S.__file__, encoding='utf-8').read()
        self.assertEqual(S.LEADER_CATS, ('busroutes', 'busstops', 'stations'))
        # Every leader vein's cooldown entry must carry the two "Posted early"
        # sentences, or apply_cooldowns() runs it through the plain cooldown
        # and the leader it records is never compared against anything.
        for cat in S.LEADER_CATS:
            self.assertEqual(len(S.COOLDOWNS[cat]), 4, cat)
        # Written inside `if primary in LEADER_CATS:`, i.e. only when that
        # vein was what actually posted this run.
        self.assertIn("if primary in LEADER_CATS:", src)
        self.assertIn("state[f'last_{primary}_leader'] = leader", src)


class BusRouteStreak(unittest.TestCase):
    """bus_rank_streaks() reads both streaks straight from the history —
    replacing, on 10 Sep 2026, a state counter that had started at 2 the day
    the vein was built while the real run stood at 63. The footnote is only
    as honest as this walk, and its failure is a plausible wrong number.
    """

    def _hist(self, n, top_seq, bottom_seq):
        # n consecutive days ending 7 Sep 2026; per-stop leader/trailer set
        # per day by top_seq/bottom_seq (lists of route numbers, oldest first).
        from datetime import date, timedelta
        h = {'days': {}, 'stops': {}, 'holidays': {}}
        for i in range(n):
            d = (date(2026, 9, 7) - timedelta(days=n - 1 - i)).strftime('%Y%m%d')
            top, bottom = top_seq[i], bottom_seq[i]
            h['days'][d] = {top: 5000, bottom: 100, '500': 2000, '600': 1500}
            h['stops'][d] = {top: 10, bottom: 10, '500': 10, '600': 10}
        return h

    def test_a_full_record_reads_as_every_day_recorded(self):
        h = self._hist(5, ['143'] * 5, ['1226'] * 5)
        top, td, bottom, bd, rec, first = S.bus_rank_streaks(h, '20260907')
        self.assertEqual((top, td, bottom, bd, rec, first), ('143', 5, '1226', 5, 5, '20260903'))
        en, ko = S._streak_note(h, '20260907')
        self.assertEqual(en, 'Route 143 was the busiest and Route 1226 the quietest on every day recorded, 5 since September 3.')
        self.assertIn('기록된 5일(9월 3일부터) 내내', ko)

    def test_a_broken_streak_counts_only_the_run(self):
        h = self._hist(6, ['160', '143', '143', '143', '143', '143'], ['1226'] * 6)
        top, td, bottom, bd, rec, first = S.bus_rank_streaks(h, '20260907')
        self.assertEqual((td, bd, rec), (5, 6, 6))
        en, _ = S._streak_note(h, '20260907')
        self.assertEqual(en, 'Route 143 has led for the past 5 days. Route 1226 was the quietest on every day recorded, 6 since September 2.')

    def test_a_short_streak_says_nothing(self):
        h = self._hist(3, ['160', '160', '143'], ['1226', '1226', '7719'])
        self.assertEqual(S._streak_note(h, '20260907'), ('', ''))

    def test_a_missing_day_ends_the_walk_rather_than_bridging_it(self):
        h = self._hist(6, ['143'] * 6, ['1226'] * 6)
        del h['days']['20260904']
        top, td, bottom, bd, rec, first = S.bus_rank_streaks(h, '20260907')
        self.assertEqual((td, bd, rec, first), (3, 3, 3, '20260905'))

    def test_no_stop_counts_means_no_streak_and_no_crash(self):
        h = self._hist(3, ['143'] * 3, ['1226'] * 3); h['stops'] = {}
        self.assertIsNone(S.bus_rank_streaks(h, '20260907'))


class BusRoutesCard(unittest.TestCase):
    """compose()-level checks for the busroutes card shape: no per-line
    emoji, the rank word bold rather than the route number, the total's
    whole label bold, harvester order preserved rather than value-sorted
    (the total would otherwise jump to the top, being the largest number on
    the card), and the day lifted onto the dateline with the streak — when
    long enough to say anything — riding the footnote instead.
    """

    def _pool(self):
        return [
            S.fact('bus_busiest_route', 'busroutes', 'Busiest: 2211',
                   '455', '455', pin=True, label_ko='가장 붐빔: 2211번',
                   place_en='Busiest', place_ko='가장 붐빔'),
            S.fact('bus_second_route', 'busroutes', '2nd-busiest: 5515',
                   '392', '392', pin=True, label_ko='두 번째로 붐빔: 5515번',
                   place_en='2nd-busiest', place_ko='두 번째로 붐빔'),
            S.fact('bus_quietest_route', 'busroutes', 'Quietest: 1226',
                   '21', '21', pin=True, label_ko='가장 한산함: 1226번',
                   place_en='Quietest', place_ko='가장 한산함'),
            S.fact('bus_route_total', 'busroutes', 'Average per stop, all routes',
                   '158', '158', pin=True, label_ko='정류장당 평균, 전체 노선'),
        ]

    def _card(self, ids=None):
        pool = self._pool()
        ids = ids or [f['id'] for f in pool]
        sel = {'opener_en': "Seoul's buses", 'opener_ko': '버스로 보는 서울',
               'picks': [{'id': i} for i in ids]}
        return S.compose(sel, pool)

    NOTE = 'Trunk and branch routes with 10 or more stops. Number of stops: Route 2211 (40), 5515 (33), 1226 (20).'

    def setUp(self):
        S.RANKED_CARD_INFO.pop('busroutes', None)

    def _info(self, note_extra=''):
        S.RANKED_CARD_INFO['busroutes'] = {
            'day_en': '6 September', 'day_ko': '9월 6일',
            'note_en': ' '.join(x for x in (self.NOTE, note_extra) if x),
            'note_ko': '정류장 10곳 이상 간선·지선.'}

    def test_no_line_carries_an_emoji(self):
        c = self._card()
        self.assertTrue(all(l['emoji'] == '' for l in c['lines']))

    def test_the_rank_word_bolds_not_the_route_number(self):
        c = self._card()
        busiest = next(l for l in c['items_en'] if 'Busiest:' in l['label'])
        self.assertEqual(busiest.get('emph'), 'Busiest')

    def test_the_total_line_bolds_whole(self):
        c = self._card()
        total = next(l for l in c['items_en'] if 'Average' in l['label'])
        self.assertTrue(total.get('bold'))
        # Not also given an emph run — it has no place_en to bold a run from.
        self.assertNotIn('emph', total)

    def test_order_is_the_ranking_not_sorted_by_value(self):
        # The total (in the millions) is the largest number on the card; a
        # plain value sort would put it first and scramble the ranking.
        c = self._card()
        labels = [l['label'] for l in c['items_en']]
        self.assertEqual([l.split(':')[0] for l in labels],
                         ['Busiest', '2nd-busiest', 'Quietest', 'Average per stop, all routes'])

    def test_the_opener_emoji_is_the_bus_regardless_of_the_selector(self):
        pool = self._pool()
        sel = {'opener_en': "Seoul's buses", 'opener_ko': '버스로 보는 서울',
               'opener_emoji': '🚇',  # a wrong selector pick, must be overridden
               'picks': [{'id': f['id']} for f in pool]}
        c = S.compose(sel, pool)
        self.assertEqual(c['opener']['emoji'], '🚌')

    def test_picking_only_two_of_four_completes_the_ranking(self):
        # SELECT_PROMPT says all four are compulsory; complete_busroutes()
        # enforces it the same way complete_boxoffice() enforces all four
        # films, so a selector that under-picks still ships a whole ranking.
        c = self._card(ids=['bus_busiest_route', 'bus_quietest_route'])
        self.assertEqual(len(c['items_en']), 4)

    def test_the_day_lifts_to_the_dateline_and_the_footnote_carries_the_measure(self):
        self._info()
        c = self._card()
        self.assertEqual(c['dateline_en'], '6 September')
        self.assertEqual(c['note_en'], self.NOTE)
        self.assertEqual(c['note_ko'], '정류장 10곳 이상 간선·지선.')

    def test_a_streak_note_rides_the_footnote_after_the_measure(self):
        self._info('Route 2211 has led for the past 10 days.')
        c = self._card()
        self.assertEqual(c['note_en'], self.NOTE + ' Route 2211 has led for the past 10 days.')
        self.assertEqual(c['dateline_en'], '6 September')

    def test_without_registry_info_the_card_still_composes_with_no_dateline(self):
        # transport_facts() always fills the registry when it builds the
        # card; this pins that a bare pool does not crash compose().
        c = self._card()
        self.assertEqual(len(c['items_en']), 4)

class BusRouteMapStops(unittest.TestCase):
    """bus_route_map_stops() added 10 Sep 2026 for the route-map thread reply
    — a second full-day pass over the same feed transport_facts() already
    reads, paid only on the rare run that actually posts a busroutes card.
    Reuses the same stop-order trick already verified for route_paths() in
    seoul-transit-art/harvest.py: each row's own stop-name field ends in a
    bracketed sequence number.
    """

    STOP_ROWS = [
        {'STOPS_NO': '100000003', 'STOPS_NM': 'A', 'XCRD': '127.00', 'YCRD': '37.50'},
        {'STOPS_NO': '101000057', 'STOPS_NM': 'B', 'XCRD': '127.01', 'YCRD': '37.51'},
        {'STOPS_NO': '101000060', 'STOPS_NM': 'C', 'XCRD': '127.02', 'YCRD': '37.52'},
        # A Gyeonggi-run continuation of a Seoul route: id begins '2', not
        # in any Seoul coordinate table by convention (see SEOUL_STOP in
        # seoul-transit-art/harvest.py) — must be excluded from both the
        # route path and the background silhouette.
        {'STOPS_NO': '200000001', 'STOPS_NM': 'D', 'XCRD': '126.90', 'YCRD': '37.40'},
    ]
    # Deliberately out of published order, to prove the sort is real and not
    # an accident of row order in the feed.
    BUS_ROWS = [
        {'RTE_ID': '1', 'RTE_NO': '143', 'STOPS_ID': '101000060', 'SBWY_STNS_NM': 'C(00003)'},
        {'RTE_ID': '1', 'RTE_NO': '143', 'STOPS_ID': '100000003', 'SBWY_STNS_NM': 'A(00001)'},
        {'RTE_ID': '1', 'RTE_NO': '143', 'STOPS_ID': '101000057', 'SBWY_STNS_NM': 'B(00002)'},
        {'RTE_ID': '2', 'RTE_NO': '272', 'STOPS_ID': '200000001', 'SBWY_STNS_NM': 'D(00001)'},
        # A night route: two RTE_IDs, one per direction, each numbered from 1.
        {'RTE_ID': '363', 'RTE_NO': 'N13', 'STOPS_ID': '100000003', 'SBWY_STNS_NM': 'A(00001)'},
        {'RTE_ID': '363', 'RTE_NO': 'N13', 'STOPS_ID': '101000057', 'SBWY_STNS_NM': 'B(00002)'},
        {'RTE_ID': '363', 'RTE_NO': 'N13', 'STOPS_ID': '101000060', 'SBWY_STNS_NM': 'C(00003)'},
        {'RTE_ID': '364', 'RTE_NO': 'N13', 'STOPS_ID': '101000060', 'SBWY_STNS_NM': 'C(00001)'},
        {'RTE_ID': '364', 'RTE_NO': 'N13', 'STOPS_ID': '100000003', 'SBWY_STNS_NM': 'A(00002)'},
    ]

    def _stub(self):
        return Stub({'busStopLocationXyInfo': ok('busStopLocationXyInfo', self.STOP_ROWS),
                     'CardBusStatisticsServiceNew': ok('CardBusStatisticsServiceNew', self.BUS_ROWS)})

    def test_a_routes_stops_come_back_in_published_order_not_feed_order(self):
        with self._stub():
            routes, _ = S.bus_route_map_stops('key', '20260906', ['143'])
        self.assertEqual(routes['143'],
                         [(127.00, 37.50), (127.01, 37.51), (127.02, 37.52)])

    def test_a_route_split_by_direction_draws_one_direction_not_a_zigzag(self):
        # Sorting both directions' sequence numbers together would give
        # A, C, B, A, C (1, 1, 2, 2, 3): the scribble the first night-bus
        # map drew on 10 Sep 2026. The longer direction alone is A, B, C.
        with self._stub():
            routes, _ = S.bus_route_map_stops('key', '20260906', ['N13'])
        self.assertEqual(routes['N13'],
                         [(127.00, 37.50), (127.01, 37.51), (127.02, 37.52)])

    def test_a_route_with_only_out_of_seoul_stops_returns_empty_not_a_crash(self):
        with self._stub():
            routes, _ = S.bus_route_map_stops('key', '20260906', ['272'])
        self.assertEqual(routes['272'], [])

    def test_the_background_excludes_stops_outside_seoul(self):
        with self._stub():
            _, seoul_stops = S.bus_route_map_stops('key', '20260906', ['143'])
        self.assertEqual(len(seoul_stops), 3)
        self.assertNotIn((126.90, 37.40), seoul_stops)

    def test_a_route_not_present_that_day_returns_an_empty_list_not_a_key_error(self):
        with self._stub():
            routes, _ = S.bus_route_map_stops('key', '20260906', ['9999'])
        self.assertEqual(routes['9999'], [])


class BusStopsVein(unittest.TestCase):
    """The busiest-bus-stop card, his call on 11 Sep 2026, built from the
    per-route-and-stop rows transport_facts() already pages. What would ship
    the ranking WRONG rather than not at all: a stop's twin across the road
    ranking beside it (the one-per-name fold), a Gyeonggi stop on a Seoul
    route reaching the ranking, a stop with no station to borrow an English
    name from being silently skipped so a fourth stop poses as third, and a
    day cache written before the rule existed being served."""

    MASTER = StationsVein.MASTER
    SUB_ROWS = StationsVein.SUB_ROWS

    @staticmethod
    def _stop(sid, name, v, route='100', seq='00001'):
        return {'RTE_ID': '11110001', 'RTE_NO': route, 'RTE_NM': f'{route}번(A~B)',
                'STOPS_ID': sid, 'STOPS_ARS_NO': sid[-5:], 'SBWY_STNS_NM': f'{name}({seq})',
                'GTON_TNOPE': v}

    # 홍대입구역 1,000 on two routes (600 + 400: summed on the stop id), the two
    # sides of 고속터미널 (900 and 800), 강남역 700, 구로디지털단지역 median 650
    # and kerbside 640, and a Gyeonggi stop ('2') at 5,000 on a Seoul route.
    ROWS = [_stop.__func__('113000422', '홍대입구역', 600),
            _stop.__func__('113000422', '홍대입구역', 400, route='272'),
            _stop.__func__('121000019', '고속터미널', 900),
            _stop.__func__('121000020', '고속터미널', 800),
            _stop.__func__('121000012', '지하철2호선강남역', 700),
            _stop.__func__('120000674', '구로디지털단지역(중)', 650),
            _stop.__func__('116000013', '구로디지털단지역', 640),
            _stop.__func__('100000009', '옥수역', 0),
            _stop.__func__('200000002', '경기정류장', 5000)]
    # The stations card's own stop rows ride along so that card builds too
    # (its membership test needs a Seoul stop within 300 m of each station).
    STOPS = StationsVein.STOP_ROWS + [
        {'STOPS_NO': sid, 'STOPS_NM': 'x', 'XCRD': f'126.9{i}', 'YCRD': f'37.5{i}'}
        for i, sid in enumerate(('113000422', '121000019', '121000020', '121000012',
                                 '120000674', '116000013', '100000009', '200000002'))]

    def setUp(self):
        # Restored afterwards: the stations tests, which run after this
        # class, reuse whatever history path is current, and a same-day
        # entry written from THESE rows is never re-counted from theirs.
        self._history = S.BUS_HISTORY
        S.BUS_HISTORY = _Path(_tempfile.mkdtemp()) / 'bus_route_history.json'

    def tearDown(self):
        S.BUS_HISTORY = self._history
        S.RANKED_CARD_INFO.pop('busstops', None)

    def _facts(self, rows=None, stops=None, state=None, stub_extra=None):
        payloads = {'CardSubwayStatsNew': ok('CardSubwayStatsNew', self.SUB_ROWS),
                    'CardBusStatisticsServiceNew': ok('CardBusStatisticsServiceNew', rows or self.ROWS),
                    'subwayStationMaster': ok('subwayStationMaster', self.MASTER),
                    'busStopLocationXyInfo': ok('busStopLocationXyInfo', stops or self.STOPS)}
        payloads.update(stub_extra or {})
        with Stub(payloads):
            return S.transport_facts('unused-key', state if state is not None else {})

    def by_id(self, facts, fid):
        return next((f for f in facts if f['id'] == fid), None)

    def test_ranked_per_stop_one_per_name_busier_side(self):
        facts = self._facts()
        top = self.by_id(facts, 'busstop_busiest')
        self.assertIsNotNone(top, 'bus stops card withheld')
        self.assertEqual(top['label_en'], 'Busiest: Hongik University Station')
        self.assertEqual(top['value_en'], '1,000')          # 600 + 400 across two routes
        self.assertEqual(top['label_ko'], '가장 붐빔: 홍대입구역')
        second = self.by_id(facts, 'busstop_second')
        self.assertEqual(second['label_en'], '2nd-busiest: Express Bus Terminal')
        self.assertEqual(second['value_en'], '900')         # the busier side, not 1,700
        third = self.by_id(facts, 'busstop_third')
        self.assertEqual(third['label_en'], '3rd-busiest: Gangnam Station')
        self.assertEqual(third['label_ko'], '세 번째로 붐빔: 강남역')   # the folded name, as the English
        for f in (top, second, third):
            self.assertEqual(f['cat'], 'busstops'); self.assertTrue(f['pin'])
            self.assertEqual(f['unit'], 'people')

    def test_a_median_lane_stop_and_its_kerbside_twin_are_one_name(self):
        rows = [r for r in self.ROWS if not r['SBWY_STNS_NM'].startswith('구로')] + [
            self._stop('120000674', '구로디지털단지역(중)', 950),
            self._stop('116000013', '구로디지털단지역', 940)]
        facts = self._facts(rows=rows)
        second = self.by_id(facts, 'busstop_second')
        self.assertEqual(second['label_ko'], '두 번째로 붐빔: 구로디지털단지역')   # (중) folded out, as the English
        self.assertEqual(second['label_en'], '2nd-busiest: Guro Digital Complex Station')
        self.assertEqual(self.by_id(facts, 'busstop_third')['label_en'],
                         '3rd-busiest: Express Bus Terminal')   # not the kerbside twin

    def test_a_gyeonggi_stop_never_ranks_and_is_not_counted_as_used(self):
        facts = self._facts()
        labels = [self.by_id(facts, f)['label_ko'] for f in ('busstop_busiest', 'busstop_second', 'busstop_third')]
        self.assertFalse(any('경기' in l for l in labels))
        used = self.by_id(facts, 'busstop_used')
        self.assertEqual(used['label_en'], 'Stops with at least one boarding')
        self.assertEqual(used['value_en'], '6')   # seven Seoul stops, 옥수역 took none
        self.assertTrue(used['pin'])
        # The transport total still counts the Gyeonggi stop's boardings.
        self.assertEqual(self.by_id(facts, 'bus_total')['value_en'], '9,690')

    def test_a_top_stop_with_no_station_english_withholds_the_whole_card(self):
        rows = self.ROWS + [self._stop('122000301', '수서역6번출구', 2000)]
        facts = self._facts(rows=rows, stops=self.STOPS + [
            {'STOPS_NO': '122000301', 'STOPS_NM': 'x', 'XCRD': '127.1', 'YCRD': '37.48'}])
        for fid in ('busstop_busiest', 'busstop_second', 'busstop_third', 'busstop_used'):
            self.assertIsNone(self.by_id(facts, fid), fid)
        self.assertNotIn('busstops', S.RANKED_CARD_INFO)
        # Nothing else is touched by it.
        self.assertIsNotNone(self.by_id(facts, 'bus_total'))
        self.assertIsNotNone(self.by_id(facts, 'st_busiest'))

    def test_missing_coordinates_withhold_the_card(self):
        stops = [r for r in self.STOPS if r['STOPS_NO'] != '113000422']
        facts = self._facts(stops=stops)
        self.assertIsNone(self.by_id(facts, 'busstop_busiest'))
        self.assertIsNotNone(self.by_id(facts, 'bus_total'))

    def test_the_stop_coordinate_feed_failing_withholds_stops_and_stations_only(self):
        facts = self._facts(stub_extra={'busStopLocationXyInfo': RuntimeError('down')})
        self.assertIsNone(self.by_id(facts, 'busstop_busiest'))
        self.assertIsNone(self.by_id(facts, 'st_busiest'))
        self.assertIsNotNone(self.by_id(facts, 'sub_busiest'))
        self.assertIsNotNone(self.by_id(facts, 'bus_total'))

    def test_the_registry_carries_pins_in_rank_order_with_coordinates(self):
        self._facts()
        info = S.RANKED_CARD_INFO['busstops']
        self.assertEqual([p[0] for p in info['map_pins']],
                         ['Busiest: Hongik University Station', '2nd-busiest: Express Bus Terminal',
                          '3rd-busiest: Gangnam Station'])
        self.assertEqual(info['map_pins'][0][2], (126.90, 37.50))
        # The stub answers for any day, so _latest_daily() lands on the real
        # clock's today minus 2 (its first probe); the day of the week must
        # follow it. A literal date here went red two days after it was written.
        stub_day = S.datetime.now(S.SEOUL_TZ) - S.timedelta(days=2)
        self.assertEqual(info['map_day'], stub_day.strftime('%Y%m%d'))
        self.assertEqual(info['dateline_en'], f'Boardings on {S.en_date_dow(stub_day)}')
        self.assertEqual(info['opener_en'], 'Seoul’s bus stops')
        # His wording, 11 Sep 2026, with the registered-stop count read live:
        # STOPS holds 12 rows, 11 of them Seoul ('1') ids.
        self.assertEqual(info['note_en'], 'There are 11 bus stops in Seoul. '
                                          'Where two stops share a name, the busier is shown. '
                                          f"{info['day_en']} is the latest date for which data is available.")
        self.assertEqual(info['note_ko'], '서울 시내 버스 정류장은 11곳. 같은 이름의 정류장이 둘이면 승차가 많은 쪽을 표시. '
                                          f"{info['day_ko']}은 데이터가 공개된 가장 최근 날짜.")
        self.assertIn('Hongik University Station', info['map_alt'])
        self.assertNotIn('map_routes', info)
        # The map says what it is: title and caption, not just the date.
        self.assertEqual(info['map_title'], f"Bus boardings for {info['day_en']}")
        self.assertEqual(info['map_caption'], 'The map is composed of gray dots that represent '
                                              'each of Seoul’s 11 bus stops.')
        self.assertIn('gray dots', info['map_alt'])
        self.assertIn('the busier is shown', info['map_alt'])

    def test_a_same_day_cache_without_the_stop_rule_is_refetched(self):
        with Stub({'CardSubwayStatsNew': ok('CardSubwayStatsNew', self.SUB_ROWS)}):
            day = S._latest_daily('unused-key', 'CardSubwayStatsNew', True)[0]
        stale = {'transport_cache': {'date': day, 'sub_total': 1, 'bus_total': 1,
                                     'busiest_st': 'x', 'busiest_v': 1, 'quietest_st': 'y',
                                     'quietest_v': 1, 'bus_rank_rule': S.BUS_RANK_RULE,
                                     'st_rule': S.STATION_RANK_RULE, 'st_ranked': [], 'st_bottom': None}}
        facts = self._facts(state=stale)
        self.assertIsNotNone(self.by_id(facts, 'busstop_busiest'), 'stale cache was served')
        self.assertEqual(stale['transport_cache']['stop_rule'], S.BUSSTOP_RANK_RULE)

    def test_a_cache_round_tripped_through_json_still_builds(self):
        state = {}
        self._facts(state=state)
        state = json.loads(json.dumps(state))    # tuples become lists, as in the state file
        facts = self._facts(state=state)
        self.assertIsNotNone(self.by_id(facts, 'busstop_busiest'))
        self.assertEqual(S.RANKED_CARD_INFO['busstops']['map_pins'][0][2], (126.90, 37.50))

    def test_english_is_the_stations_official_name_never_a_romanization(self):
        self.assertEqual(S.stop_en('홍대입구역'), 'Hongik University Station')
        self.assertEqual(S.stop_en('지하철2호선강남역'), 'Gangnam Station')
        self.assertEqual(S.stop_en('서울역'), 'Seoul Station')          # not "Seoul Station Station"
        self.assertEqual(S.stop_en('고속터미널'), 'Express Bus Terminal')
        self.assertIsNone(S.stop_en('수서역6번출구'))
        self.assertIsNone(S.stop_en('신림사거리.신림역'))
        self.assertIsNone(S.stop_en('남산서울타워'))
        self.assertEqual(S.stop_name('명륜3가.성대입구(00030)'), '명륜3가.성대입구')
        self.assertEqual(S.stop_name('구로디지털단지역(중)(00012)'), '구로디지털단지역(중)')
        self.assertEqual(S.stop_display_ko('지하철2호선강남역'), '강남역')
        self.assertEqual(S.stop_display_ko('구로디지털단지역(중)'), '구로디지털단지역')


class BusStopsCard(unittest.TestCase):
    """compose()-level checks for the bus stops card: the stations card's
    shape (no per-line emoji, rank word bold, fourth line bold, order kept,
    bus opener emoji, the worded dateline and the one-per-name footnote)."""

    def _pool(self):
        return [
            S.fact('busstop_busiest', 'busstops', 'Busiest: Hongik University Station', '11,337', '11,337',
                   pin=True, label_ko='가장 붐빔: 홍대입구역', place_en='Busiest', place_ko='가장 붐빔',
                   num=11337, unit='people'),
            S.fact('busstop_second', 'busstops', '2nd-busiest: Guro Digital Complex Station', '10,502', '10,502',
                   pin=True, label_ko='두 번째로 붐빔: 구로디지털단지역', place_en='2nd-busiest',
                   place_ko='두 번째로 붐빔', num=10502, unit='people'),
            S.fact('busstop_third', 'busstops', '3rd-busiest: Gangnam Station', '9,939', '9,939',
                   pin=True, label_ko='세 번째로 붐빔: 강남역', place_en='3rd-busiest',
                   place_ko='세 번째로 붐빔', num=9939, unit='people'),
            S.fact('busstop_used', 'busstops', 'Stops with at least one boarding', '10,481', '10,481',
                   pin=True, label_ko='승차가 1명 이상 있었던 정류장 수'),
        ]

    def _card(self, ids=None):
        pool = self._pool()
        ids = ids or [f['id'] for f in pool]
        sel = {'opener_en': "Seoul's bus stops, one by one", 'opener_ko': '정류장으로 보는 서울 버스',
               'opener_emoji': '🚇', 'picks': [{'id': i} for i in ids]}
        return S.compose(sel, pool)

    def setUp(self):
        S.RANKED_CARD_INFO.clear()
        S.RANKED_CARD_INFO['busstops'] = {
            'day_en': '7 September', 'day_ko': '9월 7일',
            'opener_en': S.BUSSTOP_OPENER_EN, 'opener_ko': S.BUSSTOP_OPENER_KO,
            'dateline_en': 'Bus boardings on 7 September', 'dateline_ko': '9월 7일 버스 승차',
            'note_en': S.busstop_note(11236)[0], 'note_ko': S.busstop_note(11236)[1],
            'map_day': '20260907', 'map_caption': 'x', 'map_pins': [], 'map_alt': ''}

    def tearDown(self):
        S.RANKED_CARD_INFO.clear()

    def test_shape_matches_the_stations_card(self):
        c = self._card()
        self.assertTrue(all(l['emoji'] == '' for l in c['lines']))
        self.assertEqual([l['emph_en'] for l in c['lines'][:3]], ['Busiest', '2nd-busiest', '3rd-busiest'])
        self.assertTrue(c['lines'][3].get('bold'))
        self.assertEqual([l['label_en'] for l in c['lines']],
                         ['Busiest: Hongik University Station', '2nd-busiest: Guro Digital Complex Station',
                          '3rd-busiest: Gangnam Station', 'Stops with at least one boarding'])
        self.assertEqual(c['dateline_en'], 'Bus boardings on 7 September')
        self.assertEqual(c['dateline_ko'], '9월 7일 버스 승차')
        self.assertEqual(c['opener']['emoji'], '🚌')     # the bus, whatever the selector chose

    def test_the_footnote_is_his_two_sentences_with_the_live_count(self):
        c = self._card()
        self.assertEqual(c['note_en'], 'There are 11,236 bus stops in Seoul. '
                                       'Where two stops share a name, the busier is shown.')
        self.assertEqual(c['note_ko'], '서울 시내 버스 정류장은 11,236곳. 같은 이름의 정류장이 둘이면 승차가 많은 쪽을 표시.')

    def test_the_opener_is_pythons_not_the_selectors(self):
        # Same arrangement as busmovers: the registry's opener replaces the
        # selector's in main(). Pinned here on the registry and the prompt.
        self.assertEqual(S.RANKED_CARD_INFO['busstops']['opener_en'], 'Seoul’s bus stops')
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('its opener is FIXED and written by Python ("Seoul\'s bus stops")', src)

    def test_picking_two_of_four_completes_the_ranking(self):
        c = self._card(ids=['busstop_busiest', 'busstop_used'])
        self.assertEqual(len(c['items_en']), 4)

    def test_the_vein_is_wired_everywhere_the_other_ranked_cards_are(self):
        self.assertIn('busstops', S.RANKED_CATS)
        self.assertIn('busstops', S.ORDERED_CATS)
        self.assertGreaterEqual(S.BUSSTOPS_COOLDOWN_DAYS, 3)
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('busstops', S.COOLDOWNS)  # cooled AND stamped through the one table
        self.assertIn('busstops', S.COOLDOWNS)
        self.assertIn('- "busstops" lines are', src)


class RailStationsCard(unittest.TestCase):
    """Seoul's four busiest Korail stations on the newest published day,
    from mainLineStationPer (daily, about a year of history, no date
    filter, newest first but not guaranteed). What would ship it wrong:
    an older day's rows folded in, a station outside Seoul (대전 outranks
    every Seoul station but one) reaching the card, 서울 reading as the city
    rather than the station, and an alighting figure taken for a boarding."""

    @staticmethod
    def _row(day, name, ride, goff):
        return {'opr_ymd': day, 'stn_nm': name, 'ride_nope': str(ride), 'goff_nope': str(goff)}

    ROWS = [_row.__func__('20260908', '서울', 49068, 48364), _row.__func__('20260908', '대전', 25167, 25000),
            _row.__func__('20260908', '용산', 17925, 17050), _row.__func__('20260908', '청량리', 7549, 7887),
            _row.__func__('20260908', '영등포', 7310, 6961), _row.__func__('20260908', '상봉', 381, 484),
            _row.__func__('20260908', '옥수', 32, 39),
            # The previous day, which must not leak in: it would put 청량리
            # above 용산 if summed.
            _row.__func__('20260907', '청량리', 90000, 1), _row.__func__('20260907', '서울', 1, 1)]

    def facts(self, rows=None):
        return korail_run(lambda: S.rail_stations_facts('KEY'), self.ROWS if rows is None else rows)

    def setUp(self):
        S.KORAIL_HISTORY = _Path(_tempfile.mkdtemp()) / 'korail_station_history.json'
        S._KORAIL_RUN.clear()

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('railstations', None)
        S._KORAIL_RUN.clear()

    def test_the_four_busiest_seoul_stations_on_the_newest_day_only(self):
        facts = self.facts()
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('Seoul Station', '49,068'), ('Yongsan', '17,925'),
                          ('Cheongnyangni', '7,549'), ('Yeongdeungpo', '7,310')])
        self.assertEqual([f['label_ko'] for f in facts], ['서울역', '용산역', '청량리역', '영등포역'])
        for f in facts:
            self.assertEqual(f['cat'], 'railstations'); self.assertTrue(f['pin'])
            self.assertEqual(f['place_en'], f['label_en']); self.assertEqual(f['unit'], 'people')
        # The shared-card keys (RankedVeinsOnACrowdCard): 8 September 2026 is a Tuesday.
        info = S.RANKED_CARD_INFO['railstations']
        self.assertEqual(info['cross_dateline_en'], 'Intercity rail boardings, Tuesday, September 8')
        self.assertEqual(info['cross_dateline_ko'], '9월 8일 (화요일) 열차 승차')
        self.assertEqual(info['cross_emoji'], '🚆')
        self.assertTrue(info['cross_note_en'].startswith('Ranked among Seoul’s 8 Korail stations. '))
        self.assertNotIn('four', info['cross_note_en'])
        self.assertTrue(info['cross_note_ko'].startswith('서울의 코레일 역 8곳 중 순위. '))

    def test_daejeon_never_reaches_a_seoul_card(self):
        self.assertNotIn('Daejeon', [f['label_en'] for f in self.facts()])

    def test_the_registry_carries_a_fixed_opener_dateline_and_note(self):
        self.facts()
        info = S.RANKED_CARD_INFO['railstations']
        self.assertEqual(info['opener_en'], 'Seoul’s railway stations')
        self.assertEqual(info['dateline_en'], 'Intercity rail boardings on September 8')
        self.assertEqual(info['dateline_ko'], '9월 8일 열차 승차')
        self.assertEqual(info['day_en'], 'September 8')
        self.assertEqual(info['note_en'], 'The four busiest of Seoul’s 8 Korail stations. '
                                          'Korail trains only, KTX to Mugunghwa; SRT is a separate operator. '
                                          'September 8 is the latest date for which data is available.')
        self.assertEqual(info['note_ko'], '서울의 코레일 역 8곳 중 승차가 많은 네 곳. '
                                          '코레일 열차 기준(KTX~무궁화호), SRT는 별도 운영사. '
                                          '9월 8일은 데이터가 공개된 가장 최근 날짜.')
        # The count is the roster's, whether or not every station had service.
        self.assertEqual(len(S.KORAIL_SEOUL_STATIONS), 8)
        self.assertNotIn('map_pins', info); self.assertNotIn('map_routes', info)

    def test_fewer_than_three_seoul_stations_withholds(self):
        rows = [r for r in self.ROWS if r['stn_nm'] in ('서울', '대전', '용산')]
        self.assertEqual(self.facts(rows), [])
        self.assertNotIn('railstations', S.RANKED_CARD_INFO)

    def test_an_empty_or_broken_feed_withholds_quietly(self):
        self.assertEqual(self.facts([]), [])
        S._KORAIL_RUN.clear()
        self.assertEqual(self.facts([{'stn_nm': '서울', 'ride_nope': '1'}]), [])   # no day at all

    def test_seoul_is_the_station_not_the_city(self):
        self.assertEqual(S.rail_station_en('서울'), 'Seoul Station')
        self.assertEqual(S.rail_station_en('용산'), 'Yongsan')
        self.assertIsNone(S.rail_station_en('없는역'))

    def test_the_card_composes_with_bold_names_no_line_emoji_and_the_train(self):
        pool = self.facts()
        sel = {'opener_en': 'x', 'opener_ko': 'x', 'opener_emoji': '🚗',
               'picks': [{'id': f['id']} for f in pool]}
        c = S.compose(sel, pool)
        self.assertTrue(all(l['emoji'] == '' for l in c['lines']))
        self.assertEqual([l.get('emph_en') for l in c['lines']],
                         ['Seoul Station', 'Yongsan', 'Cheongnyangni', 'Yeongdeungpo'])
        self.assertRegex(c['dateline_en'], r'^Intercity rail boardings on (Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), September 8$')
        self.assertEqual(c['note_en'], S.RAILSTATIONS_NOTE_EN
                         + ' September 8 is the latest date for which data is available.')
        self.assertEqual(c['opener']['emoji'], '🚆')
        self.assertIn('korail.com', c['src_en'] if isinstance(c.get('src_en'), str) else str(c))

    def test_the_vein_is_wired_everywhere_the_other_ranked_cards_are(self):
        self.assertIn('railstations', S.RANKED_CATS)
        self.assertIn('railstations', S.ORDERED_CATS)
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('railstations', S.COOLDOWNS)  # cooled AND stamped through the one table
        self.assertIn('railstations', S.COOLDOWNS)
        self.assertIn('- "railstations" lines are', src)
        self.assertIn("uses_korail = bool({'railstations', 'seoulstation', 'railcommuter'} & cats)", src)


def korail_run(fn, rows, calls=None):
    """Run fn() with subprocess.run stubbed to serve `rows` for page 1 of
    mainLineStationPer and nothing for any other page or operation."""
    import subprocess as real_subprocess

    def run(cmd, **kw):
        url = cmd[-1]
        if calls is not None:
            calls.append(url)
        items = list(rows) if ('mainLineStationPer' in url and 'pageNo=1&' in url) else []
        return types.SimpleNamespace(stdout=json.dumps({'response': {'body': {'items': {'item': items}}}}),
                                     returncode=0)
    S.subprocess.run = run
    try:
        return fn()
    finally:
        S.subprocess.run = real_subprocess.run


class SeoulStationCard(unittest.TestCase):
    """One station, one day, against its own typical same weekday, with the
    baseline read from korail_station_history.json so it outlives the
    feed's year. What would ship it wrong: a baseline of the wrong weekday,
    a stale day from the file posted as new after a failed fetch, and a
    history that never learns a day the feed revised."""

    @staticmethod
    def _row(day, name, ride, goff):
        return {'opr_ymd': day, 'stn_nm': name, 'ride_nope': str(ride), 'goff_nope': str(goff)}

    # The feed: Tuesday 8 September plus the two Tuesdays before it and a
    # Wednesday that must not enter the baseline.
    ROWS = [_row.__func__('20260908', '서울', 49068, 48364), _row.__func__('20260908', '용산', 1, 1),
            _row.__func__('20260901', '서울', 50000, 50000), _row.__func__('20260825', '서울', 54000, 54000),
            _row.__func__('20260902', '서울', 90000, 90000)]
    # The file: four older Tuesdays the feed no longer serves, and a stale
    # value for 25 August that the feed's 108,000 must replace.
    FILE = {'days': {'20260818': {'서울': [60000, 60000]}, '20260811': {'서울': [61000, 61000]},
                     '20260804': {'서울': [62000, 62000]}, '20260728': {'서울': [63000, 63000]},
                     '20260825': {'서울': [1, 1]}}}

    def setUp(self):
        S.KORAIL_HISTORY = _Path(_tempfile.mkdtemp()) / 'korail_station_history.json'
        S.KORAIL_HISTORY.write_text(json.dumps(self.FILE))
        S._KORAIL_RUN.clear()
        # The holiday names live in the bus history file's cache; a fresh
        # one per test, seeded so no test reaches nager.at.
        self._bus_history = S.BUS_HISTORY
        S.BUS_HISTORY = _Path(_tempfile.mkdtemp()) / 'bus_route_history.json'
        S.BUS_HISTORY.write_text(json.dumps({'holiday_names': {'2026': {
            '20260925': ['추석', 'Chuseok'], '20260817': ['광복절', 'Liberation Day']}}}))

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('seoulstation', None)
        S._KORAIL_RUN.clear()
        S.BUS_HISTORY = self._bus_history

    def facts(self, rows=None, calls=None):
        return korail_run(lambda: S.seoul_station_facts('KEY'), self.ROWS if rows is None else rows, calls)

    def test_the_four_lines_and_the_typical_tuesday_from_file_and_feed_together(self):
        facts = self.facts()
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('Boarded', '49,068'), ('Got off', '48,364'), ('Passengers', '97,432'),
                          ('A typical Tuesday', '121,000')])
        # Six prior Tuesdays: 100,000 and 108,000 from the feed, 120,000,
        # 122,000, 124,000 and 126,000 from the file; the Wednesday is out.
        # Median of the six is 121,000; of the feed's two alone, 104,000.
        self.assertEqual([f['label_ko'] for f in facts], ['승차', '하차', '이용객', '평소 화요일'])
        for f in facts:
            self.assertEqual(f['cat'], 'seoulstation'); self.assertTrue(f['pin'])

    def test_the_registry_carries_the_fixed_opener_the_day_and_the_note(self):
        self.facts()
        info = S.RANKED_CARD_INFO['seoulstation']
        self.assertEqual(info['opener_en'], 'Seoul Station')
        # The masthead carries the day of the week, his call, 13 September
        # 2026; the footnote below keeps the bare date.
        self.assertEqual(info['dateline_en'], 'Tuesday, September 8')
        self.assertEqual(info['note_en'], 'Typical: the median of the previous 6 Tuesdays. '
                                          'Korail trains only; SRT is a separate operator. '
                                          'September 8 is the latest date for which data is available.')
        self.assertEqual(info['note_ko'], '평소: 이전 화요일 6회의 중앙값. 코레일 열차 기준, SRT는 별도 운영사. '
                                          '9월 8일은 데이터가 공개된 가장 최근 날짜.')

    def test_the_four_lines_carry_a_fixed_icon_each(self):
        self.facts()
        info = S.RANKED_CARD_INFO['seoulstation']
        self.assertEqual(info['line_emoji']['Boarded'], '⬆️')
        self.assertEqual(info['line_emoji']['Got off'], '⬇️')
        self.assertEqual(info['line_emoji']['Passengers'], '👥')
        # A typical Tuesday et al: a closed set of seven, one per weekday,
        # never hand-listed drift from WEEKDAY_NAMES_EN.
        for wd in S.WEEKDAY_NAMES_EN:
            self.assertEqual(info['line_emoji'][f'A typical {wd}'], '📊')

    def test_the_feed_wins_and_the_file_learns_the_day(self):
        self.facts()
        h = json.loads(S.KORAIL_HISTORY.read_text())['days']
        self.assertEqual(h['20260825']['서울'], [54000, 54000])   # revised over the stale 1
        self.assertEqual(h['20260908']['용산'], [1, 1])           # every station is kept
        self.assertEqual(h['20260728']['서울'], [63000, 63000])   # older days untouched

    def test_a_failed_fetch_withholds_even_with_a_full_file(self):
        before = S.KORAIL_HISTORY.read_text()
        self.assertEqual(self.facts(rows=[]), [])
        self.assertNotIn('seoulstation', S.RANKED_CARD_INFO)
        self.assertEqual(S.KORAIL_HISTORY.read_text(), before)   # nothing written on a failed fetch

    def test_too_few_prior_same_weekdays_withholds(self):
        S.KORAIL_HISTORY.write_text('{}')
        S._KORAIL_RUN.clear()
        self.assertEqual(self.facts(), [])   # only the feed's two Tuesdays

    def test_one_fetch_serves_both_korail_station_cards(self):
        calls = []
        korail_run(lambda: (S.rail_stations_facts('KEY'), S.seoul_station_facts('KEY')), self.ROWS, calls)
        # Page 1 serves rows and page 2 comes back empty, so one fetch is
        # two calls; a second fetch for the second card would make it four.
        self.assertEqual(sum('mainLineStationPer' in c for c in calls), 2)

    def test_the_card_composes_bold_labels_each_with_its_own_icon_and_the_train(self):
        pool = self.facts()
        sel = {'opener_en': 'x', 'opener_ko': 'x', 'opener_emoji': '🚗',
               'picks': [{'id': f['id']} for f in pool]}
        c = S.compose(sel, pool)
        self.assertEqual([l['emoji'] for l in c['lines']], ['⬆️', '⬇️', '👥', '📊'])
        self.assertTrue(all(l.get('bold') for l in c['lines']))
        self.assertEqual([l['label_en'] for l in c['lines']],
                         ['Boarded', 'Got off', 'Passengers', 'A typical Tuesday'])
        self.assertEqual(c['dateline_en'], 'Tuesday, September 8')
        self.assertEqual(c['opener']['emoji'], '🚆')
        self.assertIn('korail.com', c['src_en'])

    def test_the_vein_is_wired_everywhere_the_other_ranked_cards_are(self):
        self.assertIn('seoulstation', S.RANKED_CATS)
        self.assertIn('seoulstation', S.ORDERED_CATS)
        self.assertGreaterEqual(S.SEOULSTATION_COOLDOWN_DAYS, 7)
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('seoulstation', S.COOLDOWNS)  # cooled AND stamped through the one table
        self.assertIn('seoulstation', S.COOLDOWNS)
        self.assertIn('- "seoulstation" lines are', src)
        self.assertIn("'seoulstation', 'railcommuter'} & cats", src)

    def test_a_holiday_is_named_on_the_dateline_in_his_wording(self):
        # Friday 25 September 2026, Chuseok, with three prior Fridays.
        rows = [self._row('20260925', '서울', 76119, 44605), self._row('20260918', '서울', 1, 1),
                self._row('20260911', '서울', 1, 1), self._row('20260904', '서울', 1, 1)]
        self.facts(rows=rows)
        info = S.RANKED_CARD_INFO['seoulstation']
        self.assertEqual(info['dateline_en'], 'September 25 was a holiday, Chuseok')
        self.assertEqual(info['dateline_ko'], '9월 25일 추석')
        self.assertEqual(info['day_en'], 'September 25')   # the bare day stays for the registry
        # The shared-card subhead names the station and keeps the holiday.
        self.assertEqual(info['cross_dateline_en'], 'Seoul Station on Chuseok, September 25')
        self.assertEqual(info['cross_dateline_ko'], '서울역, 9월 25일 추석')
        c = S.compose({'opener_en': 'x', 'opener_ko': 'x', 'picks': [{'id': f'railss_{k}'} for k in
                       ('boarded', 'alighted', 'total', 'typical')]}, self.facts(rows=rows))
        self.assertEqual(c['dateline_en'], 'September 25 was a holiday, Chuseok')
        self.assertEqual(c['dateline_ko'], '9월 25일 추석')

    def test_an_ordinary_day_and_a_failed_holiday_lookup_both_show_the_plain_date(self):
        # "Plain date" now means the day-of-week-prefixed masthead (his
        # call, 13 September 2026), as against the holiday sentence in
        # test_a_holiday_is_named_on_the_dateline_in_his_wording above.
        self.facts()
        self.assertEqual(S.RANKED_CARD_INFO['seoulstation']['dateline_en'], 'Tuesday, September 8')
        S._KORAIL_RUN.clear()
        S.BUS_HISTORY.write_text('{}')     # no cache; the stubbed curl serves no holiday rows
        self.facts()
        self.assertEqual(S.RANKED_CARD_INFO['seoulstation']['dateline_en'], 'Tuesday, September 8')
        self.assertEqual(S.RANKED_CARD_INFO['seoulstation']['dateline_ko'], '9월 8일 (화요일)')
        self.assertEqual(S.RANKED_CARD_INFO['seoulstation']['cross_dateline_en'],
                         'Seoul Station, Tuesday, September 8')
        self.assertEqual(S.RANKED_CARD_INFO['seoulstation']['cross_dateline_ko'], '서울역, 9월 8일 (화요일)')

    def test_nothing_of_this_class_is_held(self):
        # seoulstation was held and released on 11 September 2026.
        self.assertNotIn('seoulstation', S.HELD_CATS)


class StationGapCard(unittest.TestCase):
    """One station, both directions: the day's widest |off - on|, summed
    per station, inside Seoul, both figures published, the larger first.
    What would ship it wrong: a ratio handing the card to a tiny halt, a
    Gyeonggi station winning, a per-row reading missing the sum, and a
    feed that dropped the off column reading every station as pure
    boardings."""

    MASTER = StationsVein.MASTER
    STOP_ROWS = StationsVein.STOP_ROWS
    BUS_ROWS = BusRoutesVein.FIVE_ROUTES

    def _row(self, line, name, on, off):
        return {'SBWY_ROUT_LN_NM': line, 'SBWY_STNS_NM': name, 'GTON_TNOPE': str(on), 'GTOFF_TNOPE': str(off)}

    def rows(self):
        return [self._row('2호선', '강남', 50000, 52000),          # gap 2,000
                self._row('1호선', '서울역', 30000, 20000),         # 서울역 summed: on 55,000, off 47,000 -> 8,000
                self._row('4호선', '서울역', 25000, 27000),
                self._row('2호선', '잠실(송파구청)', 40000, 61000),  # 잠실 summed: 60,000 / 81,000 -> 21,000
                self._row('8호선', '잠실', 20000, 20000),
                self._row('3호선', '옥수', 50, 500),                # ratio 10x but a gap of 450
                self._row('경의선', '임진강', 9, 99999)]             # outside Seoul, never counts

    def _facts(self, sub_rows=None, state=None):
        S.BUS_HISTORY = _Path(_tempfile.mkdtemp()) / 'bus_route_history.json'
        payloads = {'CardSubwayStatsNew': ok('CardSubwayStatsNew', sub_rows or self.rows()),
                    'CardBusStatisticsServiceNew': ok('CardBusStatisticsServiceNew', self.BUS_ROWS),
                    'subwayStationMaster': ok('subwayStationMaster', self.MASTER),
                    'busStopLocationXyInfo': ok('busStopLocationXyInfo', self.STOP_ROWS)}
        with Stub(payloads):
            return S.transport_facts('unused-key', state if state is not None else {})

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('stationgap', None)

    def gap(self, facts):
        return [f for f in facts if f['cat'] == 'stationgap']

    def test_the_widest_absolute_gap_summed_per_station_larger_figure_first(self):
        g = self.gap(self._facts())
        self.assertEqual([(f['label_en'], f['value_en']) for f in g],
                         [('Got off at Jamsil', '81,000'), ('Got on at Jamsil', '60,000')])
        self.assertEqual([f['label_ko'] for f in g], ['잠실 하차', '잠실 승차'])
        for f in g:
            self.assertTrue(f['pin']); self.assertEqual(f['place_en'], 'Jamsil'); self.assertEqual(f['unit'], 'people')

    def test_boardings_lead_when_more_got_on(self):
        rows = [r for r in self.rows() if not r['SBWY_STNS_NM'].startswith('잠실')] + [
            self._row('2호선', '잠실', 90000, 30000)]
        g = self.gap(self._facts(rows))
        self.assertEqual([f['label_en'] for f in g], ['Got on at Jamsil', 'Got off at Jamsil'])

    def test_a_gyeonggi_station_and_a_ratio_never_win(self):
        rows = [r for r in self.rows() if not r['SBWY_STNS_NM'].startswith('잠실')]
        g = self.gap(self._facts(rows))
        self.assertEqual(g[0]['place_en'], 'Seoul Station')    # 8,000 beats 옥수's 450 and 임진강 is out

    def test_a_feed_without_the_off_column_withholds(self):
        rows = [{k: v for k, v in r.items() if k != 'GTOFF_TNOPE'} for r in self.rows()]
        facts = self._facts(rows)
        self.assertEqual(self.gap(facts), [])
        self.assertNotIn('stationgap', S.RANKED_CARD_INFO)
        self.assertTrue([f for f in facts if f['cat'] == 'stations'])   # the stations card is untouched

    def test_the_registry_carries_the_fixed_opener_the_day_and_the_note(self):
        self._facts()
        info = S.RANKED_CARD_INFO['stationgap']
        self.assertEqual(info['opener_en'], 'Seoul’s subway, one station')
        # The masthead carries the day of the week, his call, 13 September
        # 2026; the footnote below keeps the bare date (STATION_DAY).
        self.assertEqual(info['dateline_en'], S.en_date_dow(S._day_dt(S.STATION_MAP_INFO['day'])))
        self.assertEqual(info['note_en'], S.STATIONGAP_NOTE_EN
                         + f" {S.STATION_DAY['en']} is the latest date for which data is available.")
        # The shared-card keys (RankedVeinsOnACrowdCard): the same bare day, a subway glyph.
        self.assertEqual(info['cross_dateline_en'], info['dateline_en'])
        self.assertEqual(info['cross_dateline_ko'], info['dateline_ko'])
        self.assertEqual(info['cross_emoji'], '🚇')

    def test_a_same_day_cache_without_the_gap_rule_is_refetched(self):
        with Stub({'CardSubwayStatsNew': ok('CardSubwayStatsNew', self.rows())}):
            day = S._latest_daily('unused-key', 'CardSubwayStatsNew', True)[0]
        stale = {'transport_cache': {'date': day, 'sub_total': 1, 'bus_total': 1, 'busiest_st': 'x',
                                     'busiest_v': 1, 'quietest_st': 'y', 'quietest_v': 1,
                                     'bus_rank_rule': S.BUS_RANK_RULE, 'st_rule': S.STATION_RANK_RULE,
                                     'stop_rule': S.BUSSTOP_RANK_RULE, 'st_ranked': [], 'st_bottom': None}}
        self.assertTrue(self.gap(self._facts(state=stale)), 'stale cache was served')

    def test_the_card_composes_as_a_two_line_card_with_the_subway_emoji(self):
        pool = self.gap(self._facts())
        sel = {'opener_en': 'x', 'opener_ko': 'x', 'opener_emoji': '🚌',
               'picks': [{'id': pool[0]['id']}]}          # one pick: the other line is completed
        c = S.compose(sel, pool)
        self.assertEqual([l['label_en'] for l in c['lines']], ['Got off at Jamsil', 'Got on at Jamsil'])
        self.assertEqual([l['emph_en'] for l in c['lines']], ['Jamsil', 'Jamsil'])
        self.assertTrue(all(l['emoji'] == '' for l in c['lines']))
        self.assertEqual(c['opener']['emoji'], '🚇')
        self.assertTrue(c['note_en'].startswith(S.STATIONGAP_NOTE_EN + ' '), c['note_en'])
        self.assertTrue(c['note_en'].endswith(' is the latest date for which data is available.'))

    def test_the_vein_is_wired_everywhere_the_other_two_line_cards_are(self):
        self.assertIn('stationgap', S.RANKED_CATS)
        self.assertIn('stationgap', S.TWO_LINE_CATS)
        self.assertIn('stationgap', S.ORDERED_CATS)
        self.assertGreaterEqual(S.STATIONGAP_COOLDOWN_DAYS, 7)
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('stationgap', S.COOLDOWNS)  # cooled AND stamped through the one table
        self.assertIn('stationgap', S.COOLDOWNS)
        self.assertIn('- "stationgap" lines are', src)


class AirVeinFourLines(unittest.TestCase):
    """air_facts() carried two lines until 11 Sep 2026 and so sat under
    STARVE_MIN_FACTS for ever: it could never lead a card. Two more come off
    the same rows. What would ship them wrong: a monitor under maintenance
    (점검중 readings, no grade) reaching either end of the spread or the
    count, and a feed with no grades printing a count of nothing."""

    def rows(self):
        return [{'MSRSTN_NM': '종로구', 'FPM': '7', 'PM': '17', 'CAI_GRD': '좋음'},
                {'MSRSTN_NM': '강남구', 'FPM': '12', 'PM': '30', 'CAI_GRD': '보통'},
                {'MSRSTN_NM': '마포구', 'FPM': '2', 'PM': '9', 'CAI_GRD': '좋음'},
                {'MSRSTN_NM': '송파구', 'FPM': '점검중', 'PM': '점검중', 'CAI_GRD': ''}]

    def facts(self, rows=None):
        with Stub({'ListAirQualityByDistrictService': ok('ListAirQualityByDistrictService',
                                                        self.rows() if rows is None else rows)}):
            return {f['id']: f for f in S.air_facts('unused-key')}

    def test_four_lines_from_one_fetch(self):
        by = self.facts()
        self.assertEqual(set(by), {'air_monitors', 'air_worst', 'air_best', 'air_good', 'air_pm10'})
        self.assertEqual(by['air_pm10']['label_en'], 'Worst PM10 (Gangnam-gu)')
        self.assertEqual(by['air_pm10']['value_en'], '30 µg/m³')
        self.assertEqual(S.AIR_NOW['emoji'], '🟡')          # the worst grade present is 보통
        self.assertGreaterEqual(len(by), S.STARVE_MIN_FACTS)
        self.assertEqual(by['air_monitors']['value_en'], '3')          # 점검중 is not reporting
        self.assertEqual(by['air_worst']['label_en'], 'Worst PM2.5 (Gangnam-gu)')
        self.assertEqual(by['air_best']['label_en'], 'Cleanest PM2.5 (Mapo-gu)')
        self.assertEqual(by['air_best']['value_en'], '2 µg/m³')
        self.assertEqual(by['air_best']['label_ko'], '초미세먼지가 가장 낮은 곳 (마포구)')

    def test_the_good_count_is_of_graded_districts_only(self):
        by = self.facts()
        self.assertEqual(by['air_good']['value_en'], '2 of 3')     # the ungraded monitor is out of both
        self.assertEqual(by['air_good']['value_ko'], '3곳 중 2곳')
        self.assertTrue(by['air_good']['pin'])

    def test_a_bad_day_adds_the_bad_count_and_turns_the_title_orange_or_red(self):
        rows = self.rows()
        rows[1]['CAI_GRD'] = '나쁨'
        by = self.facts(rows)
        self.assertEqual(by['air_bad']['value_en'], '1 of 3')
        self.assertEqual(by['air_bad']['label_ko'], '대기질 등급이 “나쁨” 이상인 자치구')
        self.assertEqual(S.AIR_NOW['emoji'], '🟠')
        rows[0]['CAI_GRD'] = '매우나쁨'
        by = self.facts(rows)
        self.assertEqual(by['air_bad']['value_en'], '2 of 3')
        self.assertEqual(S.AIR_NOW['emoji'], '🔴')
        self.assertNotIn('air_bad', self.facts())       # a clean day carries no bad line

    def test_an_all_air_card_carries_the_scale(self):
        pool = list(self.facts().values())
        sel = {'opener_en': 'x', 'opener_ko': 'x', 'picks': [{'id': f['id']} for f in pool]}
        c = S.compose(sel, pool)
        self.assertEqual(c['note_en'], 'PM2.5: good to 15, bad from 36; PM10: good to 30, bad from 81 µg/m³')
        self.assertEqual(c['note_ko'], '초미세먼지: 15까지 좋음, 36부터 나쁨; 미세먼지: 30까지 좋음, 81부터 나쁨 (µg/m³)')
        # The branch is `cats == {'air'}`: a mixed card never reaches it.
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn("    elif cats == {'air'}:", src)

    def test_no_grades_means_no_count_line(self):
        rows = [{k: v for k, v in r.items() if k != 'CAI_GRD'} for r in self.rows()]
        by = self.facts(rows)
        self.assertNotIn('air_good', by)
        self.assertIn('air_best', by)

    def test_an_all_air_card_takes_his_fixed_opener(self):
        self.assertEqual(S.FIXED_OPENERS['air'], ('Seoul’s air quality, right now', '지금 서울의 대기질'))
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn("for cat, (op_en, op_ko) in FIXED_OPENERS.items():", src)
        # Only an ALL-air card: the check is on every pick's category.
        self.assertIn("all(by_cat.get(p.get('id')) == cat for p in sel['picks'])", src)

    def test_a_failed_read_is_no_lines_and_the_archive_reader_agrees(self):
        with Stub({'ListAirQualityByDistrictService': RuntimeError('down')}):
            self.assertEqual(S.air_facts('unused-key'), [])
            self.assertIsNone(S.air_readings('unused-key'))
        with Stub({'ListAirQualityByDistrictService': ok('ListAirQualityByDistrictService', self.rows())}):
            self.assertEqual(sorted(S.air_readings('unused-key')), [('강남구', 12.0), ('마포구', 2.0), ('종로구', 7.0)])


class WxDayCard(unittest.TestCase):
    """Yesterday's readings as their own card. Inside the weather vein they
    never posted once (the selector picks one frame and always picked the
    fifty-year one), so the rain line could never fire. What would ship it
    wrong: a blank rain field read as missing rather than as none, a row
    with no temperatures, and the weather vein still offering the old
    yesterday lines beside this card."""

    def wx(self, row):
        import subprocess as real_subprocess

        def run(cmd, **kw):
            items = [row] if (row and 'AsosDalyInfoService' in cmd[-1]) else []
            body = {'response': {'body': {'items': {'item': items} if items else ''}}}
            return types.SimpleNamespace(stdout=json.dumps(body), returncode=0)
        S.subprocess.run = run
        try:
            return S.wx_day_facts('KEY')
        finally:
            S.subprocess.run = real_subprocess.run

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('wxday', None)

    def test_a_dry_day_reads_none_not_missing(self):
        facts = self.wx({'tm': '2026-09-10', 'maxTa': '21.5', 'minTa': '15.8', 'avgTa': '18.4', 'sumRn': ''})
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('High', '21.5°C (71°F)'), ('Low', '15.8°C (60°F)'),
                          ('Rain', 'None')])   # no sunshine field: no line
        self.assertEqual([(f['label_ko'], f['value_ko']) for f in facts],
                         [('최고기온', '21.5°C'), ('최저기온', '15.8°C'), ('강수량', '없음')])
        self.assertTrue(all(f['pin'] and f['cat'] == 'wxday' for f in facts))

    def test_sunshine_always_and_snow_only_when_it_fell(self):
        facts = self.wx({'tm': 'x', 'maxTa': '-2.1', 'minTa': '-8.4', 'avgTa': '-5.0', 'sumRn': '4.2',
                         'sumSsHr': '1.3', 'ddMefs': '3.5', 'avgTca': '9.5'})
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts[2:]],
                         [('Rain', '4.2mm'), ('Sunshine', '1.3 hours'), ('Snow', '3.5cm')])
        self.assertEqual([(f['label_ko'], f['value_ko']) for f in facts[3:]],
                         [('일조시간', '1.3시간'), ('신적설', '3.5cm')])
        self.assertEqual(S.RANKED_CARD_INFO['wxday']['emoji'], '🌨')
        facts = self.wx({'tm': 'x', 'maxTa': '21.5', 'minTa': '15.8', 'avgTa': '18.4', 'sumRn': '',
                         'sumSsHr': '11.0', 'ddMefs': ''})
        self.assertEqual([f['label_en'] for f in facts], ['High', 'Low', 'Rain', 'Sunshine'])

    def test_no_average_line_even_when_the_row_carries_one(self):
        # His call, 12 September 2026: the average was cut from the card.
        facts = self.wx({'tm': 'x', 'maxTa': '21.5', 'minTa': '15.8', 'avgTa': '18.4', 'sumRn': ''})
        self.assertNotIn('Average', [f['label_en'] for f in facts])
        self.assertNotIn('평균기온', [f['label_ko'] for f in facts])
        self.assertNotIn('Average', S.RANKED_CARD_INFO['wxday']['line_emoji'])

    def test_a_wet_day_carries_the_millimetres(self):
        facts = self.wx({'tm': '2026-09-01', 'maxTa': '27.0', 'minTa': '21.0', 'avgTa': '23.5', 'sumRn': '23.1'})
        self.assertEqual(facts[-1]['value_en'], '23.1mm')
        self.assertEqual(facts[-1]['value_ko'], '23.1mm')

    def test_the_registry_carries_the_fixed_opener_the_date_and_the_station_note(self):
        self.wx({'tm': 'x', 'maxTa': '21.5', 'minTa': '15.8', 'avgTa': '', 'sumRn': '0.0'})
        info = S.RANKED_CARD_INFO['wxday']
        self.assertEqual(info['opener_en'], 'Seoul’s weather yesterday')
        yday = S.datetime.now(S.SEOUL_TZ).date() - S.timedelta(days=1)
        # The masthead carries the day of the week, his call, 13 September
        # 2026 (see en_date_dow()).
        self.assertEqual(info['dateline_en'], S.en_date_dow(yday))
        self.assertIn('observing since 1907', info['note_en'])
        # wxday is always yesterday's reading, which is as fresh as a date
        # can possibly be, so the "is the latest date" sentence never
        # applies here: his call, 13 September 2026. See LatestNote.
        self.assertNotIn('is the latest date', info['note_en'])

    def test_no_row_or_no_temperatures_withholds(self):
        self.assertEqual(self.wx(None), [])
        self.assertEqual(self.wx({'tm': 'x', 'maxTa': '', 'minTa': '15.8', 'sumRn': '1.0'}), [])
        self.assertNotIn('wxday', S.RANKED_CARD_INFO)

    def test_each_line_carries_its_own_emoji_and_no_other_ranked_card_does(self):
        pool = self.wx({'tm': 'x', 'maxTa': '21.5', 'minTa': '15.8', 'avgTa': '18.4', 'sumRn': ''})
        sel = {'opener_en': 'x', 'opener_ko': 'x', 'opener_emoji': '🚗',
               'picks': [{'id': f['id'], 'emoji': '🎉'} for f in pool]}   # the selector's are ignored
        c = S.compose(sel, pool)
        self.assertEqual([l['emoji'] for l in c['lines']], ['🔺', '🔻', '🌧'])
        self.assertEqual(c['opener']['emoji'], '🌤')     # the fixture row has no cloud field
        # A registry entry without line_emoji still strips, as before.
        S.RANKED_CARD_INFO['wxday'].pop('line_emoji')
        c = S.compose(sel, pool)
        self.assertEqual([l['emoji'] for l in c['lines']], ['', '', ''])

    def test_the_title_emoji_is_the_days_weather_from_the_rows_own_fields(self):
        e = S.wx_day_emoji
        self.assertEqual(e({'sumRn': '34.8', 'avgTca': '10.0'}), '🌧')     # 31 Aug 2026
        self.assertEqual(e({'sumRn': '', 'avgTca': '1.3'}), '☀️')          # 8 Sep
        self.assertEqual(e({'sumRn': '', 'avgTca': '7.1'}), '⛅')          # 10 Sep
        self.assertEqual(e({'sumRn': '0.0', 'avgTca': '9.9'}), '☁️')       # 30 Aug, a trace is not rain
        self.assertEqual(e({'sumRn': '0.3', 'avgTca': '6.3'}), '⛅')       # 2 Sep, likewise
        self.assertEqual(e({'sumRn': '5.0', 'avgTca': '10.0', 'ddMefs': '3.0'}), '🌨')
        self.assertEqual(e({'sumRn': ''}), '🌤')                           # no cloud field
        pool = self.wx({'tm': 'x', 'maxTa': '21.5', 'minTa': '15.8', 'avgTa': '18.4', 'sumRn': '', 'avgTca': '7.1'})
        sel = {'opener_en': 'x', 'opener_ko': 'x', 'opener_emoji': '🚗', 'picks': [{'id': f['id']} for f in pool]}
        self.assertEqual(S.compose(sel, pool)['opener']['emoji'], '⛅')

    def test_the_weather_vein_no_longer_offers_yesterday_lines(self):
        src = open(S.__file__, encoding='utf-8').read()
        self.assertNotIn("fact('wx_yday_hi'", src)
        self.assertNotIn("Rain on Seoul yesterday", src)

    def test_the_vein_is_wired_everywhere_the_other_ranked_cards_are(self):
        self.assertIn('wxday', S.RANKED_CATS)
        self.assertIn('wxday', S.ORDERED_CATS)
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('wxday', S.COOLDOWNS)  # cooled AND stamped through the one table
        self.assertIn('wxday', S.COOLDOWNS)
        self.assertIn('- "wxday" lines are', src)
        self.assertIn("uses_kma = bool({'weather', 'river', 'wxday', 'seasonal'} & cats)", src)


class WxRainToDate(unittest.TestCase):
    """Rain so far this month and this year on the wxday card, summed from
    the daily rows (his call, 14 November 2026). What would ship it wrong: a
    missing day summed as a dry one, another station's row, a blank read as
    anything but 0, and a line that only repeats another (the month line on
    the 1st, the year line in January)."""

    REAL_SELECT = staticmethod(S.select)

    def setUp(self):
        # Never the live saved copy: these tests feed made-up answers.
        import pathlib
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, S, 'WX_NORMALS_SAVED', S.WX_NORMALS_SAVED)
        self.addCleanup(setattr, S, 'DRY_RUN', S.DRY_RUN)
        S.WX_NORMALS_SAVED = pathlib.Path(tmp.name) / 'wx_rain_normals.json'
        S.DRY_RUN = False
        self.slept = []
        self.addCleanup(setattr, S.time, 'sleep', S.time.sleep)
        S.time.sleep = self.slept.append

    def run_with(self, yday, rows):
        real = S._wx_rows
        S._wx_rows = lambda key, start, end, rows_=None, **kw: rows
        try:
            return S.wx_rain_to_date('KEY', yday)
        finally:
            S._wx_rows = real

    def year(self, yday, rain=lambda d: ''):
        d, out = S.date(yday.year, 1, 1), []
        while d <= yday:
            out.append({'tm': f'{d:%Y-%m-%d}', 'stnId': '108', 'sumRn': rain(d)})
            d += S.timedelta(days=1)
        return out

    def test_month_and_year_sums_with_blanks_as_dry(self):
        yday = S.date(2026, 11, 13)
        rows = self.year(yday, lambda d: '1.5' if d.day == 5 else ('0.0' if d.day == 6 else ''))
        self.assertEqual(self.run_with(yday, rows),
                         [('wxday_rain_month', 'Rain so far in November', '11월 누적 강수량', 1.5),
                          ('wxday_rain_year', 'Rain so far in 2026', '2026년 누적 강수량', 16.5)])

    def test_no_answer_is_asked_again_but_a_missing_day_is_not(self):
        # His call, 1 January 2027.
        yday = S.date(2026, 11, 13)
        good, calls, real = self.year(yday, lambda d: '1.0'), [], S._wx_rows

        def run(*answers):
            calls.clear()
            self.slept.clear()
            left = list(answers)
            S._wx_rows = lambda *a, **k: calls.append(1) or left.pop(0)
            try:
                return S.wx_rain_to_date('KEY', yday)
            finally:
                S._wx_rows = real
        self.assertEqual(len(run([], [], good)), 2)
        self.assertEqual((len(calls), self.slept), (3, [5, 10]))
        self.assertEqual(run([], [], []), [])
        self.assertEqual(len(calls), 3)
        self.assertEqual(run(good[:-1]), [])
        self.assertEqual((len(calls), self.slept), (1, []))

    def test_a_year_of_rows_gets_longer_to_arrive_than_a_day(self):
        seen, real = [], S._curl
        S._curl = lambda url, timeout=30, **k: seen.append(timeout) or ''
        try:
            S._wx_rows('KEY', '20260101', '20261231', rows=366)
            S._wx_rows('KEY', '20261231', '20261231')
        finally:
            S._curl = real
        self.assertEqual(seen, [90, 30])

    def test_so_far_goes_once_the_month_or_the_year_is_over(self):
        # His call, 1 January 2027.
        def labels(*ymd):
            yday = S.date(*ymd)
            return [t[1] for t in self.run_with(yday, self.year(yday))]
        self.assertEqual(labels(2026, 12, 31), ['Rain in December', 'Rain in 2026'])
        self.assertEqual(labels(2026, 12, 30), ['Rain so far in December', 'Rain so far in 2026'])
        self.assertEqual(labels(2026, 11, 30), ['Rain in November', 'Rain so far in 2026'])
        self.assertEqual(labels(2027, 1, 31), ['Rain in January'])
        self.assertEqual(labels(2027, 2, 28), ['Rain in February', 'Rain so far in 2027'])
        self.assertEqual(labels(2028, 2, 28), ['Rain so far in February', 'Rain so far in 2028'])

    def test_a_missing_day_or_another_station_drops_both_lines(self):
        yday = S.date(2026, 11, 13)
        rows = self.year(yday, lambda d: '2.0')
        self.assertEqual(self.run_with(yday, rows[:-1]), [])
        rows[40]['stnId'] = '112'
        self.assertEqual(self.run_with(yday, rows), [])
        self.assertEqual(self.run_with(yday, []), [])

    def test_no_month_line_on_the_first_and_no_year_line_in_january(self):
        self.assertEqual([t[0] for t in self.run_with(S.date(2026, 11, 1), self.year(S.date(2026, 11, 1)))],
                         ['wxday_rain_year'])
        self.assertEqual([t[0] for t in self.run_with(S.date(2026, 1, 9), self.year(S.date(2026, 1, 9)))],
                         ['wxday_rain_month'])
        self.assertEqual(self.run_with(S.date(2026, 1, 1), self.year(S.date(2026, 1, 1))), [])

    def test_the_card_carries_them_after_the_days_rain_with_their_own_glyph(self):
        yday = S.datetime.now(S.SEOUL_TZ).date() - S.timedelta(days=1)
        real_rows, real_check = S._wx_rows, S.check_wxday

        def rows(key, start, end, rows=31):
            if start == end:
                return [{'tm': f'{yday:%Y-%m-%d}', 'stnId': '108', 'maxTa': '15.6', 'minTa': '8.9', 'sumRn': ''}]
            return self.year(yday, lambda d: '1.0')
        S._wx_rows, S.check_wxday = rows, lambda *a: None
        try:
            facts = S.wx_day_facts('KEY')
        finally:
            S._wx_rows, S.check_wxday = real_rows, real_check
            info = S.RANKED_CARD_INFO.pop('wxday', {})
        labels = [f['label_en'] for f in facts]
        self.assertEqual(labels[:3], ['High', 'Low', 'Rain'])
        extra = [l for l in labels[3:] if l.startswith(('Rain so far in ', 'Rain in '))]
        self.assertTrue(extra)
        month = [l for l in extra if not l[-4:].isdigit()]
        year = [l for l in extra if l[-4:].isdigit()]
        self.assertTrue(all(info['line_emoji'][l] == '☔️' for l in month))
        self.assertTrue(all(l not in info['line_emoji'] for l in year))   # bare, his call
        self.assertTrue(all(l in info['indent_labels'] for l in year))    # but in line

    def test_an_indented_bare_row_gets_a_hidden_slot_and_nothing_else_does(self):
        import seoul_index_card as C
        self.assertIn('visibility:hidden', C._row_html({'label': 'x', 'value': '1', 'indent': True}))
        self.assertNotIn('class="ico"', C._row_html({'label': 'x', 'value': '1'}))
        self.assertNotIn('hidden', C._row_html({'emoji': '☔️', 'label': 'x', 'value': '1', 'indent': True}))

    NORM_HEAD = ('#START7777\n# ST,STN, MM,    TA,TA_MAX,TA_MIN,    RN,=\n')

    def normals(self, months=None, year='1417.9', stn='108'):
        months = months or {1: 16.8, 2: 28.2, 3: 36.9, 4: 72.9, 5: 103.6, 6: 129.5,
                            7: 414.4, 8: 348.2, 9: 141.5, 10: 52.2, 11: 51.1, 12: 22.6}
        m = self.NORM_HEAD + ''.join(f'2021,{stn},{k},1,1,1,{v},=\n' for k, v in months.items()) + '#7777END'
        y = '#START7777\n# ST,STN,    TA,TA_MAX,TA_MIN,    RN,=\n' + f'2021,{stn},12.8,17.4,8.9,{year},=\n#7777END'
        real = S._curl
        S._curl = lambda url, *a, **k: m if 'norm=M' in url else y
        try:
            return S.wx_rain_normals('HUB')
        finally:
            S._curl = real

    def test_the_published_normals_are_read_and_checked_against_each_other(self):
        by_month, year = self.normals()
        self.assertEqual((by_month[11], year), (51.1, 1417.9))
        S.WX_NORMALS_SAVED.unlink()   # so a bad answer has nothing to fall back on
        self.assertIsNone(self.normals(year='1500.0'))                  # months do not sum to it
        self.assertIsNone(self.normals(months={11: 51.1}, year='51.1'))  # not twelve months
        self.assertIsNone(self.normals(stn='112'))
        self.assertIsNone(S.wx_rain_normals(None))
        real = S._curl
        S._curl = lambda *a, **k: '{"result": {"status": 403}}'
        try:
            self.assertIsNone(S.wx_rain_normals('HUB'))
        finally:
            S._curl = real

    def test_the_saved_copy_stands_in_when_kma_does_not_answer(self):
        # His call, 1 January 2027: the service times out often.
        good = self.normals()
        self.assertEqual(self.normals(year='1500.0'), good)   # a bad answer
        self.assertEqual(self.normals(stn='112'), good)
        real = S._curl
        S._curl = lambda *a, **k: ''                          # a timeout
        try:
            self.assertEqual(S.wx_rain_normals('HUB'), good)
            for bad in ('{"months": {"11": 51.1}, "year": 51.1}', 'not json', '[]'):
                S.WX_NORMALS_SAVED.write_text(bad)
                self.assertIsNone(S.wx_rain_normals('HUB'))
        finally:
            S._curl = real

    def test_a_dry_run_saves_nothing(self):
        S.DRY_RUN = True
        self.assertIsNotNone(self.normals())
        self.assertFalse(S.WX_NORMALS_SAVED.exists())

    def test_each_average_follows_its_own_total_and_never_stands_alone(self):
        yday = S.datetime.now(S.SEOUL_TZ).date() - S.timedelta(days=1)
        real = (S._wx_rows, S.check_wxday, S.wx_rain_normals)

        def rows(key, start, end, rows=31):
            if start == end:
                return [{'tm': f'{yday:%Y-%m-%d}', 'stnId': '108', 'maxTa': '15.6', 'minTa': '8.9', 'sumRn': ''}]
            return self.year(yday, lambda d: '1.0')
        S._wx_rows, S.check_wxday = rows, lambda *a: None
        S.wx_rain_normals = lambda k: ({m: 10.0 for m in range(1, 13)}, 1234.5)
        try:
            ids = [f['id'] for f in S.wx_day_facts('KEY', 'HUB')]
            vals = {f['id']: f['value_en'] for f in S.wx_day_facts('KEY', 'HUB')}
            S.wx_rain_normals = lambda k: None
            bare = [f['id'] for f in S.wx_day_facts('KEY', 'HUB')]
        finally:
            S._wx_rows, S.check_wxday, S.wx_rain_normals = real
            S.RANKED_CARD_INFO.pop('wxday', None)
        for total, norm in (('wxday_rain_month', 'wxday_norm_month'), ('wxday_rain_year', 'wxday_norm_year')):
            if total in ids:
                self.assertEqual(ids.index(norm), ids.index(total) + 1)
            else:
                self.assertNotIn(norm, ids)
        if 'wxday_norm_year' in vals:
            self.assertEqual(vals['wxday_norm_year'], '1,234.5mm')
        self.assertFalse([i for i in bare if i.startswith('wxday_norm_')])

    def test_wxday_ids_never_go_to_the_selector_as_ids_to_avoid(self):
        # With yesterday's ids on AVOID_IDS the selector answered with only
        # the two new rain-to-date lines, twice in one dry run.
        seen = {}

        def run(cmd, **kw):
            seen['prompt'] = cmd[-1]
            return types.SimpleNamespace(stdout='{"picks": []}', returncode=0, stderr='')
        real = S.subprocess.run
        S.subprocess.run = run
        try:
            pool = [{'id': i, 'cat': 'wxday', 'label_en': i, 'value_en': '1',
                     'estimated': False, 'pair': None} for i in ('wxday_hi', 'wxday_rain_month')]
            # The real select(): test_seoul_index_selection swaps S.select
            # for a stub and leaves it, so look it up as it was at import.
            self.REAL_SELECT(pool, {'recent_ids': ['wxday_hi', 'sub_x']})
        finally:
            S.subprocess.run = real
        payload = json.loads(seen['prompt'].rsplit('\n\n', 1)[1])
        self.assertEqual(payload['AVOID_IDS'], ['sub_x'])


class RescueCard(unittest.TestCase):
    """One week of Seoul's rescue notices, the total and the species split.
    What would ship it wrong: a window that ends yesterday (notices lag the
    rescue by a day or more), an empty answer read as a quiet week, a short
    page read as the whole week, and a species the register never used
    before dropping out of the total."""

    def rescue(self, pages, total=None):
        import subprocess as real_subprocess
        calls = []

        def run(cmd, **kw):
            url = cmd[-1]
            calls.append(url)
            page = int(url.split('pageNo=')[1].split('&')[0])
            items = pages[page - 1] if page - 1 < len(pages) else []
            n = sum(len(pg) for pg in pages) if total is None else total
            body = {'response': {'body': {'totalCount': n, 'numOfRows': 1000, 'pageNo': page,
                                          'items': {'item': items} if items else ''}}}
            return types.SimpleNamespace(stdout=json.dumps(body), returncode=0)
        S.subprocess.run = run
        try:
            return S.rescue_facts('KEY'), calls
        finally:
            S.subprocess.run = real_subprocess.run

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('rescue', None)

    @staticmethod
    def rows(*kinds):
        return [{'upKindNm': k, 'happenDt': '20260901'} for k in kinds]

    def test_the_total_and_the_split_in_a_fixed_order(self):
        facts, calls = self.rescue([self.rows('고양이', '고양이', '개', '기타', '고양이')])
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('All animals', '5'), ('Cats', '3'), ('Dogs', '1'), ('Other', '1')])
        self.assertEqual([(f['label_ko'], f['value_ko']) for f in facts],
                         [('전체', '5'), ('고양이', '3'), ('개', '1'), ('그 밖의 동물', '1')])
        self.assertTrue(all(f['pin'] and f['cat'] == 'rescue' for f in facts))
        self.assertEqual(len(calls), 1)
        self.assertIn('upr_cd=6110000', calls[0])

    def test_a_species_with_no_rows_still_reads_zero(self):
        facts, _ = self.rescue([self.rows('개', '개')])
        self.assertEqual([f['value_en'] for f in facts], ['2', '0', '2', '0'])

    def test_the_window_ends_three_days_ago_and_runs_a_week(self):
        _, calls = self.rescue([self.rows('개')])
        end = S.datetime.now(S.SEOUL_TZ).date() - S.timedelta(days=S.RESCUE_LAG_DAYS)
        start = end - S.timedelta(days=6)
        self.assertIn(f'bgnde={start:%Y%m%d}&endde={end:%Y%m%d}', calls[0])
        info = S.RANKED_CARD_INFO['rescue']
        self.assertEqual(info['dateline_en'], S._span_en(f'{start:%Y%m%d}', f'{end:%Y%m%d}'))
        self.assertEqual(info['opener_en'], 'Animals rescued in Seoul')
        self.assertIn('25 districts', info['note_en'])
        # The window always ends RESCUE_LAG_DAYS (3) back, well inside a
        # week of today, which is as fresh as a week can possibly be, so
        # the "is the latest week" sentence is dropped: his call,
        # 13 September 2026. See LatestNote.
        self.assertNotIn('is the latest week', info['note_en'])
        self.assertNotIn('가장 최근 주', info['note_ko'])
        self.assertEqual(info['line_emoji']['Cats'], '🐈')
        self.assertGreaterEqual(S.RESCUE_LAG_DAYS, 3)   # 94% of notices are filed within three days

    def test_empty_or_unreadable_withholds(self):
        self.assertEqual(self.rescue([[]])[0], [])
        self.assertNotIn('rescue', S.RANKED_CARD_INFO)
        import subprocess as real_subprocess
        S.subprocess.run = lambda cmd, **kw: types.SimpleNamespace(stdout='<html>', returncode=0)
        try:
            self.assertEqual(S.rescue_facts('KEY'), [])
        finally:
            S.subprocess.run = real_subprocess.run
        self.assertEqual(S.rescue_facts(None), [])

    def test_a_short_page_is_paged_and_a_short_answer_is_refused(self):
        facts, calls = self.rescue([self.rows('개', '개'), self.rows('고양이')])
        self.assertEqual(facts[0]['value_en'], '3')
        self.assertEqual(len(calls), 2)
        # The register says 5 rows and serves 3 across every page: not a week.
        facts, _ = self.rescue([self.rows('개', '개'), self.rows('고양이')], total=5)
        self.assertEqual(facts, [])

    def test_an_unknown_species_is_counted_as_other_not_dropped(self):
        facts, _ = self.rescue([self.rows('개', '조류')])
        self.assertEqual([f['value_en'] for f in facts], ['2', '0', '1', '1'])

    def test_the_vein_is_wired_everywhere_the_other_ranked_cards_are(self):
        self.assertIn('rescue', S.RANKED_CATS)
        self.assertIn('rescue', S.ORDERED_CATS)
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('rescue', S.COOLDOWNS)  # cooled AND stamped through the one table
        self.assertIn('rescue', S.COOLDOWNS)
        self.assertIn('- "rescue" lines are', src)
        self.assertIn("uses_apqa = 'rescue' in cats", src)
        self.assertIn("('animal.go.kr', 'https://www.animal.go.kr')", src)
        self.assertIn("pool += guarded(rescue_facts, gov_key)", src)


class KctiCards(unittest.TestCase):
    """The four KCTI cards (arrivals, staylength, arrivalsrise,
    arrivalslead). What would ship them wrong: a month read short, a sum
    passed off as published, a small nationality ranked on noise, a name
    nobody checked, and an event card offered when nothing changed."""

    def setUp(self):
        S._KCTI_CACHE.clear()
        t = S.datetime.now(S.SEOUL_TZ).date()
        self.y, self.m = S._ym_back(t.year, t.month, 1)
        self.py, self.pm = S._ym_back(self.y, self.m, 1)
        self.ym, self.ym0, self.ymp = f'{self.y}{self.m:02d}', f'{self.y - 1}{self.m:02d}', f'{self.py}{self.pm:02d}'
        filler = [(str(600 + i), 1) for i in range(157)]
        self.lists = {
            (self.ym, 'E'): [('112', 900000), ('130', 400000), ('108', 30000), ('181', 9000),
                             ('275', 50000)] + filler,
            (self.ym0, 'E'): [('112', 700000), ('130', 380000), ('108', 10000), ('181', 6000)] + filler,
            (self.ymp, 'E'): [('112', 800000), ('130', 390000), ('108', 20000), ('181', 8000)] + filler,
            (self.ym, 'D'): [('100', 5000)], (self.ym0, 'D'): [('100', 4800)],
        }
        self.stays = [('112', 4.0), ('130', 3.3), ('108', 20.7), ('181', 29.0), ('275', 12.6)] + \
                     [(str(600 + i), 9.0) for i in range(157)]
        self.detail_extra, self.out_extra = {}, {}

    def tearDown(self):
        for c in ('arrivals', 'staylength', 'arrivalsrise', 'arrivalslead'):
            S.RANKED_CARD_INFO.pop(c, None)
        S._KCTI_CACHE.clear()

    @staticmethod
    def wrap(items):
        return (f'<response><header><resultCode>0000</resultCode></header><body><items>{items}</items>'
                f'<totalCount>{items.count("<item>")}</totalCount></body></response>')

    def serve(self, url):
        q = dict(kv.split('=', 1) for kv in url.split('?', 1)[1].split('&'))
        ym = q.get('YM')
        if 'getEdrcntTourismStatsList' in url:
            rows = self.lists.get((ym, q['ED_CD']), [])
            return self.wrap(''.join(f'<item><natCd>{n}</natCd><num>{v}</num><ym>{ym}</ym></item>'
                                     for n, v in rows))
        if 'getForeignTuristStatsList' in url:
            v = dict(self.lists.get((ym, 'E'), [])).get(q['NAT_CD'], 0) + self.detail_extra.get(ym, 0)
            return self.wrap(f'<item><num>{v - 1}</num></item><item><num>1</num></item>')
        if 'getOvseaTuristStatsList' in url:
            v = self.lists.get((ym, 'D'), [('100', 0)])[0][1] + self.out_extra.get(ym, 0)
            return self.wrap(f'<item><num>{v}</num></item>')
        if 'getForeignTuristAvrgList' in url:
            return self.wrap(''.join(f'<item><natCd>{n}</natCd><sojAvg>{a}</sojAvg><ym>{ym}</ym></item>'
                                     for n, a in self.stays))
        return ''

    def run_fn(self, fn, checks=False):
        import subprocess as real_subprocess
        S.subprocess.run = lambda cmd, **kw: types.SimpleNamespace(stdout=self.serve(cmd[-1]), returncode=0)
        S.SOURCE_CHECKS = checks
        try:
            return fn('KEY')
        finally:
            S.subprocess.run = real_subprocess.run
            S.SOURCE_CHECKS = False

    def rows(self, facts):
        return [(f['label_en'], f['value_en']) for f in facts]

    def test_in_and_out_both_months_with_departures_as_published(self):
        facts = self.run_fn(S.arrivals_facts, checks=True)
        mon = S.MONTHS_EN[self.m - 1]
        total, total0 = sum(v for _, v in self.lists[(self.ym, 'E')]), sum(v for _, v in self.lists[(self.ym0, 'E')])
        self.assertEqual(self.rows(facts), [
            (f'Foreigners arriving, {mon} {self.y}', f'{total:,}'),
            (f'Foreigners arriving, {mon} {self.y - 1}', f'{total0:,}'),
            (f'Koreans leaving, {mon} {self.y}', '5,000'),
            (f'Koreans leaving, {mon} {self.y - 1}', '4,800')])
        self.assertEqual(facts[0]['head_en'], 'Foreigners arriving')
        self.assertIn('crew included', S.RANKED_CARD_INFO['arrivals']['note_en'])
        self.assertIn('sum of 162 nationalities', S.RANKED_CARD_INFO['arrivals']['note_en'])

    def test_a_departures_figure_the_detail_does_not_sum_to_fails(self):
        self.out_extra[self.ym0] = 7
        with self.assertRaisesRegex(S.SourceCheckFailed, 'departures'):
            self.run_fn(S.arrivals_facts, checks=True)

    def test_a_missing_month_or_a_short_page_withholds(self):
        del self.lists[(self.ym0, 'D')]
        self.assertEqual(self.run_fn(S.arrivals_facts), [])
        self.assertNotIn('arrivals', S.RANKED_CARD_INFO)
        S._KCTI_CACHE.clear()
        self.setUp()
        real = self.wrap
        self.wrap = lambda items: real(items).replace('<totalCount>', '<totalCount>9')
        self.assertEqual(self.run_fn(S.arrivals_facts), [])
        self.assertEqual(S.arrivals_facts(None), [])

    def test_stay_ranks_only_big_named_nationalities(self):
        facts = self.run_fn(S.staylength_facts, checks=True)
        # Uzbekistan (29.0 days) sent 9,000, under the 10,000 floor; the
        # filler codes have no checked English name.
        self.assertEqual(self.rows(facts), [('Longest: Myanmar', '20.7 days'),
                                            ('2nd-longest: United States', '12.6 days'),
                                            ('2nd-shortest: China', '4.0 days'), ('Shortest: Japan', '3.3 days')])
        self.assertEqual(facts[0]['label_ko'], '가장 긺: 미얀마')

    def test_stay_with_too_few_or_an_impossible_average(self):
        self.lists[(self.ym, 'E')] = [r for r in self.lists[(self.ym, 'E')] if r[0] != '275'] + [('275', 9999)]
        self.assertEqual(self.run_fn(S.staylength_facts), [])   # three eligible: withheld
        self.lists[(self.ym, 'E')][-1] = ('275', 10000)
        S._KCTI_CACHE.clear()
        self.assertEqual(len(self.run_fn(S.staylength_facts)), 4)
        self.stays.append(('999', 400.0))
        S._KCTI_CACHE.clear()
        with self.assertRaises(S.SourceCheckFailed):
            self.run_fn(S.staylength_facts, checks=True)

    def test_rise_by_ratio_above_the_floor_with_both_months_shown(self):
        # Indonesia rose tenfold from 4,000: under the 5,000 floor, so left out.
        self.lists[(self.ym0, 'E')].append(('125', 4000))
        self.lists[(self.ym, 'E')].append(('125', 40000))
        facts = self.run_fn(S.arrivalsrise_facts, checks=True)
        mon = S.MONTHS_EN[self.m - 1]
        # Myanmar 10,000 -> 30,000 (3.0), Uzbekistan 6,000 -> 9,000 (1.5),
        # China 700,000 -> 900,000 (1.29); the US has no year-earlier row.
        self.assertEqual(self.rows(facts), [
            (f'Myanmar, {mon} {self.y}', '30,000'), (f'Myanmar, {mon} {self.y - 1}', '10,000'),
            (f'Uzbekistan, {mon} {self.y}', '9,000'), (f'Uzbekistan, {mon} {self.y - 1}', '6,000')])
        self.lists[(self.ym0, 'E')] = [('112', 990000), ('130', 450000), ('108', 40000), ('181', 9500),
                                       ('125', 4000)] + self.lists[(self.ym0, 'E')][4:]
        self.lists[(self.ym, 'E')].append(('125', 40000))      # tenfold, but under the floor a year ago
        S._KCTI_CACHE.clear()
        self.assertEqual(self.run_fn(S.arrivalsrise_facts), [])

    def test_leader_card_only_when_the_leader_changes(self):
        self.assertEqual(self.run_fn(S.arrivalslead_facts), [])      # China led both months
        self.lists[(self.ymp, 'E')][1] = ('130', 999999)
        S._KCTI_CACHE.clear()
        facts = self.run_fn(S.arrivalslead_facts, checks=True)
        self.assertEqual([f['head_en'] for f in facts], ['China', 'China', 'Japan', 'Japan'])
        self.assertEqual([f['value_en'] for f in facts], ['900,000', '800,000', '400,000', '999,999'])
        self.lists[(self.ymp, 'E')][1] = ('130', 1)
        self.lists[(self.ymp, 'E')][5] = ('612', 999999)
        S._KCTI_CACHE.clear()
        self.assertEqual(self.run_fn(S.arrivalslead_facts), [])      # no checked name for 612

    def test_the_four_cards_are_wired_and_released(self):
        src = open(S.__file__, encoding='utf-8').read()
        for c in ('arrivals', 'staylength', 'arrivalsrise', 'arrivalslead'):
            self.assertIn(c, S.RANKED_CATS)
            self.assertIn(c, S.ORDERED_CATS)
            self.assertIn(c, S.COOLDOWNS)
            self.assertNotIn(c, S.HELD_CATS)
            self.assertIn(f'- "{c}" lines ', src)
            self.assertIn(f'pool += guarded({c}_facts, gov_key)', src)


class SeasonalCard(unittest.TestCase):
    """KMA's seasonal observations at station 108. What would ship it
    wrong: last season read by calendar year rather than season-year, an
    old or already-posted observation offered again, an event whose
    English name nobody verified, a normal for the wrong stage, and a
    failed fetch read as "nothing observed"."""

    HEADER = '#####\n# YY STN TM SSN_ID SSN_MD\n'
    NORM = ('#####\n# ST, STN, MM, DD, SSN_ID, SSN_MD,=\n'
            ' 2021, 108,  10,  26,    301,    301,=\n'
            ' 2021, 108,  11,   3,    301,    302,=\n'
            ' 2021, 108,   3,  26,    401,    402,=\n'
            ' 2021, 108,  11,  20,    403,    401,=\n'
            ' 2021, 108,   1,  10,    405,    401,=\n')

    def setUp(self):
        self.today = S.datetime.now(S.SEOUL_TZ).date()
        self.recent = self.today - S.timedelta(days=5)

    def obs(self, *rows):
        return self.HEADER + ''.join(f' {y}, 108,  {d},   {i},   {m},\n' for y, d, i, m in rows)

    def run_with(self, obs, norm=None, state=None, every=None):
        import subprocess as real_subprocess
        calls = []

        def run(cmd, **kw):
            url = cmd[-1]
            calls.append(url)
            if 'sfc_ssn_norm' in url:
                body = self.NORM if norm is None else norm
            elif 'stn=0' in url:
                body = obs if every is None else every
            else:
                body = obs
            return types.SimpleNamespace(stdout=body, returncode=0)
        S.subprocess.run = run
        try:
            return S.seasonal_facts('KEY', state or {}), calls
        finally:
            S.subprocess.run = real_subprocess.run

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('seasonal', None)

    def test_last_season_and_the_normal_beside_a_fresh_observation(self):
        y = self.recent.year
        facts, calls = self.run_with(self.obs((y - 1, f'{y - 1}-11-04', 301, 301),
                                              (y, f'{self.recent:%Y-%m-%d}', 301, 301)))
        r = self.recent
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('This year', f'{S.en_date(r)}, {r.year}'),
                          ('Last year', f'November 4, {y - 1}'), ('Normal, 1991–2020', 'October 26')])
        self.assertEqual([(f['label_ko'], f['value_ko']) for f in facts],
                         [('올해', f'{r.year}년 {r.month}월 {r.day}일'),
                          ('작년', f'{y - 1}년 11월 4일'), ('평년(1991~2020년)', '10월 26일')])
        self.assertTrue(all(f['pin'] and f['cat'] == 'seasonal' for f in facts))
        info = S.RANKED_CARD_INFO['seasonal']
        self.assertEqual(info['opener_en'], 'Ginkgo leaves began turning in Seoul')
        # No red line: this season's date is the first row, his call.
        self.assertNotIn('dateline_en', info)
        self.assertNotIn('day_en', info)
        self.assertEqual(info['event_key'], f'{y}-301-301')
        self.assertIn('ssn=301', [c for c in calls if 'sfc_ssn_norm' in c][0])

    def test_the_source_reply_credits_the_api_hub_alone(self):
        """The observations are read from apihub.kma.go.kr, not the
        data.go.kr services behind data.kma.go.kr's credit (29 Oct 2026)."""
        y = self.recent.year
        facts, _ = self.run_with(self.obs((y - 1, f'{y - 1}-11-04', 301, 301),
                                          (y, f'{self.recent:%Y-%m-%d}', 301, 301)))
        sel = {'opener_en': 'x', 'opener_ko': '가', 'opener_emoji': '🍂',
               'picks': [{'id': f['id']} for f in facts]}
        c = S.compose(sel, facts)
        self.assertIn('apihub.kma.go.kr', c['src_en'])
        self.assertNotIn('data.kma.go.kr', c['src_en'])
        self.assertIn('apihub.kma.go.kr', dict(S.LINK_DOMAINS))

    def test_last_season_is_the_season_year_not_the_calendar_year(self):
        # A season's first snow can fall either side of New Year, and both
        # rows carry the season-year (YY). Here last season's fell in
        # November two calendar years back and this season's in the new
        # year, so a calendar-year lookup finds nothing, or the wrong row.
        y = self.recent.year
        facts, _ = self.run_with(self.obs((y - 2, f'{y - 2}-11-28', 403, 401),
                                          (y - 1, f'{self.recent:%Y-%m-%d}', 403, 401)))
        self.assertEqual(facts[1]['value_en'], f'November 28, {y - 2}')
        self.assertEqual(facts[2]['value_en'], 'November 20')

    def test_the_newest_of_two_fresh_observations_leads(self):
        y = self.recent.year
        older = self.recent - S.timedelta(days=3)
        self.run_with(self.obs((y - 1, f'{y - 1}-11-04', 301, 301), (y - 1, f'{y - 1}-11-10', 301, 302),
                               (y, f'{older:%Y-%m-%d}', 301, 301), (y, f'{self.recent:%Y-%m-%d}', 301, 302)))
        self.assertEqual(S.RANKED_CARD_INFO['seasonal']['event_key'], f'{y}-301-302')

    def test_old_posted_unknown_or_unreadable_withholds(self):
        y, old = self.recent.year, self.today - S.timedelta(days=S.SEASONAL_FRESH_DAYS + 1)
        prior = (y - 1, f'{y - 1}-11-04', 301, 301)
        self.assertEqual(self.run_with(self.obs(prior, (y, f'{old:%Y-%m-%d}', 301, 301)))[0], [])
        fresh = self.obs(prior, (y, f'{self.recent:%Y-%m-%d}', 301, 301))
        self.assertEqual(self.run_with(fresh, state={'seasonal_posted': [f'{y}-301-301']})[0], [])
        self.assertEqual(self.run_with(self.obs((y - 1, f'{y - 1}-11-04', 405, 401),
                                                (y, f'{self.recent:%Y-%m-%d}', 405, 401)))[0], [])
        self.assertEqual(self.run_with('{"result": {"status": 401}}')[0], [])
        self.assertEqual(self.run_with(self.obs((y, f'{self.recent:%Y-%m-%d}', 301, 301)))[0], [])
        self.assertEqual(self.run_with(fresh, norm=self.NORM.replace('301,    301', '301,    303'))[0], [])
        self.assertNotIn('seasonal', S.RANKED_CARD_INFO)
        self.assertEqual(S.seasonal_facts(None, {}), [])

    def test_the_source_check_refuses_a_row_the_all_stations_answer_dates_differently(self):
        y = self.recent.year
        rows = self.obs((y - 1, f'{y - 1}-11-04', 301, 301), (y, f'{self.recent:%Y-%m-%d}', 301, 301))
        other = self.obs((y, f'{self.today:%Y-%m-%d}', 301, 301))
        S.SOURCE_CHECKS = True
        try:
            with self.assertRaises(S.SourceCheckFailed):
                self.run_with(rows, every=other)
            self.assertTrue(self.run_with(rows)[0])
        finally:
            S.SOURCE_CHECKS = False

    def test_the_vein_is_wired_everywhere_the_other_ranked_cards_are(self):
        self.assertIn('seasonal', S.RANKED_CATS)
        self.assertIn('seasonal', S.ORDERED_CATS)
        self.assertNotIn('seasonal', S.TWO_LINE_CATS)
        self.assertIn('seasonal', S.COOLDOWNS)
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('- "seasonal" lines are', src)
        self.assertIn('pool += guarded(seasonal_facts, kma_hub_key, state)', src)
        self.assertIn("state['seasonal_posted'] = ", src)


class KopisCard(unittest.TestCase):
    """One week on Seoul's stages from the box-office register. What would
    ship it wrong: a row read from the wrong region, a non-numeric field
    read as zero, a week with no showings read as a quiet week, and the
    won line formatted as a bare number."""

    XML = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><prfsts>'
           '<prfst><area>경기/인천</area><prfcnt>9</prfcnt><prfprocnt>1</prfprocnt>'
           '<prfdtcnt>9</prfdtcnt><nmrs>9</nmrs><nmrcancl>1</nmrcancl><totnmrs>8</totnmrs>'
           '<amount>9</amount><seatcnt>1</seatcnt><fcltycnt>1</fcltycnt><prfplccnt>1</prfplccnt></prfst>'
           '<prfst><area>서울</area><prfcnt>421</prfcnt><prfprocnt>249</prfprocnt>'
           '<prfdtcnt>1724</prfdtcnt><nmrs>417075</nmrs><nmrcancl>171251</nmrcancl>'
           '<totnmrs>245824</totnmrs><amount>16938688403</amount><seatcnt>595098</seatcnt>'
           '<fcltycnt>1683</fcltycnt><prfplccnt>2115</prfplccnt></prfst></prfsts>')

    def kopis(self, xml):
        import subprocess as real_subprocess
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[-1])
            return types.SimpleNamespace(stdout=xml, returncode=0)
        S.subprocess.run = run
        try:
            return S.kopis_facts('KEY'), calls
        finally:
            S.subprocess.run = real_subprocess.run

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('kopis', None)

    def test_the_seoul_row_in_a_fixed_order_with_the_won_formatted(self):
        facts, calls = self.kopis(self.XML)
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('Productions', '421'), ('Opened this week', '249'), ('Performances', '1,724'),
                          ('Tickets sold', '245,824'), ('Box office', '₩16.9bn')])
        self.assertEqual([(f['label_ko'], f['value_ko']) for f in facts],
                         [('공연 건수', '421'), ('개막 편수', '249'), ('상연 횟수', '1,724'),
                          ('티켓 판매', '245,824'), ('티켓 판매액', '169억 원')])
        self.assertTrue(all(f['pin'] and f['cat'] == 'kopis' for f in facts))
        self.assertEqual((facts[-1]['num'], facts[-1]['unit']), (16938688403, 'won'))
        self.assertEqual(len(calls), 1)
        self.assertIn('prfstsArea', calls[0])

    def test_the_window_is_the_seven_days_ending_yesterday(self):
        _, calls = self.kopis(self.XML)
        end = S.datetime.now(S.SEOUL_TZ).date() - S.timedelta(days=1)
        start = end - S.timedelta(days=6)
        self.assertIn(f'stdate={start:%Y%m%d}&eddate={end:%Y%m%d}', calls[0])
        info = S.RANKED_CARD_INFO['kopis']
        self.assertEqual(info['opener_en'], 'On stage in Seoul')
        self.assertEqual(info['dateline_en'], S._span_en(f'{start:%Y%m%d}', f'{end:%Y%m%d}'))
        self.assertIn('net of cancellations', info['note_en'])
        # The window always ends yesterday, which is as fresh as a week can
        # possibly be, so the "is the latest week" sentence is dropped:
        # his call, 13 September 2026. See LatestNote.
        self.assertNotIn('is the latest week', info['note_en'])
        self.assertEqual(info['line_emoji']['Box office'], '💰')

    def test_no_seoul_row_bad_xml_or_no_showings_withholds(self):
        self.assertEqual(self.kopis(self.XML.replace('<area>서울</area>', '<area>부산</area>'))[0], [])
        self.assertEqual(self.kopis('')[0], [])
        self.assertEqual(self.kopis('<html>blocked</html>')[0], [])
        self.assertEqual(self.kopis(self.XML.replace('<prfdtcnt>1724</prfdtcnt>', '<prfdtcnt>0</prfdtcnt>'))[0], [])
        self.assertEqual(self.kopis(self.XML.replace('<amount>16938688403</amount>', '<amount></amount>'))[0], [])
        self.assertNotIn('kopis', S.RANKED_CARD_INFO)
        self.assertEqual(S.kopis_facts(None), [])

    def test_the_vein_is_wired_everywhere_the_other_ranked_cards_are(self):
        self.assertIn('kopis', S.RANKED_CATS)
        self.assertIn('kopis', S.ORDERED_CATS)
        self.assertIn('kopis', S.WON_CATS)
        src = open(S.__file__, encoding='utf-8').read()
        self.assertIn('kopis', S.COOLDOWNS)  # cooled AND stamped through the one table
        self.assertIn('kopis', S.COOLDOWNS)
        self.assertIn('- "kopis" lines are', src)
        self.assertIn("uses_kopis = 'kopis' in cats", src)
        self.assertIn("('kopis.or.kr', 'https://www.kopis.or.kr')", src)
        self.assertIn("pool += guarded(kopis_facts, kopis_key)", src)
        self.assertIn("kopis_key = config.get('kopis_key')", src)


class KepcoCards(unittest.TestCase):
    """One month of Seoul's electricity, and the same month twenty years
    earlier. What would ship it wrong: an unpublished month read as a
    quiet one (it answers 404 with errCd), a partial month summed as a
    whole one, a per-household figure computed and shown as a PINNED FACT
    (kepcohouse alone publishes that, via houseAve.do), and the then-and-now
    pairs missing the head/period fields that make compose() group them.
    ⚠️ Since 13 September 2026 the card's FOOTNOTE does carry a derived
    per-household figure on purpose, for the national comparison his ask
    added: see NationalComparison below. That is a note-text exception to
    the pinned-fact rule above, not a reversal of it."""

    def rows(self, n_kwh):
        out = []
        for city in ('강남구', '도봉구'):
            for cntr, cust, kwh, bill in (('주택용', 100, n_kwh, 10), ('일반용', 10, 2 * n_kwh, 20),
                                          ('가로등', 5, 1, 1), ('심 야', 1, 1, 1)):
                out.append({'year': '2026', 'month': '06', 'metro': '서울특별시', 'city': city,
                            'cntr': cntr, 'custCnt': cust, 'powerUsage': kwh, 'bill': bill,
                            'unitCost': 1.0, 'cntrPwr': 1})
        return out

    def run_with(self, by_month, seoul_pop=None, house=None):
        """by_month: {(y, m): rows or an error dict} for the Seoul
        (metroCd=11) fetch. Unlisted months 404. national, if given:
        {(y, m): totData rows} for the metroCd-omitted national fetch; a
        month absent from it gets a plain 404 too, which is what
        _kepco_national_house treats identically to any other unparseable
        response (no 'totData' key) -- it just returns None. seoul_pop, if
        given: the population _seoul_population's KOSIS call returns;
        omitted, the mock KOSIS response is an empty list, which is what a
        real 'no rows for this query' response looks like, and
        _seoul_population must read that as None, not as population zero.
        A 'KOSIS_KEY' is always passed to kepco_facts (see below), so every
        test exercises the same fetch-and-fail path a missing key never
        would."""
        import subprocess as real_subprocess
        calls = []

        def run(cmd, **kw):
            url = cmd[-1]
            if 'kosis.kr' in url:
                body = [{'DT': str(seoul_pop)}] if seoul_pop is not None else []
                return types.SimpleNamespace(stdout=json.dumps(body, ensure_ascii=False), returncode=0)
            y = int(url.split('year=')[1][:4]); m = int(url.split('month=')[1][:2])
            if 'houseAve' in url:
                v = (house or {}).get((y, m), {'errCd': '404', 'errMsg': 'no data'})
                body = {'data': v} if isinstance(v, list) else v
                return types.SimpleNamespace(stdout=json.dumps(body, ensure_ascii=False), returncode=0)
            calls.append((y, m))
            if True:
                v = by_month.get((y, m), {'errCd': '404', 'errMsg': 'no data'})
                body = {'data': v} if isinstance(v, list) else v
            return types.SimpleNamespace(stdout=json.dumps(body, ensure_ascii=False), returncode=0)
        S.subprocess.run = run
        S._KEPCO_CACHE.clear()
        S._KEPCO_HOUSE_CACHE.clear()
        S._SEOUL_POP_CACHE.clear()
        S.KEPCO_MIN_ROWS = 8
        try:
            facts, hist = S.kepco_facts('KEY', 'KOSIS_KEY'), S.kepco_hist_facts('KEY')
            self.hk = S.kepco_hk_facts('KEY', 'KOSIS_KEY')
            return facts, hist, calls
        finally:
            S.subprocess.run = real_subprocess.run
            S.KEPCO_MIN_ROWS = 150

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('kepco', None)
        S.RANKED_CARD_INFO.pop('kepcohist', None)
        S.RANKED_CARD_INFO.pop('kepcohk', None)
        S._KEPCO_CACHE.clear()
        S._KEPCO_HOUSE_CACHE.clear()
        S._SEOUL_POP_CACHE.clear()

    def newest(self):
        first = S.datetime.now(S.SEOUL_TZ).date().replace(day=1)
        last = (first - S.timedelta(days=1)).replace(day=1)
        return last.year, last.month

    def trailing_months(self, y, m, n=12):
        """[(y, m), (y, m-1), ...]: n months walking back from y-m, the
        same direction _kepco_seoul_annual_house walks."""
        out = []
        for _ in range(n):
            out.append((y, m))
            m -= 1
            if m == 0:
                m = 12
                y -= 1
        return out

    def test_the_month_card_sums_the_rows_in_a_fixed_order(self):
        # No trailing-year data here, so the Seoul/Hong Kong household pair
        # can't be built and the card falls back to its three unconditional
        # facts -- see test_the_household_pair_replaces_nothing_when_absent
        # and test_the_note_includes_the_hong_kong_annual_comparison below
        # for the 5-fact, pair-present shape.
        y, m = self.newest()
        facts, _, calls = self.run_with({(y, m): self.rows(500_000_000)})
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('Customers', '232'), ('Electricity used', '3,000 GWh'), ('Billed', '₩64')])
        self.assertEqual((facts[-1]['num'], facts[-1]['unit']), (64, 'won'))
        info = S.RANKED_CARD_INFO['kepco']
        self.assertEqual(info['dateline_en'], f'{S.MONTHS_EN[m - 1]} {y}')
        self.assertEqual(info['opener_en'], 'Electricity in Seoul')
        self.assertEqual(calls[0], (y, m))

    def test_the_newest_month_is_found_by_walking_back_and_a_404_is_not_a_month(self):
        y, m = self.newest()
        y2, m2 = (y, m - 2) if m > 2 else (y - 1, m + 10)
        facts, _, calls = self.run_with({(y2, m2): self.rows(500_000_000)})
        self.assertEqual(facts[0]['value_en'], '232')
        self.assertEqual(S.RANKED_CARD_INFO['kepco']['dateline_en'], f'{S.MONTHS_EN[m2 - 1]} {y2}')
        self.assertEqual(len([c for c in calls if c[0] > y2 or (c[0] == y2 and c[1] > m2)]), 2)

    def test_a_partial_month_and_a_bad_row_withhold(self):
        y, m = self.newest()
        facts, hist, _ = self.run_with({(y, m): self.rows(1)[:3]})
        self.assertEqual((facts, hist), ([], []))
        bad = self.rows(1); bad[0]['powerUsage'] = 'n/a'
        facts, hist, _ = self.run_with({(y, m): bad})
        self.assertEqual((facts, hist), ([], []))
        self.assertNotIn('kepco', S.RANKED_CARD_INFO)
        self.assertEqual(S.kepco_facts(None), [])

    def test_the_then_and_now_card_pairs_three_metrics_twenty_years_apart(self):
        y, m = self.newest()
        _, hist, calls = self.run_with({(y, m): self.rows(500_000_000),
                                        (y - 20, m): self.rows(400_000_000)})
        self.assertEqual(len(hist), 6)
        self.assertEqual([f['head_en'] for f in hist],
                         ['Electricity used', 'Electricity used', 'Billed', 'Billed', 'Customers', 'Customers'])
        self.assertEqual([f['period_en'] for f in hist][:2],
                         [f'{S.MONTHS_EN[m - 1]} {y}', f'{S.MONTHS_EN[m - 1]} {y - 20}'])
        self.assertEqual([f['value_en'] for f in hist][:2], ['3,000 GWh', '2,400 GWh'])
        self.assertEqual(hist[0]['pair'], hist[1]['pair'])
        self.assertTrue(all(f['pin'] for f in hist))
        # one Seoul fetch feeds both cards (the national fetch went with the
        # per-contract comparison, 7 October 2026).
        self.assertEqual(calls.count((y, m)), 1)
        self.assertEqual(S.RANKED_CARD_INFO['kepcohist']['opener_en'], 'Seoul’s electricity, 20 years apart')
        self.assertNotIn('dateline_en', S.RANKED_CARD_INFO['kepcohist'])   # the periods are in the groups
        # newest() is always last calendar month, which is as fresh as a
        # month can possibly be, so the "is the latest month" sentence is
        # dropped: his call, 13 September 2026. See LatestNoteFreshness.
        self.assertNotIn('is the latest month', S.RANKED_CARD_INFO['kepcohist']['note_en'])

    def test_no_twenty_year_old_month_withholds_only_the_history_card(self):
        y, m = self.newest()
        facts, hist, _ = self.run_with({(y, m): self.rows(500_000_000)})
        self.assertEqual(len(facts), 3)
        self.assertEqual(hist, [])

    def house_rows(self):
        # 25 districts (fewer is a partial answer): 13 of 12 households at
        # 300 kWh and 12 of 13 at 200, so 156 households each way and a
        # weighted city average of exactly 250 kWh a month.
        return ([{'city': f'a{i}', 'houseCnt': 12, 'powerUsage': 300.0, 'bill': 1} for i in range(13)]
                + [{'city': f'b{i}', 'houseCnt': 13, 'powerUsage': 200.0, 'bill': 1} for i in range(12)])

    def test_a_missing_household_month_withholds_the_hong_kong_card(self):
        y, m = self.newest()
        months = self.trailing_months(y, m)
        by_month = {mm: self.rows(1_000_000) for mm in months}
        house = {mm: self.house_rows() for mm in months[:-1]}
        self.run_with(by_month, seoul_pop=1_000_000, house=house)
        self.assertEqual(self.hk, [])

    def test_the_hong_kong_card_is_four_yearly_lines_in_a_fixed_order(self):
        # His call, 25 September 2026 ("B now, then C"): Seoul against Hong
        # Kong is its own card, since on the monthly one its yearly rows sat
        # under a monthly dateline. Per capita first (his catch, 13 September:
        # not the raw totals), then per household.
        y, m = self.newest()
        by_month = {(yy, mm): self.rows(1_000_000) for yy, mm in self.trailing_months(y, m)}
        house = {mm: self.house_rows() for mm in self.trailing_months(y, m)}
        facts, _, _ = self.run_with(by_month, seoul_pop=1_000_000, house=house)
        # rows(1_000_000) x 12 months: t['kwh'] (every type, both cities) is
        # 6,000,004 a month -> 72,000,048 a year over 1,000,000 people.
        # Households: KEPCO's own averages, 250 kWh a month weighted by
        # households (see house_rows) -> 3,000 a year.
        self.assertEqual([(f['label_en'], f['value_en']) for f in self.hk],
                         [('Seoul per capita', S.kwh_avg(72_000_048 / 1_000_000)),
                          ('Hong Kong per capita', S.kwh_avg(S.HK_TOTAL_KWH / S.HK_TOTAL_POP)),
                          ('Seoul household', S.kwh_avg(3_000)),
                          ('Hong Kong household', S.kwh_avg(S.HK_ANNUAL_KWH / S.HK_HOUSEHOLDS))])
        self.assertEqual([f['label_ko'] for f in self.hk],
                         ['서울 1인당', '홍콩 1인당', '서울 가정', '홍콩 가정'])
        self.assertEqual([f['pair'] for f in self.hk],
                         ['kepcohk_pc_hk', 'kepcohk_pc_seoul', 'kepcohk_house_hk', 'kepcohk_house_seoul'])
        self.assertTrue(all(f['cat'] == 'kepcohk' and f['pin'] for f in self.hk))
        info = S.RANKED_CARD_INFO['kepcohk']
        self.assertEqual(info['opener_en'], 'Electricity in Seoul and Hong Kong')
        # both periods on the second line, each a year
        self.assertEqual(info['dateline_en'],
                         f'A year: Seoul to {S.MONTHS_EN[m - 1]} {y}, Hong Kong {S.HK_ANNUAL_YEAR}')
        self.assertIn(f'{y}년 {m}월까지', info['dateline_ko'])
        self.assertIn('KOSIS', info['note_en'])
        self.assertIn('CLP Power and HK Electric', info['note_en'])

    def test_the_month_card_no_longer_carries_hong_kong(self):
        y, m = self.newest()
        by_month = {(yy, mm): self.rows(1_000_000) for yy, mm in self.trailing_months(y, m)}
        facts, _, _ = self.run_with(by_month, seoul_pop=1_000_000)
        self.assertEqual([f['label_en'] for f in facts], ['Customers', 'Electricity used', 'Billed'])
        note_en = S.RANKED_CARD_INFO['kepco']['note_en']
        self.assertNotIn('Hong Kong', note_en)
        self.assertNotIn('Per capita', note_en)
        self.assertNotIn('shops and offices', note_en)
        # The per-contract national comparison was dropped 7 October 2026.
        self.assertNotIn('nationally', note_en)
        self.assertNotIn('residential customer', note_en)

    def test_no_population_or_no_full_year_withholds_the_hong_kong_card(self):
        # An empty KOSIS response must read as "no population", never as
        # population zero; half of the card is not a card.
        y, m = self.newest()
        months = self.trailing_months(y, m)
        by_month = {mm: self.rows(1_000_000) for mm in months}
        self.run_with(by_month)                      # seoul_pop omitted
        self.assertEqual(self.hk, [])
        self.assertNotIn('kepcohk', S.RANKED_CARD_INFO)
        del by_month[months[-1]]                     # a partial year
        self.run_with(by_month, seoul_pop=1_000_000)
        self.assertEqual(self.hk, [])
        self.assertEqual(S.kepco_hk_facts(None), [])

    def test_seoul_population_reads_the_kosis_row(self):
        S._SEOUL_POP_CACHE.clear()
        import subprocess as real_subprocess
        S.subprocess.run = lambda cmd, **kw: types.SimpleNamespace(
            stdout=json.dumps([{'DT': '9299548'}]), returncode=0)
        try:
            self.assertEqual(S._seoul_population('KOSIS_KEY'), 9_299_548)
            self.assertEqual(S._seoul_population('KOSIS_KEY'), 9_299_548)   # cached, no 2nd call
        finally:
            S.subprocess.run = real_subprocess.run
            S._SEOUL_POP_CACHE.clear()

    def test_seoul_population_is_none_without_a_key_or_on_an_empty_response(self):
        S._SEOUL_POP_CACHE.clear()
        self.assertIsNone(S._seoul_population(None))
        import subprocess as real_subprocess
        S.subprocess.run = lambda cmd, **kw: types.SimpleNamespace(
            stdout=json.dumps([]), returncode=0)
        try:
            self.assertIsNone(S._seoul_population('KOSIS_KEY'))
        finally:
            S.subprocess.run = real_subprocess.run
            S._SEOUL_POP_CACHE.clear()

    def test_kepco_seoul_annual_sums_twelve_months(self):
        y, m = self.newest()
        by_month = {mm: self.rows(1_000_000) for mm in self.trailing_months(y, m)}
        self.run_with(by_month)   # populates _KEPCO_CACHE for all 12 months
        # rows(1_000_000): each month's t['kwh'] (every contract type, both
        # cities) is 6,000,004; house_kwh is 2,000,000; house_cust is 200.
        self.assertEqual(S._kepco_seoul_annual('KEY', y, m),
                         {'kwh': 72_000_048, 'house_kwh': 24_000_000, 'house_cust': 200.0})

    def test_kepco_seoul_annual_is_none_on_a_missing_month(self):
        y, m = self.newest()
        months = self.trailing_months(y, m)
        by_month = {mm: self.rows(1_000_000) for mm in months}
        del by_month[months[6]]   # one missing month, mid-range
        self.run_with(by_month)
        self.assertIsNone(S._kepco_seoul_annual('KEY', y, m))

    def test_hong_kong_constants_match_the_documented_sources(self):
        self.assertEqual(S.HK_ANNUAL_YEAR, 2025)
        self.assertEqual(S.HK_HOUSEHOLDS, 2_778_100)
        self.assertEqual(S.HK_ANNUAL_KWH, 9_966_000_000 + 2_387_000_000)
        self.assertAlmostEqual(S.HK_ANNUAL_KWH / S.HK_HOUSEHOLDS, 4_446.6, delta=1.0)
        # The whole-territory total (C&SD, Table 4.1) and population
        # (year-end 2025 press release) behind the per-capita pair.
        self.assertEqual(S.HK_TOTAL_YEAR, 2025)
        # Revised by C&SD from the press release's 7,510,800 (7 October 2026).
        self.assertEqual(S.HK_TOTAL_POP, 7_508_700)
        self.assertAlmostEqual(S.HK_TOTAL_KWH, 164_433 * 1e6 / 3.6, delta=1.0)
        self.assertAlmostEqual(S.HK_TOTAL_KWH / S.HK_TOTAL_POP, 6_083.0, delta=1.0)

    def test_gwh_formatting(self):
        self.assertEqual(S.gwh(4_155_959_477), '4,156 GWh')
        self.assertEqual(S.gwh(18_801_140), '18.8 GWh')
        self.assertEqual(S.gwh(100_000_000), '100 GWh')

    def test_the_veins_are_wired_everywhere_the_other_ranked_cards_are(self):
        for c in ('kepco', 'kepcohist'):
            self.assertIn(c, S.RANKED_CATS)
            self.assertIn(c, S.WON_CATS)
        self.assertIn('kepcohk', S.RANKED_CATS)
        self.assertNotIn('kepcohk', S.WON_CATS)    # kWh only, no won figure
        self.assertIn('kepcohk', S.ORDERED_CATS)
        self.assertIn('kepcohk', S.COOLDOWNS)
        self.assertIn('kepco', S.ORDERED_CATS)
        self.assertNotIn('kepcohist', S.ORDERED_CATS)   # compose() orders the pairs by metric, newest first
        self.assertIn('kepco', S.COOLDOWNS)       # cooled AND stamped through the one table
        self.assertIn('kepcohist', S.COOLDOWNS)
        src = open(S.__file__, encoding='utf-8').read()
        for needle in ('- "kepco" lines are', '- "kepcohist" lines set',
                       "uses_kepco = bool({'kepco', 'kepcohk', 'kepcohist', 'kepcohouse'} & cats)",
                       "uses_kosis = bool({'national', 'kepcohk', 'infant'} & cats)",
                       '- "kepcohk" lines set', "pool += guarded(kepco_hk_facts, kepco_key, kosis_key)",
                       "('bigdata.kepco.co.kr', 'https://bigdata.kepco.co.kr')",
                       "pool += guarded(kepco_facts, kepco_key, kosis_key)", "pool += guarded(kepco_hist_facts, kepco_key)",
                       "kepco_key = config.get('kepco_key')"):
            self.assertIn(needle, src)


class DailySlot(unittest.TestCase):
    """--daily=<cat>: busroutes' own 10:30 launchd slot, 12 September 2026.
    The same-day guard is the point. The stop-level feed lags about four
    days and had advanced every day for 64 days when the slot was added, so
    the day it stalls is the one an unattended job must notice: without the
    guard it posts the same day's card, streak line and all, and nothing
    else here would call that a fault."""

    def setUp(self):
        self._info = S.RANKED_CARD_INFO.pop('busroutes', None)

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('busroutes', None)
        if self._info is not None:
            S.RANKED_CARD_INFO['busroutes'] = self._info

    def test_the_same_data_day_is_refused(self):
        S.RANKED_CARD_INFO['busroutes'] = {'map_day': '20260908'}
        dup, why = S.daily_already_posted(
            'busroutes', {'daily_last_day': {'busroutes': '20260908'}})
        self.assertTrue(dup)
        self.assertIn('20260908', why)

    def test_a_new_data_day_posts(self):
        S.RANKED_CARD_INFO['busroutes'] = {'map_day': '20260909'}
        self.assertEqual(
            S.daily_already_posted('busroutes', {'daily_last_day': {'busroutes': '20260908'}}),
            (False, ''))

    def test_a_first_run_posts(self):
        S.RANKED_CARD_INFO['busroutes'] = {'map_day': '20260908'}
        self.assertEqual(S.daily_already_posted('busroutes', {}), (False, ''))

    def test_the_guard_reads_the_day_not_the_clock(self):
        # A day the feed skipped is not the same day, however recent the
        # last post; and the same day is the same day however old it is.
        S.RANKED_CARD_INFO['busroutes'] = {'map_day': '20260908'}
        state = {'daily_last_day': {'busroutes': '20260908'},
                 'last_busroutes_at': '2026-09-01T00:00:00+00:00'}
        self.assertTrue(S.daily_already_posted('busroutes', state)[0])

    def test_a_vein_without_a_data_day_has_no_guard_and_says_so(self):
        dup, why = S.daily_already_posted('kopis', {'daily_last_day': {'kopis': 'x'}})
        self.assertFalse(dup)
        self.assertIn('no same-day guard', why)

    def test_the_stamp_records_the_posted_day(self):
        S.RANKED_CARD_INFO['busroutes'] = {'map_day': '20260908'}
        state = {}
        S.stamp_daily_day(state, 'busroutes')
        self.assertEqual(state['daily_last_day'], {'busroutes': '20260908'})

    def test_the_stamp_leaves_a_vein_without_a_day_alone(self):
        state = {}
        S.stamp_daily_day(state, 'kopis')
        self.assertNotIn('daily_last_day', state)

    def test_the_flag_is_recognised_and_takes_the_only_path(self):
        # The unknown-argument refusal must exempt --daily=<cat>, or the slot
        # refuses to run every morning; and a --daily vein must be ONLY_CAT,
        # or the rotation's selector answers the slot with any card at all.
        src = Path(S.__file__).read_text()
        self.assertIn("not a.startswith(_DAILY_PREFIX)", src)
        self.assertIn("if DAILY_CAT:\n    ONLY_CAT = DAILY_CAT", src)
        self.assertEqual(S._DAILY_PREFIX, '--daily=')

    def test_the_live_post_stamps_the_day(self):
        # Beside cat_last_at in the one place a live post is recorded, so a
        # hand-run --only in the morning also stops a --daily repeat.
        src = Path(S.__file__).read_text()
        self.assertIn("state.setdefault('cat_last_at', {})[primary] = state['last_success_at']\n"
                      "    stamp_daily_day(state, primary)", src)


class BusRoutesOpener(unittest.TestCase):
    """His wording, 12 September 2026: "On the buses", no "today". The card
    shows a day four days behind the feed, so a selector-written "today"
    was false on every post. The registry entry is what the fixed-opener
    pass reads, so the pin is on both the words and the wiring."""

    def test_the_opener_is_his_and_carries_no_today(self):
        self.assertEqual(S.BUSROUTES_OPENER_EN, 'On the buses')
        self.assertEqual(S.BUSROUTES_OPENER_KO, '서울의 버스')
        self.assertNotIn('today', S.BUSROUTES_OPENER_EN)
        self.assertNotIn('오늘', S.BUSROUTES_OPENER_KO)

    def test_the_registry_entry_carries_it(self):
        src = Path(S.__file__).read_text()
        self.assertIn("'opener_en': BUSROUTES_OPENER_EN, 'opener_ko': BUSROUTES_OPENER_KO,", src)
        # And the selector is told it is replaced, so it stops inventing one.
        self.assertIn('its opener is FIXED and written by Python ("On the buses")', src)


class RouteMapWords(unittest.TestCase):
    """The route maps' caption and alt carry his bus-stops-map sentence with
    the backdrop's live count, 12 September 2026."""

    INFO = {'day_en': 'September 8',
            'map_caption': 'Stops on each route, September 8: not necessarily its full path',
            'map_routes': [('Busiest: Route 2211', '#d70000', '2211'),
                           ('2nd-busiest: Route 5515', '#e08a1e', '5515'),
                           ('Quietest: Route 1226', '#000000', '1226')]}

    def test_caption_and_alt_name_the_dots_and_the_count(self):
        caption, alt = S.route_map_words(self.INFO, 11236)
        dots = 'The map is composed of gray dots that represent each of Seoul’s 11,236 bus stops.'
        self.assertEqual(caption, self.INFO['map_caption'] + '. ' + dots)
        self.assertIn(dots, alt)
        self.assertTrue(alt.startswith('Map of 3 Seoul bus routes, September 8: Busiest: Route 2211; '))
        self.assertTrue(alt.endswith('Not necessarily each route’s full official path.'))

    def test_the_poster_reads_the_count_off_the_backdrop_it_draws(self):
        src = Path(S.__file__).read_text()
        self.assertIn('map_caption, map_alt = route_map_words(info, len(seoul_stops), served)', src)
        self.assertIn("caption=map_caption)", src)


class SlottedBusCards(unittest.TestCase):
    """Four bus cards have launchd slots of their own since 12 September
    2026 (busroutes 10:30, busstops 11:30, nightbus 18:30 daily; busweekend
    Fridays 11:00): --daily=<cat>'s same-day guard reads the registry
    entry's map_day, so every slotted vein must record one, and its opener
    must be Python's, since a selector's "today" is false on a card four
    days behind the feed."""

    # ⚠️ None of these has a live slot any more (nightbus retired 13 Sep,
    # busroutes/busstops 14 Sep, stations 22 Sep 2026; busweekend's Friday
    # slot stays), but --daily=<cat> is still how a hand-run posts one, so
    # the registry contract holds for all five.
    SLOTTED = ('busroutes', 'busstops', 'nightbus', 'busweekend', 'stations')

    def _entry(self, cat):
        src = Path(S.__file__).read_text()
        i = src.index(f"RANKED_CARD_INFO['{cat}'] = {{")
        return src[i:src.index('\n\n', i)]

    def test_every_slotted_vein_records_its_data_day(self):
        for cat in self.SLOTTED:
            self.assertIn("'map_day'", self._entry(cat), cat)

    def test_every_slotted_vein_fixes_its_opener(self):
        for cat in self.SLOTTED:
            self.assertIn("'opener_en'", self._entry(cat), cat)

    def test_the_subway_opener_is_fixed_and_carries_no_today(self):
        # stations joined the slots on 12 September 2026 (14:30 daily). Since
        # 20 September its registry entry also carries the map pins, so the
        # one generic fifth-reply block posts the station map; it must NOT
        # carry day_en, which compose() would fly as a second masthead line
        # over the one STATION_DAY already gives this card.
        self.assertEqual(S.STATIONS_OPENER_EN, 'On the subway')
        self.assertEqual(S.STATIONS_OPENER_KO, '서울의 지하철')
        entry = self._entry('stations')
        self.assertNotIn('map_routes', entry)
        self.assertIn("'map_pins'", entry)
        self.assertNotIn("'day_en'", entry)
        src = Path(S.__file__).read_text()
        self.assertIn('its opener is FIXED and written by Python ("On the subway")', src)

    def test_the_night_bus_opener_is_his_and_carries_no_tonight(self):
        self.assertEqual(S.NIGHTBUS_OPENER_EN, 'On the night buses')
        self.assertEqual(S.NIGHTBUS_OPENER_KO, '서울의 심야버스')
        src = Path(S.__file__).read_text()
        self.assertIn('its opener is FIXED and written by Python ("On the night buses")', src)


class ServedStopsOnTheMap(unittest.TestCase):
    """12 September 2026, his ask: the footnote counted stops served (a
    boarding, either direction) while the map drew the longest direction's
    listed stops, and a reader who counted found them a stop or two apart.
    The served stops are dots on the line now, so the dots ARE the footnote,
    and a served stop Seoul's stop table cannot place is named, never
    silently dropped."""

    def setUp(self):
        self.stop_rows = BusRouteMapStops.STOP_ROWS
        self.bus_rows = [dict(r, GTON_TNOPE='5') for r in BusRouteMapStops.BUS_ROWS]
        # 143's stop C took no boarding that day: listed on the line, not served.
        for r in self.bus_rows:
            if r['RTE_NO'] == '143' and r['STOPS_ID'] == '101000060':
                r['GTON_TNOPE'] = '0'

    def _stub(self):
        return Stub({'busStopLocationXyInfo': ok('busStopLocationXyInfo', self.stop_rows),
                     'CardBusStatisticsServiceNew': ok('CardBusStatisticsServiceNew', self.bus_rows)})

    def test_served_is_the_footnotes_rule_not_the_lines(self):
        with self._stub():
            routes, _, served = S.bus_route_map_stops('key', '20260906', ['143'], with_served=True)
        self.assertEqual(len(routes['143']), 3)            # the line: every listed stop
        self.assertEqual(served['143']['count'], 2)        # the footnote: boarded stops
        self.assertEqual(served['143']['points'], [(127.00, 37.50), (127.01, 37.51)])

    def test_a_served_stop_outside_the_table_is_counted_but_not_placed(self):
        with self._stub():
            _, _, served = S.bus_route_map_stops('key', '20260906', ['272'], with_served=True)
        self.assertEqual(served['272'], {'points': [], 'count': 1})

    def test_the_two_value_form_is_unchanged(self):
        with self._stub():
            out = S.bus_route_map_stops('key', '20260906', ['143'])
        self.assertEqual(len(out), 2)

    def test_the_caption_names_the_dots_and_any_stop_it_could_not_place(self):
        info = {'day_en': 'September 8',
                'map_caption': 'Stops on each route, September 8: not necessarily its full path',
                'map_routes': [('Busiest: Route 2211', '#d70000', '2211'),
                               ('2nd-busiest: Route 5515', '#e08a1e', '5515')]}
        served = {'2211': {'points': [(0, 0)] * 39, 'count': 39},
                  '5515': {'points': [(0, 0)] * 31, 'count': 32}}
        caption, alt = S.route_map_words(info, 11236, served)
        self.assertIn('The coloured dots are the stops each route served that day.', caption)
        self.assertIn('1 of Route 5515’s 32 served stops lies outside Seoul’s stop table and is not drawn.', caption)
        self.assertNotIn('Route 2211’s', caption)          # nothing missing, nothing said
        self.assertIn('1 of Route 5515’s 32 served stops', alt)
        self.assertTrue(alt.endswith('Not necessarily each route’s full official path.'))

    def test_without_served_the_words_are_as_before(self):
        info = {'day_en': 'September 8', 'map_caption': 'Stops on each route, September 8: x',
                'map_routes': [('Busiest: Route 2211', '#d70000', '2211')]}
        caption, alt = S.route_map_words(info, 11236)
        self.assertNotIn('coloured dots', caption)
        self.assertNotIn('coloured dots', alt)


class KepcoHouseCard(unittest.TestCase):
    """KEPCO's own per-household averages by district, 12 September 2026.
    What would ship it wrong: a month read with an unpadded digit (404,
    exactly like an unpublished month), a partial answer read as the month,
    a district with no English name, and a figure of ours where only
    KEPCO's published rows belong."""

    def rows(self):
        out = []
        for i, (city, use, bill) in enumerate([('서초구', 273.4, 44475), ('관악구', 178.1, 24600),
                                                ('중구', 210.0, 30000)]):
            out.append({'year': '2026', 'month': '06', 'metro': '서울특별시', 'city': city,
                        'houseCnt': 100 + i, 'powerUsage': use, 'bill': bill})
        while len(out) < 25:
            out.append({'year': '2026', 'month': '06', 'metro': '서울특별시', 'city': '강남구',
                        'houseCnt': 1, 'powerUsage': 200.0, 'bill': 30000})
        return out

    def run_with(self, by_month):
        import subprocess as real_subprocess
        urls = []

        def run(cmd, **kw):
            url = cmd[-1]; urls.append(url)
            y = int(url.split('year=')[1][:4]); m = url.split('month=')[1][:2]
            v = by_month.get((y, int(m)), {'errCd': '404', 'errMsg': 'NotFound'})
            body = {'data': v} if isinstance(v, list) else v
            return types.SimpleNamespace(stdout=json.dumps(body, ensure_ascii=False), returncode=0)
        S.subprocess.run = run
        S._KEPCO_HOUSE_CACHE.clear()
        try:
            return S.kepco_house_facts('KEY'), urls
        finally:
            S.subprocess.run = real_subprocess.run

    def tearDown(self):
        S.RANKED_CARD_INFO.pop('kepcohouse', None)
        S._KEPCO_HOUSE_CACHE.clear()

    def newest(self):
        first = S.datetime.now(S.SEOUL_TZ).date().replace(day=1)
        last = (first - S.timedelta(days=1)).replace(day=1)
        return last.year, last.month

    def test_four_published_rows_in_a_fixed_order_and_nothing_computed(self):
        y, m = self.newest()
        facts, urls = self.run_with({(y, m): self.rows()})
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('Most used: Seocho-gu', '273 kWh'), ('Least used: Gwanak-gu', '178 kWh'),
                          ('Highest bill: Seocho-gu', '₩44,475'), ('Lowest bill: Gwanak-gu', '₩24,600')])
        self.assertEqual(facts[0]['label_ko'], '가장 많이 씀: 서초구')
        self.assertEqual((facts[2]['num'], facts[2]['unit']), (44475, 'won'))
        info = S.RANKED_CARD_INFO['kepcohouse']
        self.assertEqual(info['dateline_en'], f'Average per household, {S.MONTHS_EN[m - 1]} {y}')
        self.assertEqual(info['opener_en'], 'Household electricity in Seoul')
        self.assertNotIn('All districts', ' '.join(f['label_en'] for f in facts))

    def test_the_month_is_zero_padded_in_the_url(self):
        y, m = self.newest()
        _, urls = self.run_with({(y, m): self.rows()})
        self.assertIn(f'month={m:02d}&', urls[0])
        self.assertNotIn(f'month={m}&' if m < 10 else 'month=x', urls[0])

    def test_a_partial_month_a_bad_row_and_no_key_withhold(self):
        y, m = self.newest()
        facts, _ = self.run_with({(y, m): self.rows()[:10]})
        self.assertEqual(facts, [])
        bad = self.rows(); bad[0]['bill'] = 'n/a'
        facts, _ = self.run_with({(y, m): bad})
        self.assertEqual(facts, [])
        self.assertNotIn('kepcohouse', S.RANKED_CARD_INFO)
        self.assertEqual(S.kepco_house_facts(None), [])


class RailCommuterCard(unittest.TestCase):
    """Korail's commuter-rail stations inside Seoul, one month, 12 September
    2026. What would ship it wrong: a Busan station folded onto a Seoul
    name (교대(부산) → 교대), a line bracket NOT folded (서울(경의선) is Seoul
    Station), a station outside Seoul counted, and a join that came back
    nearly empty being read as a quiet month."""

    ROWS = [{'stn_nm': '용산', 'run_ym': '202607', 'ride_nope': '1555978', 'goff_nope': '1'},
            {'stn_nm': '서울', 'run_ym': '202607', 'ride_nope': '918534', 'goff_nope': '1'},
            {'stn_nm': '서울(경의선)', 'run_ym': '202607', 'ride_nope': '93870', 'goff_nope': '1'},
            {'stn_nm': '교대(부산)', 'run_ym': '202607', 'ride_nope': '9999999', 'goff_nope': '1'},
            {'stn_nm': '수원', 'run_ym': '202607', 'ride_nope': '948439', 'goff_nope': '1'},
            {'stn_nm': '회기', 'run_ym': '202607', 'ride_nope': '753793', 'goff_nope': '1'},
            {'stn_nm': '옛달', 'run_ym': '202606', 'ride_nope': '5', 'goff_nope': '1'}]
    INSIDE = {'용산', '서울', '교대', '회기'} | {f'역{i}' for i in range(20)}

    def setUp(self):
        self._real = (S._korail_fetch, S.station_coords, S.seoul_bus_stop_coord_map,
                      S.stations_in_seoul, S.RAILCOMMUTER_CACHE, S.RAILCOMMUTER_MIN_STATIONS)
        S._korail_fetch = lambda key, op, n, page=1: list(self.ROWS)
        S.station_coords = lambda key: {n: (127.0 + i / 1000, 37.5) for i, n in enumerate(sorted(self.INSIDE | {'수원'}))}
        S.seoul_bus_stop_coord_map = lambda key: {'1': (127.0, 37.5)}
        S.stations_in_seoul = lambda coords, stops, within_km=None: set(self.INSIDE)
        S.RAILCOMMUTER_CACHE = _Path(_tempfile.mkdtemp()) / 'railcommuter_cache.json'
        S.RAILCOMMUTER_MIN_STATIONS = 3

    def tearDown(self):
        (S._korail_fetch, S.station_coords, S.seoul_bus_stop_coord_map,
         S.stations_in_seoul, S.RAILCOMMUTER_CACHE, S.RAILCOMMUTER_MIN_STATIONS) = self._real
        S.RANKED_CARD_INFO.pop('railcommuter', None)

    def test_seoul_stations_only_lines_folded_cities_excluded(self):
        facts = S.rail_commuter_facts('G', 'A')
        self.assertEqual([(f['label_en'], f['value_en']) for f in facts],
                         [('Busiest: Yongsan', '1,555,978'), ('2nd-busiest: Seoul Station', '1,012,404'),
                          ('3rd-busiest: Hoegi', '753,793'), ('All Seoul stations', '3,322,175')])
        self.assertEqual(facts[1]['label_ko'], '두 번째로 붐빔: 서울역')
        info = S.RANKED_CARD_INFO['railcommuter']
        self.assertEqual(info['dateline_en'], 'Boardings in July 2026')
        self.assertEqual(info['cross_dateline_en'], 'Commuter rail boardings, July 2026')
        self.assertEqual(info['cross_dateline_ko'], '2026년 7월 광역철도 승차')
        self.assertEqual(info['cross_emoji'], '🚆')
        self.assertEqual(info['opener_en'], 'Seoul’s commuter rail')
        self.assertIn('inside Seoul', info['note_en'])
        # No year: the dateline above already reads "July 2026" (22 September 2026).
        self.assertTrue(info['note_en'].endswith(' July is the latest month for which data is available.'))
        self.assertTrue(info['note_ko'].endswith(' 7월은 데이터가 공개된 가장 최근 달.'))

    def test_the_map_pins_the_three_with_their_coordinates(self):
        S.rail_commuter_facts('G', 'A')
        info = S.RANKED_CARD_INFO['railcommuter']
        self.assertEqual([lab for lab, _, _ in info['map_pins']],
                         ['Busiest: Yongsan', '2nd-busiest: Seoul Station', '3rd-busiest: Hoegi'])
        self.assertEqual(len({xy for _, _, xy in info['map_pins']}), 3)   # three distinct points
        self.assertEqual(info['map_title'], 'Commuter rail boardings for July 2026')
        self.assertIn('gray dots that represent each of Seoul’s 1 bus stops', info['map_caption'])
        self.assertTrue(info['map_alt'].startswith('Map of the three busiest Korail commuter-rail stations in Seoul, July 2026: busiest (Yongsan)'))
        self.assertNotIn('map_routes', info)
        self.assertNotIn('map_day', info)

    def test_an_old_flat_cache_entry_is_recomputed(self):
        S.RAILCOMMUTER_CACHE.write_text(json.dumps({'202607': {'용산': 1}}))
        self.assertEqual(len(S.rail_commuter_facts('G', 'A')), 4)
        self.assertIn('coords', json.loads(S.RAILCOMMUTER_CACHE.read_text())['202607'])

    def test_the_month_is_cached_and_the_cache_is_reused(self):
        S.rail_commuter_facts('G', 'A')
        cache = json.loads(S.RAILCOMMUTER_CACHE.read_text())
        self.assertEqual(set(cache), {'202607'})
        self.assertNotIn('교대', cache['202607']['rides'])
        self.assertEqual(set(cache['202607']), {'rule', 'rides', 'coords', 'stops'})
        self.assertEqual(cache['202607']['stops'], 1)
        S.station_coords = lambda key: (_ for _ in ()).throw(AssertionError('coords refetched'))
        self.assertEqual(len(S.rail_commuter_facts('G', 'A')), 4)

    def test_a_thin_join_no_month_or_no_key_withhold(self):
        S.RAILCOMMUTER_MIN_STATIONS = 20
        self.assertEqual(S.rail_commuter_facts('G', 'A'), [])
        self.assertNotIn('railcommuter', S.RANKED_CARD_INFO)
        S.RAILCOMMUTER_MIN_STATIONS = 3
        S._korail_fetch = lambda key, op, n, page=1: []
        self.assertEqual(S.rail_commuter_facts('G', 'A'), [])
        self.assertEqual(S.rail_commuter_facts(None, 'A'), [])
        self.assertEqual(S.rail_commuter_facts('G', None), [])


class LatestNoteFreshness(unittest.TestCase):
    """latest_is_notable()/latest_clause()/with_latest(): the sentence is
    dropped when a period is no more than one degree removed from today's
    own, necessarily-incomplete day/week/month, his call, 13 September
    2026. Pinned against an injected `today` rather than the real calendar,
    since the card-level tests above are anchored to fixed fixture dates
    that drift in and out of "fresh" as real time passes (see busweekend's
    note in BusHistoryCards)."""

    def setUp(self):
        self.today = S.date(2026, 9, 13)

    def test_a_date_is_notable_only_when_more_than_a_day_behind(self):
        self.assertFalse(S.latest_is_notable(S.date(2026, 9, 13), 'date', self.today))  # today
        self.assertFalse(S.latest_is_notable(S.date(2026, 9, 12), 'date', self.today))  # yesterday
        self.assertTrue(S.latest_is_notable(S.date(2026, 9, 11), 'date', self.today))   # two days back

    def test_a_week_is_notable_only_when_more_than_seven_days_behind(self):
        self.assertFalse(S.latest_is_notable(S.date(2026, 9, 12), 'week', self.today))  # ends yesterday
        self.assertFalse(S.latest_is_notable(S.date(2026, 9, 6), 'week', self.today))   # exactly 7 days back
        self.assertTrue(S.latest_is_notable(S.date(2026, 9, 5), 'week', self.today))    # 8 days back

    def test_a_month_is_notable_only_when_more_than_a_calendar_month_behind(self):
        self.assertFalse(S.latest_is_notable(S.date(2026, 8, 1), 'month', self.today))  # last month
        self.assertFalse(S.latest_is_notable(S.date(2026, 8, 31), 'month', self.today))  # same, later day
        self.assertTrue(S.latest_is_notable(S.date(2026, 7, 15), 'month', self.today))  # two months back
        self.assertTrue(S.latest_is_notable(S.date(2025, 9, 1), 'month', self.today))   # a year back

    def test_latest_clause_is_empty_when_not_notable(self):
        # Against the injected today (13 September), never the real clock:
        # written without it, these two tests went red on 14 September when
        # the 12th stopped being yesterday.
        self.assertEqual(S.latest_clause('September 12', '9월 12일', S.date(2026, 9, 12), 'date',
                                         today=self.today), ('', ''))
        en, ko = S.latest_clause('September 11', '9월 11일', S.date(2026, 9, 11), 'date',
                                today=self.today)
        self.assertEqual(en, 'September 11 is the latest date for which data is available')
        self.assertEqual(ko, '9월 11일은 데이터가 공개된 가장 최근 날짜')

    def test_with_latest_leaves_the_footnote_unchanged_when_not_notable(self):
        note_en, note_ko = S.with_latest('A caveat.', '주의사항.', 'September 12', '9월 12일',
                                         S.date(2026, 9, 12), today=self.today)
        self.assertEqual((note_en, note_ko), ('A caveat.', '주의사항.'))

    def test_with_latest_appends_when_notable(self):
        note_en, note_ko = S.with_latest('A caveat.', '주의사항.', 'September 11', '9월 11일',
                                         S.date(2026, 9, 11), today=self.today)
        self.assertEqual(note_en, 'A caveat. September 11 is the latest date for which data is available.')
        self.assertEqual(note_ko, '주의사항. 9월 11일은 데이터가 공개된 가장 최근 날짜.')
        # A fragment footnote (no closing period) joins with a middle dot instead.
        note_en, note_ko = S.with_latest('a fragment', '단편', 'September 11', '9월 11일',
                                         S.date(2026, 9, 11), today=self.today)
        self.assertEqual(note_en, 'a fragment · September 11 is the latest date for which data is available')

    def test_latest_is_notable_needs_a_real_unit(self):
        with self.assertRaises(ValueError):
            S.latest_is_notable(S.date(2026, 1, 1), 'year', self.today)


class TitleWordsAreNotRepeated(unittest.TestCase):
    """strip_title_words(): a row drops the subject its own title names, his
    call, 6 October 2026, and keeps it when the title does not."""

    def run_strip(self, cat, en, ko, opener_en, opener_ko):
        lines = [{'cat': cat, 'label_en': en, 'label_ko': ko}]
        S.strip_title_words(lines, opener_en, opener_ko)
        return lines[0]['label_en'], lines[0]['label_ko']

    def test_each_card_named_twice_on_the_feed(self):
        cases = [
            ('stations', 'Total subway boardings', '전체 지하철 승차 인원',
             'On the subway', '서울의 지하철', 'Total boardings', '전체 승차 인원'),
            ('nightbus', 'Total night-bus boardings', '심야버스 전체 승차 인원',
             'On the night buses', '서울의 심야버스', 'Total boardings', '전체 승차 인원'),
            ('air', 'Air-quality monitors reporting live', '실시간으로 보고하는 대기질 측정소',
             'Seoul’s air quality, right now', '지금 서울의 대기질',
             'Monitors reporting live', '실시간으로 보고하는 측정소'),
            ('bike', 'Ttareungi stations with no bike left right now', '서울 전역 따릉이 거치대 수',
             'Ttareungi bikes, right now', '지금 서울의 따릉이',
             'Stations with no bike left', '서울 전역 거치대 수'),
            ('culture', 'Museums in Seoul', '서울의 박물관 수',
             "A year at Seoul's museums", '서울 박물관의 1년', 'Museums', '박물관 수'),
            ('property', 'Most paid for an apartment (Gangnam-gu)', '가장 비싸게 팔린 아파트, 강남구',
             'The apartment market, one month', '한 달의 아파트 시장',
             'Most paid (Gangnam-gu)', '가장 비싸게 팔린 아파트, 강남구'),
            ('airport', 'Passengers through Gimpo International Airport, July 2006',
             '김포공항 이용객, 2006년 7월', 'Through Gimpo International Airport',
             '김포국제공항에서', 'Passengers, July 2006', '이용객, 2006년 7월'),
        ]
        for cat, en, ko, op_en, op_ko, want_en, want_ko in cases:
            with self.subTest(cat=cat):
                self.assertEqual(self.run_strip(cat, en, ko, op_en, op_ko),
                                 (want_en, want_ko))

    def test_a_title_that_does_not_name_the_subject_keeps_the_row_whole(self):
        for cat, en, ko in (('stations', 'Total subway boardings', '전체 지하철 승차 인원'),
                            ('nightbus', 'Total night-bus boardings', '심야버스 전체 승차 인원'),
                            ('bike', 'Ttareungi stations citywide', '서울 전역 따릉이 거치대 수')):
            with self.subTest(cat=cat):
                self.assertEqual(self.run_strip(cat, en, ko, 'Seoul on the move',
                                                '움직이는 서울'), (en, ko))

    def test_another_veins_row_is_never_touched(self):
        self.assertEqual(self.run_strip('transport', 'Total subway boardings', '전체 지하철 승차 인원',
                                        'On the subway', '서울의 지하철'),
                         ('Total subway boardings', '전체 지하철 승차 인원'))


@unittest.mock.patch.object(S, 'SOURCE_CHECKS', True)
class SourceChecks(unittest.TestCase):
    """The source-check framework, 7 October 2026: a failed check withholds
    its own vein for the run, says why, and touches nothing else."""

    def test_a_failed_check_withholds_only_that_vein(self):
        def bad():
            S.require(False, 'feed is arrivals only')
        def good():
            return ['fact']
        with unittest.mock.patch('builtins.print'):
            self.assertEqual(S.guarded(bad), [])
        self.assertEqual(S.guarded(good), ['fact'])
        self.assertIn('bad: feed is arrivals only', S.SOURCE_CHECK_FAILURES[-1])

    def test_any_other_error_is_not_swallowed(self):
        def broken():
            raise KeyError('x')
        with self.assertRaises(KeyError):
            S.guarded(broken)

    def test_reconcile_holds_its_tolerance(self):
        S.reconcile('same', 100, 100, 0)
        S.reconcile('close', 104, 100, 0.05)
        with self.assertRaises(S.SourceCheckFailed):
            S.reconcile('far', 106, 100, 0.05)
        with self.assertRaises(S.SourceCheckFailed):
            S.reconcile('nothing to check', 100, None, 0.05)

    def test_build_pool_wraps_every_harvester(self):
        import inspect
        src = inspect.getsource(S.build_pool)
        bare = [l for l in src.splitlines() if 'pool += ' in l and 'guarded(' not in l]
        self.assertEqual(bare, [])


class GimpoSourceChecks(AirportMonthRidesTheMasthead):
    @unittest.mock.patch.object(S, 'SOURCE_CHECKS', True)
    def test_a_one_direction_total_fails(self):
        import subprocess as real_subprocess

        def run(cmd, **kw):
            xml = ('<response><body><items><item><Airport>김포</Airport>'
                   '<subpassenger>100</subpassenger><Arrpassenger>100</Arrpassenger>'
                   '<Deppassenger>100</Deppassenger><Subflgt>1</Subflgt>'
                   '</item></items></body></response>')
            return types.SimpleNamespace(stdout=xml, returncode=0)
        S.subprocess.run = run
        try:
            with self.assertRaises(S.SourceCheckFailed):
                S.kac_facts('KEY')
        finally:
            S.subprocess.run = real_subprocess.run

class SourceFixesOctober7(unittest.TestCase):
    """Faults the 7 October 2026 provenance pass found, each pinned."""

    def test_a_day_is_never_replaced_by_one_with_fewer_stations(self):
        h = {'days': {'20260701': {'서울': [1, 1], '청량리': [2, 2]}}}
        S.korail_history_add(h, {'20260701': {'서울': [1, 1]}}, complete=True)
        self.assertIn('청량리', h['days']['20260701'])

    def test_the_oldest_day_of_a_capped_fetch_is_not_stored(self):
        h = {'days': {}}
        S.korail_history_add(h, {'20260701': {'a': [1, 1]}, '20260702': {'a': [1, 1]}})
        self.assertEqual(set(h['days']), {'20260702'})

    def test_seoksu_in_anyang_is_never_inside_seoul(self):
        stops = [(126.89, 37.43)]
        self.assertEqual(S.stations_in_seoul({'석수': (126.89, 37.43)}, stops), set())
        rows = [{'SBWY_ROUT_LN_NM': '경부선', 'SBWY_STNS_NM': '석수', 'GTON_TNOPE': '5'}]
        master = ({('경부선', '석수'): (126.89, 37.43)}, {'석수': [(126.89, 37.43)]})
        self.assertEqual(S.station_rows_in_seoul(rows, master, stops)[0], [])

class RushAndTrafficOctober7(unittest.TestCase):
    def test_a_decimal_speed_is_a_speed(self):
        import subprocess as real
        xml = ('<TrafficInfo><RESULT><CODE>INFO-000</CODE></RESULT>'
               '<row><prcs_spd>49.3</prcs_spd></row></TrafficInfo>')
        S.subprocess.run = lambda *a, **k: types.SimpleNamespace(stdout=xml, returncode=0)
        try:
            self.assertEqual(S._traffic_speed('K', '1'), 49)
        finally:
            S.subprocess.run = real.run

    def test_the_rush_cache_gives_way_to_a_newer_month(self):
        real = S._rush_month
        newest = f"{S.datetime.now(S.SEOUL_TZ).date().replace(day=1):%Y%m}"
        agg = {f'역{i}': [0] * 24 for i in range(20)}
        for i, h in enumerate(agg.values()):
            h[S.RUSH_AM], h[S.RUSH_PM] = 300_000 + i * 5_000, 100_000
        S._rush_month = lambda key, m: agg if m == newest else {}
        real_lookup = S.en_lookup
        S.en_lookup = lambda name, table: name
        try:
            state = {'rush_cache': {'month': '202607', 'picks': [['old', 1, 1]]}}
            S.rush_facts('K', state)
            self.assertEqual(state['rush_cache']['month'], newest)
        finally:
            S._rush_month, S.en_lookup = real, real_lookup

class WeekendHolidays(unittest.TestCase):
    def test_a_holiday_on_a_weekend_is_still_a_holiday(self):
        h = {'holidays': {'2026': ['20260302', '20260525', '20260817', '20261005']},
             'holiday_names': {'2026': {'20260525': ['부처님 오신 날', "Buddha's Birthday"],
                                        '20261005': ['개천절', 'National Foundation Day']}}}
        got = S.kr_holidays(h, 2026)
        for d in ('20260301', '20260815', '20261003', '20260524', '20260523'):
            self.assertIn(d, got)
        self.assertNotIn('20261004', got)    # a substitute on a solar date adds no weekend

class SpotlightBaselineKeyedOnReading(unittest.TestCase):
    def test_the_reading_time_not_the_logger_time_sets_the_slot(self):
        import seoul_index_crowd_log as L
        rows = [{'at': f'2026-09-{d:02d} 21:05', 'weekday': 'Wed', 'hour': 21, 'area': 'X',
                 'mid': 100, 'ppltn_time': f'2026-09-{d:02d} 20:35'} for d in (2, 9, 16)]
        self.assertEqual(L.baseline('X', 'Wed', 20, rows), (100, 3))
        self.assertIsNone(L.baseline('X', 'Wed', 21, rows))


class AvgGapGate(unittest.TestCase):
    """The widest average-bill gap is offered once per sales quarter
    (art academies against internet cafés five times, 31 Jul to 24 Oct 2026)."""

    def setUp(self):
        self._q = dict(S.SALES_Q)
        S.SALES_Q.update(en='2026 Q2', ko='2026년 2분기')

    def tearDown(self):
        S.SALES_Q.clear(); S.SALES_Q.update(self._q)

    def _pool(self):
        return ([{'cat': 'avgbill', 'id': f'avg_{k}'} for k in ('a', 'b', 'c', 'd')]
                + [{'cat': 'avgbill', 'id': 'avggap_a'}, {'cat': 'avgbill', 'id': 'avggap_d'}])

    def ids(self, pool):
        return {f['id'] for f in pool}

    def test_open_until_the_quarter_has_posted(self):
        self.assertEqual(len(S.apply_avggap_gate(self._pool(), {})), 6)
        self.assertEqual(len(S.apply_avggap_gate(self._pool(), {'last_avggap_q': '2026 Q1'})), 6)

    def test_closed_drops_the_pair_and_both_ends(self):
        out = S.apply_avggap_gate(self._pool(), {'last_avggap_q': '2026 Q2'})
        self.assertEqual(self.ids(out), {'avg_b', 'avg_c'})

    def test_no_quarter_never_closes_it(self):
        S.SALES_Q['en'] = None
        self.assertEqual(len(S.apply_avggap_gate(self._pool(), {'last_avggap_q': None})), 6)


if __name__ == '__main__':
    unittest.main(verbosity=1)

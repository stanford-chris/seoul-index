"""Tests for the 17 Aug 2026 selection fixes: the vein floor, the repeat guard
and the spotlight flat-card check. No network, no model call, no posting."""
import sys, unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

sys.argv = ['test']
sys.path.insert(0, str(Path(__file__).resolve().parent))
import seoul_index_post as S
# These fixtures are synthetic feeds, which fail the source checks by design;
# the checks themselves are tested in test_seoul_index_source_checks.py.
S.SOURCE_CHECKS = False
import unittest.mock
import seoul_index_card as C

# ⚠️ compose() ends by checking its labels against the pool's own with a model
# call (see check_labels). These tests promise no network and no model call, so
# the CALL is switched off here: what they exercise is selection and composition, and a
# live checker would make them slow, non-deterministic and quota-hungry. The
# checker's own behavior is tested in test_seoul_index_labels.py.
S.CHECK_LABELS = False
S.REFUSE_UNTRANSLATED = False   # fixtures leave Korean to the selector


def f(fid, cat):
    return {'id': fid, 'cat': cat, 'label_en': fid, 'value_en': '1',
            'estimated': False, 'pair': None}


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


POOL = ([f(f'crowd{i}', 'crowd') for i in range(8)]
        + [f(f'world{i}', 'world') for i in range(6)]
        + [f(f'culture{i}', 'culture') for i in range(4)]
        + [f(f'air{i}', 'air') for i in range(2)])          # too small to promote


class RestingLows(unittest.TestCase):
    """The Gangseo riverbank closed the crowd card three days running, 28 to
    30 December 2026."""
    NOW = datetime(2026, 12, 31, 12, 0)

    def lows(self, *recs):
        import json, tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'cards.jsonl'
            p.write_text('\n'.join(r if isinstance(r, str) else json.dumps(r) for r in recs))
            with unittest.mock.patch.object(S, 'CARD_LOG', p):
                return S.resting_lows(self.NOW)

    def card(self, at, *rows, cats=('crowd',)):
        return {'at': at, 'cats': list(cats), 'lines': [{'label': l, 'value': v} for l, v in rows]}

    def test_the_emptiest_place_rests_and_the_busy_ones_do_not(self):
        self.assertEqual(self.lows(self.card(
            '2026-12-30 08:34:58', ('The crowd at Gangnam Station', '37,000'),
            ('In Myeongdong', '35,000'), ('At the Gangseo riverbank', '150'))), {'the Gangseo riverbank'})

    def test_shares_count_too_with_or_without_the_article(self):
        for label in ('the Gangseo riverbank', 'Gangseo riverbank'):
            self.assertEqual(self.lows(self.card(
                '2026-12-29 16:33:54', ('Yeonnam-dong', '31.9%'), (label, '9.6%'))), {'the Gangseo riverbank'})

    def test_an_old_card_another_vein_and_a_lone_row_rest_nothing(self):
        rows = (('In Jamsil', '900'), ('On Nodeul Island', '350'))
        self.assertEqual(self.lows(
            self.card('2026-12-26 12:00:00', *rows), self.card('2026-12-30 12:00:00', *rows, cats=('air',)),
            self.card('2026-12-30 12:00:00', rows[1]), 'not json', {'cats': ['crowd']}), set())

    def test_no_log_rests_nothing(self):
        with unittest.mock.patch.object(S, 'CARD_LOG', Path('/nonexistent/x')):
            self.assertEqual(S.resting_lows(self.NOW), set())

    def test_the_window_steps_over_a_resting_place_and_keeps_its_size(self):
        rest = {'the Gangseo riverbank', 'Nodeul Island'}
        self.assertTrue(any(s['en'] in rest for s in S.CROWD_SPOTS))
        for i in range(len(S.CROWD_SPOTS)):
            got = [s['en'] for s in S.crowd_window({'crowd_i': i}, rest)]
            self.assertEqual(len(set(got)), S.CROWD_WINDOW)
            self.assertFalse(rest & set(got))


class VeinFloor(unittest.TestCase):
    def test_never_posted_vein_is_promoted_and_pool_narrowed(self):
        pool, cat = S.promote_starved(POOL, {'cat_last_at': {'crowd': ago(0)}})
        self.assertIn(cat, ('world', 'culture'))
        self.assertTrue(all(x['cat'] == cat for x in pool))

    def test_never_posted_beats_merely_old(self):
        state = {'cat_last_at': {'crowd': ago(0), 'world': ago(90)}}
        _, cat = S.promote_starved(POOL, state)
        self.assertEqual(cat, 'culture')          # never posted at all

    def test_oldest_wins_when_all_have_posted(self):
        state = {'cat_last_at': {'crowd': ago(1), 'world': ago(20),
                                 'culture': ago(9), 'air': ago(99)}}
        _, cat = S.promote_starved(POOL, state)
        self.assertEqual(cat, 'world')

    def test_small_vein_never_promoted(self):
        # 'air' has 2 facts and the longest wait, but cannot fill a card.
        state = {'cat_last_at': {'crowd': ago(1), 'world': ago(1),
                                 'culture': ago(1), 'air': ago(999)}}
        pool, cat = S.promote_starved(POOL, state)
        self.assertIsNone(cat)
        self.assertEqual(len(pool), len(POOL))

    def test_nothing_starved_leaves_pool_untouched(self):
        fresh = {c: ago(1) for c in ('crowd', 'world', 'culture', 'air')}
        pool, cat = S.promote_starved(POOL, {'cat_last_at': fresh})
        self.assertIsNone(cat)
        self.assertIs(pool, POOL)

    def test_no_two_promotions_running(self):
        # Every promotable vein has led before, so nothing is waiting to debut
        # and the alternation rule holds. ⚠️ Leave a never-posted vein in this
        # fixture and the test passes for the wrong reason: the debut override
        # below would fire and the guard would never be exercised at all.
        # ⚠️ Ages must stay UNDER SEVERE_STARVE_DAYS too, for the same reason:
        # this tests the ORDINARY alternation rule, not its own override below.
        state = {'cat_last_at': {'crowd': ago(1), 'world': ago(6),
                                 'culture': ago(9)},
                 'last_cat': 'world', 'last_promoted_cat': 'world'}
        _, cat = S.promote_starved(POOL, state)
        self.assertIsNone(cat)

    def test_never_posted_vein_overrides_the_alternation_rule(self):
        # 'culture' has never led a card, so a promotion may follow a promotion.
        state = {'cat_last_at': {'crowd': ago(1), 'world': ago(20)},
                 'last_cat': 'world', 'last_promoted_cat': 'world'}
        _, cat = S.promote_starved(POOL, state)
        self.assertEqual(cat, 'culture')

    def test_debut_override_does_not_reach_a_vein_too_small_to_promote(self):
        # The only never-posted vein here is 'air', and 2 facts cannot fill a
        # card. It must not count as a debut waiting: if it did, 'world' would
        # be promoted back to back on a queue that can never actually drain.
        # ⚠️ world's age must stay under SEVERE_STARVE_DAYS too, or the severe
        # override (a separate exception, tested below) fires instead and the
        # test passes without ever exercising the debut-only guard it names.
        small = ([f(f'world{i}', 'world') for i in range(6)]
                 + [f(f'air{i}', 'air') for i in range(2)])
        state = {'cat_last_at': {'world': ago(6)},
                 'last_cat': 'world', 'last_promoted_cat': 'world'}
        _, cat = S.promote_starved(small, state)
        self.assertIsNone(cat)

    def test_severely_overdue_vein_overrides_the_alternation_rule(self):
        # world has posted before (so this is not a debut) and the alternation
        # rule would ordinarily hold it back one more post — except it has now
        # gone past SEVERE_STARVE_DAYS, which is the second, narrower exception
        # (see SEVERE_STARVE_DAYS and promote_starved's back_to_back check).
        state = {'cat_last_at': {'crowd': ago(1), 'world': ago(S.SEVERE_STARVE_DAYS),
                                 'culture': ago(9)},
                 'last_cat': 'world', 'last_promoted_cat': 'world'}
        _, cat = S.promote_starved(POOL, state)
        self.assertEqual(cat, 'world')

    def test_just_under_severe_still_respects_the_alternation_rule(self):
        # One day short of SEVERE_STARVE_DAYS: the ordinary alternation rule
        # still applies and world must wait its turn like anything else.
        state = {'cat_last_at': {'crowd': ago(1),
                                 'world': ago(S.SEVERE_STARVE_DAYS - 1),
                                 'culture': ago(9)},
                 'last_cat': 'world', 'last_promoted_cat': 'world'}
        _, cat = S.promote_starved(POOL, state)
        self.assertIsNone(cat)

    def test_promotion_resumes_after_an_ordinary_post(self):
        state = {'cat_last_at': {'crowd': ago(1)},
                 'last_cat': 'crowd', 'last_promoted_cat': 'world'}
        _, cat = S.promote_starved(POOL, state)
        self.assertIsNotNone(cat)

    def test_vein_repeating_its_last_card_is_not_promoted(self):
        # 28 November 2026: weather (one card a month) was promoted on every
        # run from 24 November with the October card it had already posted,
        # the repeat guard refused it and compose() raised. With every line
        # it offers already on its last card, the next-oldest vein goes.
        last = sorted(S.content_key(x) for x in POOL if x['cat'] == 'world')
        state = {'cat_last_at': {'crowd': ago(1), 'world': ago(S.SEVERE_STARVE_DAYS + 3),
                                 'culture': ago(S.SEVERE_STARVE_DAYS + 1)},
                 'last_cat': 'wxday', 'last_promoted_cat': 'wxday',
                 'last_card_by_cat': {'world': last}}
        pool, cat = S.promote_starved(POOL, state)
        self.assertEqual(cat, 'culture')
        self.assertTrue(all(x['cat'] == 'culture' for x in pool))

    def test_only_stale_vein_starved_means_no_promotion(self):
        last = sorted(S.content_key(x) for x in POOL if x['cat'] == 'world')
        state = {'cat_last_at': {'crowd': ago(1), 'world': ago(30),
                                 'culture': ago(1)},
                 'last_card_by_cat': {'world': last}}
        pool, cat = S.promote_starved(POOL, state)
        self.assertIsNone(cat)
        self.assertEqual(len(pool), len(POOL))

    def test_vein_with_one_new_line_is_still_promoted(self):
        # A new figure on any line is something new to say (the fertility
        # card's 0.748 -> 0.799), so the floor still reaches the vein.
        last = sorted(S.content_key(x) for x in POOL if x['cat'] == 'world')[:-1]
        state = {'cat_last_at': {'crowd': ago(1), 'world': ago(30),
                                 'culture': ago(1)},
                 'last_card_by_cat': {'world': last}}
        _, cat = S.promote_starved(POOL, state)
        self.assertEqual(cat, 'world')

    def test_unparseable_stamp_counts_as_starved_not_as_a_crash(self):
        state = {'cat_last_at': {'crowd': 'not-a-date', 'world': ago(0),
                                 'culture': ago(0)}}
        _, cat = S.promote_starved(POOL, state)
        self.assertEqual(cat, 'crowd')


class RepeatGuard(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def fake_select(self, answers):
        """Stand in for the claude -p call, returning canned picks in turn and
        recording the pool it was handed each time."""
        it = iter(answers)

        def _sel(pool, state):
            self.calls.append({x['id'] for x in pool})
            return {'picks': [{'id': i} for i in next(it)]}
        return _sel

    def test_verbatim_repeat_is_rejected_then_replaced(self):
        state = {'recent_cards': [['a', 'b', 'c', 'd']]}
        pool = [f(x, 'spending') for x in 'abcdefgh']
        S.select = self.fake_select([['a', 'b', 'c', 'd'], ['e', 'f', 'g']])
        sel = S.select_fresh(pool, state)
        self.assertEqual(S.card_signature(sel['picks']), ['e', 'f', 'g'])

    def test_rejected_ids_are_withheld_from_the_retry(self):
        state = {'recent_cards': [['a', 'b', 'c', 'd']]}
        pool = [f(x, 'spending') for x in 'abcdefgh']
        S.select = self.fake_select([['a', 'b', 'c', 'd'], ['e', 'f', 'g']])
        S.select_fresh(pool, state)
        self.assertEqual(self.calls[1] & {'a', 'b', 'c', 'd'}, set())

    def test_three_shared_lines_is_a_repeat_even_when_the_fourth_moves(self):
        """The six spending cards of Aug 2026: same top three, fourth line
        moving. Verbatim matching missed this; the overlap rule must not."""
        state = {'recent_cards': [['karaoke', 'books', 'chicken', 'motels']]}
        pool = [f(x, 'spending') for x in
                ('karaoke', 'books', 'chicken', 'motels', 'billiards', 'pcbang',
                 'pets', 'cafes')]
        S.select = self.fake_select([
            ['karaoke', 'books', 'chicken', 'billiards'],   # 3 shared: reject
            ['pcbang', 'pets', 'cafes'],
        ])
        sel = S.select_fresh(pool, state)
        self.assertEqual(S.card_signature(sel['picks']), ['cafes', 'pcbang', 'pets'])

    def test_two_shared_lines_is_allowed(self):
        state = {'recent_cards': [['a', 'b', 'c', 'd']]}
        pool = [f(x, 'crowd') for x in 'abcdefgh']
        S.select = self.fake_select([['a', 'b', 'e']])
        sel = S.select_fresh(pool, state)
        self.assertEqual(S.card_signature(sel['picks']), ['a', 'b', 'e'])
        self.assertEqual(len(self.calls), 1)          # no wasted model call

    def test_gives_up_and_posts_rather_than_skipping_the_slot(self):
        state = {'recent_cards': [['a', 'b', 'c']]}
        pool = [f(x, 'crowd') for x in 'abc']
        S.select = self.fake_select([['a', 'b', 'c']] * S.SELECT_RETRIES)
        sel = S.select_fresh(pool, state)
        self.assertEqual(S.card_signature(sel['picks']), ['a', 'b', 'c'])
        self.assertEqual(len(self.calls), S.SELECT_RETRIES)

    def test_promoted_vein_only_rejects_verbatim(self):
        """A promoted vein's pool is deliberately tiny, so the overlap rule
        would reject every card it can build. strict=False must let a 2-of-3
        overlap through, but still catch an exact repeat."""
        state = {'recent_cards': [['c1', 'c2', 'c3']]}
        pool = [f(x, 'culture') for x in ('c1', 'c2', 'c3', 'c4')]
        S.select = self.fake_select([['c1', 'c2', 'c3'], ['c1', 'c2', 'c4']])
        sel = S.select_fresh(pool, state, strict=False)
        self.assertEqual(S.card_signature(sel['picks']), ['c1', 'c2', 'c4'])

    def test_a_veins_own_last_card_is_refused_however_old(self):
        """The national card of 30 Aug, 15 and 23 Sep 2026: long gone from
        recent_cards, still the vein's own last card. Refused even on a
        promoted (non-strict) run, and the five-line vein reaches its other
        card instead of being handed the whole pool back."""
        pool = [dict(f(x, 'national'), value_en=v) for x, v in
                (('pop_seoul', '9.3m'), ('pop_korea', '51.2m'),
                 ('pop_share', '18.2%'), ('fert_korea', '0.799'),
                 ('fert_seoul', '0.632'))]
        last = S.content_signature(['fert_korea', 'fert_seoul', 'pop_share'], pool)
        state = {'recent_cards': [], 'last_card_by_cat': {'national': last}}
        S.select = self.fake_select([['fert_korea', 'fert_seoul', 'pop_share'],
                                     ['pop_seoul', 'pop_korea', 'pop_share']])
        sel = S.select_fresh(pool, state, strict=False)
        self.assertEqual(S.card_signature(sel['picks']),
                         ['pop_korea', 'pop_seoul', 'pop_share'])
        self.assertEqual(self.calls[1], {'pop_seoul', 'pop_korea', 'pop_share'})

    def test_same_lines_with_new_figures_are_a_new_card(self):
        """Fertility moved from 0.748 to 0.799 between 19 and 30 Aug: new data
        on the same lines is news, not a repeat."""
        old = [dict(f(x, 'national'), value_en=v) for x, v in
               (('fert_korea', '0.748'), ('fert_seoul', '0.581'),
                ('pop_share', '18.2%'))]
        new = [dict(f(x, 'national'), value_en=v) for x, v in
               (('fert_korea', '0.799'), ('fert_seoul', '0.632'),
                ('pop_share', '18.2%'))]
        state = {'last_card_by_cat': {'national': S.content_signature(
            ['fert_korea', 'fert_seoul', 'pop_share'], old)}}
        S.select = self.fake_select([['fert_korea', 'fert_seoul', 'pop_share']])
        S.select_fresh(new, state, strict=False)
        self.assertEqual(len(self.calls), 1)

    def test_same_line_under_another_id_is_still_a_repeat(self):
        """tourism offers one attraction as tour_X and tourheat_X, same label
        and figure: a card on the other id reads identically and is refused,
        and neither id is offered on the retry."""
        def t(i, label, v):
            return dict(f(i, 'tourism'), label_en=label, value_en=v)
        pool = [t('tour_lw', 'Visitors to Lotte World', '337,584'),
                t('tour_aq', 'Visitors to the Lotte World Aquarium', '87,648'),
                t('tourheat_aq', 'Visitors to the Lotte World Aquarium', '87,648'),
                t('tour_sky', 'Visitors to Seoul Sky', '86,492'),
                t('tourheat_sky', 'Visitors to Seoul Sky', '86,492'),
                t('tour_gbg', 'Visitors to Gyeongbokgung', '392,189'),
                t('tour_dsg', 'Visitors to Deoksugung', '206,007'),
                t('tour_jm', 'Visitors to Jongmyo', '33,871')]
        state = {'last_card_by_cat': {'tourism': S.content_signature(
            ['tour_lw', 'tour_aq', 'tour_sky'], pool)}}
        S.select = self.fake_select([['tour_lw', 'tourheat_aq', 'tourheat_sky'],
                                     ['tour_gbg', 'tour_dsg', 'tour_jm']])
        sel = S.select_fresh(pool, state, strict=False)
        self.assertEqual(S.card_signature(sel['picks']),
                         ['tour_dsg', 'tour_gbg', 'tour_jm'])
        self.assertEqual(self.calls[1] & {'tour_aq', 'tourheat_aq',
                                          'tour_sky', 'tourheat_sky'}, set())

    def test_a_cross_pair_is_not_judged_against_one_veins_solo_card(self):
        pool = [f(x, 'tourism') for x in 'abc'] + [f(x, 'crowd') for x in 'xyz']
        state = {'last_card_by_cat': {
            'tourism': S.content_signature(list('abc'), pool)}}
        S.select = self.fake_select([['a', 'b', 'x']])
        S.select_fresh(pool, state)
        self.assertEqual(len(self.calls), 1)

    def test_a_card_too_short_to_compose_is_asked_for_again(self):
        """The bare population pair, 24 Sep 2026 dry run: compose() would
        raise on two lines and the slot would be lost."""
        pool = [f(x, 'national') for x in
                ('pop_seoul', 'pop_korea', 'pop_share', 'fert_korea')]
        S.select = self.fake_select([['pop_seoul', 'pop_korea'],
                                     ['pop_seoul', 'pop_korea', 'pop_share']])
        sel = S.select_fresh(pool, {}, strict=False)
        self.assertEqual(len(sel['picks']), 3)
        self.assertEqual(self.calls[1], {x['id'] for x in pool})   # nothing banned

    def test_the_bare_population_pair_gets_its_share_line(self):
        pool = [dict(f('pop_seoul', 'national'), pair='share_gap'),
                dict(f('pop_korea', 'national'), pair='share_gap'),
                f('pop_share', 'national'),
                dict(f('fert_korea', 'national'), pair='fertility_gap'),
                dict(f('fert_seoul', 'national'), pair='fertility_gap')]
        S.select = self.fake_select([['pop_seoul', 'pop_korea']])
        sel = S.select_fresh(pool, {}, strict=False)
        self.assertEqual(S.card_signature(sel['picks']),
                         ['pop_korea', 'pop_seoul', 'pop_share'])
        self.assertEqual(len(self.calls), 1)

    def test_another_two_line_pair_is_not_completed(self):
        pool = [dict(f('fert_korea', 'national'), pair='fertility_gap'),
                dict(f('fert_seoul', 'national'), pair='fertility_gap'),
                f('pop_share', 'national')]
        picks = [{'id': 'fert_korea'}, {'id': 'fert_seoul'}]
        S.complete_pair(picks, pool)
        self.assertEqual(len(picks), 2)

    def test_a_two_line_vein_is_not_asked_for_a_third_line(self):
        cat = sorted(S.TWO_LINE_CATS)[0]
        pool = [f(x, cat) for x in 'ab']
        S.select = self.fake_select([['a', 'b']])
        S.select_fresh(pool, {}, strict=False)
        self.assertEqual(len(self.calls), 1)

    def test_empty_state_is_no_obstacle(self):
        pool = [f(x, 'crowd') for x in 'abc']
        S.select = self.fake_select([['a', 'b', 'c']])
        sel = S.select_fresh(pool, {})
        self.assertEqual(S.card_signature(sel['picks']), ['a', 'b', 'c'])


class SpotlightFlatness(unittest.TestCase):
    """The check lives inside spotlight_facts, which needs a live API call, so
    replay the rule itself over the values the two dead cards carried."""

    @staticmethod
    def verdict(nums):
        hi = max(nums)
        spread = (hi - min(nums)) / hi if hi else 0.0
        return (len(set(nums)) >= S.SPOTLIGHT_MIN_DISTINCT
                and spread >= S.SPOTLIGHT_MIN_SPREAD)

    def test_rejects_the_two_cards_that_prompted_this(self):
        self.assertFalse(self.verdict([11000, 11000, 11000, 6250]))   # Yeonnam-dong
        self.assertFalse(self.verdict([3250, 3250, 3750, 3250]))      # Haebangchon

    def test_keeps_the_tightest_real_keeper(self):
        self.assertTrue(self.verdict([8750, 8250, 4750]))             # Bukchon
        self.assertTrue(self.verdict([13000, 13000, 25000, 11000]))   # Sadang

    def test_rejects_three_distinct_but_near_equal_values(self):
        self.assertFalse(self.verdict([11000, 11050, 11100]))

    def test_keeps_the_smallest_place_on_the_roster(self):
        self.assertTrue(self.verdict([550, 475, 450, 150]))           # Nodeul


class NationCardNamesTheMetric(unittest.TestCase):
    """A nation card's row labels are bare place names, so the card must state
    what is measured. When the opener does not (the generic "Seoul and the
    nation"), the metric rides the masthead subtitle — above the rows — and is
    NOT left only in the source-reply credit line, where a reader of the card
    never sees it. When the opener already names the metric, nothing is added.
    Regression guard for the 21 Aug 2026 birth-rate card that shipped four bare
    numbers with no label."""

    @staticmethod
    def _nation_sel_pool(opener_en, opener_ko, pair, rows):
        # rows: [(iso, place_en, place_ko, value)], value language-neutral.
        pool = [S.fact(f'nation_{pair}_{iso}', 'nation', en, v, v,
                       pair=f'nation_{pair}', year='2024')
                for iso, en, ko, v in rows]
        sel = {'opener_en': opener_en, 'opener_ko': opener_ko,
               'opener_emoji': '👶',
               'picks': [{'id': f'nation_{pair}_{iso}', 'label_en': en,
                          'label_ko': ko, 'emoji': ''}
                         for iso, en, ko, v in rows]}
        return sel, pool

    FERTILITY = [('USA', 'United States', '미국', '1.63'),
                 ('JPN', 'Japan', '일본', '1.15'),
                 ('KOR', 'South Korea', '대한민국', '0.75'),
                 ('SEOUL', 'Seoul', '서울', '0.58')]

    def test_generic_opener_lifts_metric_onto_the_card(self):
        sel, pool = self._nation_sel_pool(
            'Seoul and the nation', '서울과 전국', 'fertility', self.FERTILITY)
        c = S.compose(sel, pool)
        # On the card face, above the rows:
        self.assertEqual(c['dateline_en'], 'Births per woman')
        self.assertEqual(c['dateline_ko'], '여성 1명당 출생아 수')
        # Not duplicated in the credit line...
        self.assertNotIn('Births per woman', c['src_en'])
        # ...and present exactly once in the alt text (so screen readers get it).
        self.assertEqual(c['en_body'].count('Births per woman'), 1)
        # The scope/vintage stays in the footnote, unchanged.
        self.assertEqual(c['note_en'], 'Seoul against whole countries, 2024')

    def test_opener_that_names_the_metric_adds_nothing(self):
        sel, pool = self._nation_sel_pool(
            'Births per woman', '여성 1명당 출생아 수', 'fertility', self.FERTILITY)
        c = S.compose(sel, pool)
        self.assertEqual(c['dateline_en'], '')      # no subtitle — opener said it
        self.assertEqual(c['dateline_ko'], '')
        self.assertNotIn('Births per woman', c['src_en'])  # never in the credit


class ScopedVeinHeadsItsOwnGroup(unittest.TestCase):
    """A scope must never fly over lines it does not describe.

    Regression guard for the card posted 22 Aug 2026, which crossed Seoul
    Library membership with the live crowd and came out as:

        Seoul by the numbers:
        60s: 14,003
        Estimated crowd in Gwanghwamun right now: 11,000
        Teens: 10,917
        Seoul Station: 7,750
        Crowds are KT-estimated · Members of Seoul Library

    "60s" and "Teens" count library members, and the only thing on the card
    saying so sat in the footnote next to a KT caveat, where it reads as
    attribution. The vein carries "own post, never mixed" for exactly this
    reason, but a cross-vein collision overrides that rule and takes the opener
    generic, so the opener could not carry the meaning either.

    The fix is NOT to fly the descriptor as a masthead: it would then sit above
    the Gwanghwamun crowd line and claim it as library members too. It heads its
    own group, over its own lines.
    """

    LIBRARY = [('library_60', '60s', '60대', '14,003', 14003),
               ('library_10', 'Teens', '10대', '10,917', 10917)]
    CROWD = [('crowd_Gwanghwamun', 'Estimated crowd in Gwanghwamun right now',
              '지금 광화문의 추정 인파', '11,000', 11000),
             ('crowd_Seoul Station', 'Estimated crowd at Seoul Station right now',
              '지금 서울역의 추정 인파', '7,750', 7750)]

    def _sel_pool(self, rows):
        pool, picks = [], []
        for fid, en, ko, v, n in rows:
            cat = fid.split('_')[0]
            pool.append(S.fact(fid, cat, en, v, v, pair=f'{cat}_pair',
                               estimated=(cat == 'crowd'), pin=(cat == 'library'),
                               num=n, unit='people', label_ko=None))
            picks.append({'id': fid, 'label_en': en, 'label_ko': ko, 'emoji': ''})
        return ({'opener_en': 'Seoul by the numbers', 'opener_ko': '숫자로 보는 서울',
                 'opener_emoji': '🏙️', 'picks': picks}, pool)

    def _subheads(self, items):
        return [it['subhead'] for it in items if 'subhead' in it]

    def _rows_under(self, items, subhead):
        out, on = [], False
        for it in items:
            if 'subhead' in it:
                on = it['subhead'] == subhead
                continue
            if on:
                out.append(it['label'])
        return out

    def test_descriptor_heads_its_own_lines_not_the_card(self):
        c = S.compose(*self._sel_pool(self.LIBRARY + self.CROWD))
        self.assertTrue(c['grouped'])
        self.assertEqual(self._subheads(c['items_en']),
                         ['Members of Seoul Library', 'Right now'])
        # Each subhead covers ITS OWN lines and no others. This is the assertion
        # that a masthead lift would fail.
        self.assertEqual(self._rows_under(c['items_en'], 'Members of Seoul Library'),
                         ['60s', 'Teens'])
        self.assertEqual(len(self._rows_under(c['items_en'], 'Right now')), 2)
        # Off the masthead: _card_payload suppresses it on a grouped card, so a
        # non-empty dateline here would print the scope over all four lines.
        self.assertEqual(S._card_payload(c, 'en')[3], '')

    def test_descriptor_leaves_the_footnote_when_it_heads_a_group(self):
        c = S.compose(*self._sel_pool(self.LIBRARY + self.CROWD))
        self.assertNotIn('Members of Seoul Library', c['note_en'])
        self.assertNotIn('서울도서관 등록 회원', c['note_ko'])
        # The KT caveat is a warning about the numbers, not a key to them, and
        # stays where it was.
        self.assertIn('KT', c['note_en'])
        # Once, on the card face, in the alt text a screen reader gets.
        self.assertEqual(c['en_body'].count('Members of Seoul Library'), 1)

    def test_korean_card_groups_too(self):
        c = S.compose(*self._sel_pool(self.LIBRARY + self.CROWD))
        self.assertEqual(self._subheads(c['items_ko']),
                         ['서울도서관 등록 회원', '지금'])
        self.assertEqual(c['ko_body'].count('서울도서관 등록 회원'), 1)

    def test_own_post_library_card_is_unchanged(self):
        """No live lines, no grouping: the opener carries the meaning there."""
        c = S.compose(*self._sel_pool(self.LIBRARY + [
            ('library_20', '20s', '20대', '9,800', 9800)]))
        self.assertFalse(c['grouped'])
        self.assertEqual(self._subheads(c['items_en']), [])
        self.assertIn('Members of Seoul Library', c['note_en'])

    def test_a_period_vein_heads_a_group_instead_of_the_masthead(self):
        """Same fault, other route in: infant/daynight/water/price carry their
        scope as a PERIOD, which lifted to the masthead over the live lines.
        The age band is the case that bites — it is the only thing saying which
        of the four child series the bare years belong to."""
        S.INFANT_PERIOD['en'], S.INFANT_PERIOD['ko'] = 'Under-ones', '0세'
        try:
            rows = [('infant_2016', '2016', '2016년', '75,536', 75536),
                    ('infant_2025', '2025', '2025년', '41,600', 41600)]
            c = S.compose(*self._sel_pool(rows + self.CROWD))
            self.assertTrue(c['grouped'])
            self.assertEqual(self._subheads(c['items_en']),
                             ['Under-ones', 'Right now'])
            self.assertEqual(self._rows_under(c['items_en'], 'Under-ones'),
                             ['2016', '2025'])
            self.assertEqual(S._card_payload(c, 'en')[3], '')
        finally:
            S.INFANT_PERIOD['en'] = S.INFANT_PERIOD['ko'] = None

    def test_two_scoped_veins_do_not_group(self):
        """No single head is true, so nothing is promoted and every scope stays
        in the footnote: the old behavior, which is merely cramped, not wrong."""
        rows = (self.LIBRARY[:1] + self.CROWD[:1] +
                [('complaint_2019', '2019', '2019년', '412,000', 412000),
                 ('complaint_2024', '2024', '2024년', '498,000', 498000)])
        c = S.compose(*self._sel_pool(rows))
        self.assertFalse(c['grouped'])
        self.assertIn('Members of Seoul Library', c['note_en'])
        self.assertIn('Reports to Seoul', c['note_en'])

    def test_the_two_scope_tables_cannot_drift(self):
        """DESCRIPTOR_SCOPES is the single source of the words; compose() reads
        it for the footnote and the subhead alike. If a vein is ever listed in
        one place only, the card says one thing and the footnote another."""
        for cat, (en, ko) in S.DESCRIPTOR_SCOPES.items():
            self.assertTrue(en and ko, f'{cat} is missing a language')
            self.assertIn(cat, S.SCOPED_CATS,
                          f'{cat} has a descriptor but would never group')


# Coincidence cards are off (COINCIDENCE_CARDS); this class tests the
# dormant layout, so it switches them on for its own tests only.
@unittest.mock.patch.object(S, 'COINCIDENCE_CARDS', True)
class TourismBoxofficeCrossPairGroupsBySpan(unittest.TestCase):
    """A tourism+boxoffice CROSS_PAIR puts a whole month's visitors beside one
    day's admissions on the same card. Flagged live, 30 Aug 2026
    (https://bsky.app/profile/seoul-index.bsky.social/post/3mudkt6v5d42v):
    neither span could be lifted to a single masthead (they disagree), so both
    sat inline in one footnote line with nothing tying either one to the lines
    it actually covers. period_grouped fixes this the way metric_grouped and
    the live+scoped "grouped" layout already fix the same shape of problem
    elsewhere: draw each span once, as a subhead over its own lines.
    """

    def _pool_and_sel(self):
        S.TOUR_M['en'], S.TOUR_M['ko'] = 'June 2026', '2026년 6월'
        S.TOUR_M['month_en'], S.TOUR_M['month_ko'] = 'June', '6월'
        S.BOXOFFICE_D['en'], S.BOXOFFICE_D['ko'] = '30 August', '8월 30일'
        S.BOXOFFICE_D['month_en'], S.BOXOFFICE_D['month_ko'] = 'August', '8월'
        pool = [
            S.fact('bo_1', 'boxoffice', '"The Odyssey"', '92,090', '92,090',
                  label_ko='"오디세이"', pin=True, num=92090, unit='people'),
            S.fact('tour_aq', 'tourism', 'Visitors to the Lotte World Aquarium',
                  '87,648', '87,648', label_ko='롯데월드 아쿠아리움 방문객',
                  pin=True, num=87648, unit='people'),
            S.fact('tour_sky', 'tourism', 'Visitors to Seoul Sky', '86,492',
                  '86,492', label_ko='서울스카이 방문객', pin=True,
                  num=86492, unit='people'),
        ]
        picks = [{'id': f['id'], 'emoji': ''} for f in pool]
        sel = {'opener_en': 'Seoul by the numbers',
              'opener_ko': '숫자로 보는 서울', 'opener_emoji': '', 'picks': picks}
        return sel, pool

    def tearDown(self):
        for d in (S.TOUR_M, S.BOXOFFICE_D):
            for k in list(d):
                d[k] = None

    def _subheads(self, items):
        return [it['subhead'] for it in items if 'subhead' in it]

    def _rows_under(self, items, subhead):
        out, on = [], False
        for it in items:
            if 'subhead' in it:
                on = it['subhead'] == subhead
                continue
            if on:
                out.append(it['label'])
        return out

    def test_the_card_is_recognised_as_a_cross_pair_and_groups_by_span(self):
        c = S.compose(*self._pool_and_sel())
        self.assertTrue(c['period_grouped'])
        self.assertFalse(c['grouped'], 'not the live+scoped mechanism')

    def test_each_span_heads_only_its_own_lines(self):
        c = S.compose(*self._pool_and_sel())
        self.assertEqual(self._subheads(c['items_en']),
                         ['30 August', 'The entire month of June'])
        self.assertEqual(
            self._rows_under(c['items_en'], '30 August'),
            ['Admissions, "The Odyssey"'])
        self.assertEqual(
            self._rows_under(c['items_en'], 'The entire month of June'),
            ['Visitors to the Lotte World Aquarium',
             'Visitors to Seoul Sky'])

    def test_korean_card_groups_too(self):
        c = S.compose(*self._pool_and_sel())
        self.assertEqual(self._subheads(c['items_ko']),
                         ['8월 30일', '6월 한 달 전체'])

    def test_the_span_is_not_also_left_in_the_footnote(self):
        """It now heads a group instead — saying it twice is the fault this
        exists to fix, in a new shape. The exact day DOES legitimately appear
        now (in the subhead itself, via en_body/ko_body), just not a second
        time in the footnote proper (note_en/note_ko)."""
        c = S.compose(*self._pool_and_sel())
        self.assertNotIn('Paid-admission sites', c['note_en'])
        self.assertNotIn('most-watched', c['note_en'])
        self.assertNotIn('30 August', c['note_en'])
        self.assertNotIn('June 2026', c['note_en'])
        self.assertEqual(c['en_body'].count('30 August'), 1)
        self.assertEqual(c['en_body'].count('The entire month of June'), 1)

    def test_no_masthead_flies_over_the_whole_card(self):
        """Neither span is true of every line, so lifting either as a single
        dateline would misstate the other vein's lines — the same reasoning
        _card_payload already applies to a live+scoped grouped card."""
        c = S.compose(*self._pool_and_sel())
        self.assertEqual(S._card_payload(c, 'en')[3], '')
        self.assertEqual(S._card_payload(c, 'ko')[3], '')

    def test_check_masthead_is_not_fooled_by_the_grouping(self):
        """check_masthead's own guard (grouped or period_grouped) must see
        this card as already explained, not flag it for having no masthead."""
        c = S.compose(*self._pool_and_sel())
        found = S.check_masthead(c['lines'], c['dateline_en'], c['dateline_ko'],
                                 c['grouped'] or c['period_grouped'],
                                 log=lambda m: None)
        self.assertEqual(found, [])


# Coincidence cards are off (COINCIDENCE_CARDS); this class tests the
# dormant layout, so it switches them on for its own tests only.
@unittest.mock.patch.object(S, 'COINCIDENCE_CARDS', True)
class PropertySpendingCrossPairGroupsBySpan(unittest.TestCase):
    """period_grouped generalised 18 September 2026 (Chris's standing rule:
    a card carrying a date shows it on a clear second line under the title,
    never buried only in the footnote) beyond the one hardcoded pair that
    had actually shipped (tourism/boxoffice). property (MOLIT_M, a filing
    MONTH) and spending (SALES_Q, a sales QUARTER) are the second real
    pair: both carry unit='won', so `cross_vein_pairs()` can link them on a
    near-magnitude coincidence exactly as it does tourism/boxoffice
    ('people'), and their periods come from two independent sources, so
    they can genuinely disagree. Mirrors
    TourismBoxofficeCrossPairGroupsBySpan above, proving the same mechanism
    now fires for a pair the old hardcoded `{'tourism', 'boxoffice'} <=
    precats` check could never have reached."""

    def _pool_and_sel(self):
        S.MOLIT_M['en'], S.MOLIT_M['ko'] = 'July 2026', '2026년 7월'
        S.SALES_Q['en'], S.SALES_Q['ko'] = '2026 Q2', '2026년 2분기'
        pool = [
            S.fact('apt_1', 'property', 'Apartment sales filed, Gangnam-gu',
                  '₩820,000,000', '₩820,000,000', pin=True,
                  num=820_000_000, unit='won'),
            S.fact('sales_food', 'spending', 'Food and beverage',
                  '₩790,000,000', '₩790,000,000', pin=True,
                  num=790_000_000, unit='won'),
            S.fact('sales_retail', 'spending', 'Retail',
                  '₩610,000,000', '₩610,000,000', pin=True,
                  num=610_000_000, unit='won'),
        ]
        picks = [{'id': f['id'], 'emoji': ''} for f in pool]
        sel = {'opener_en': 'Seoul by the numbers',
              'opener_ko': '숫자로 보는 서울', 'opener_emoji': '', 'picks': picks}
        return sel, pool

    def tearDown(self):
        for d in (S.MOLIT_M, S.SALES_Q):
            for k in list(d):
                d[k] = None

    def _subheads(self, items):
        return [it['subhead'] for it in items if 'subhead' in it]

    def _rows_under(self, items, subhead):
        out, on = [], False
        for it in items:
            if 'subhead' in it:
                on = it['subhead'] == subhead
                continue
            if on:
                out.append(it['label'])
        return out

    def test_the_card_is_recognised_as_a_cross_pair_and_groups_by_span(self):
        c = S.compose(*self._pool_and_sel())
        self.assertTrue(c['period_grouped'])
        self.assertFalse(c['grouped'], 'not the live+scoped mechanism')

    def test_each_span_heads_only_its_own_lines(self):
        c = S.compose(*self._pool_and_sel())
        self.assertEqual(self._subheads(c['items_en']),
                         ['Apartment filings, July 2026',
                          'Estimated sales, citywide, 2026 Q2'])
        self.assertEqual(
            self._rows_under(c['items_en'], 'Apartment filings, July 2026'),
            ['Apartment sales filed, Gangnam-gu'])
        # _cross_pair_hints() prefixes every 'spending' line with its own
        # metric word on a genuine cross-pair card (see _CROSS_HINT) --
        # unrelated to this fix, but real behaviour the fixture runs into.
        self.assertEqual(
            self._rows_under(c['items_en'], 'Estimated sales, citywide, 2026 Q2'),
            ['Quarterly spending, Food and beverage',
             'Quarterly spending, Retail'])

    def test_korean_card_groups_too(self):
        c = S.compose(*self._pool_and_sel())
        self.assertEqual(self._subheads(c['items_ko']),
                         ['아파트 실거래 신고, 2026년 7월', '서울 전체 추정 매출, 2026년 2분기'])

    def test_the_span_is_not_also_left_in_the_footnote(self):
        c = S.compose(*self._pool_and_sel())
        self.assertNotIn('Apartment filings', c['note_en'])
        self.assertNotIn('Estimated sales, citywide', c['note_en'])
        self.assertEqual(c['en_body'].count('Apartment filings, July 2026'), 1)
        self.assertEqual(c['en_body'].count('Estimated sales, citywide, 2026 Q2'), 1)

    def test_no_masthead_flies_over_the_whole_card(self):
        c = S.compose(*self._pool_and_sel())
        self.assertEqual(S._card_payload(c, 'en')[3], '')
        self.assertEqual(S._card_payload(c, 'ko')[3], '')

    def test_check_masthead_is_not_fooled_by_the_grouping(self):
        c = S.compose(*self._pool_and_sel())
        found = S.check_masthead(c['lines'], c['dateline_en'], c['dateline_ko'],
                                 c['grouped'] or c['period_grouped'],
                                 log=lambda m: None)
        self.assertEqual(found, [])

    def test_spending_and_avgbill_sharing_one_period_do_not_double_group(self):
        """spending and avgbill are two views of the SAME dataset (SALES_Q)
        and always share its period, so pairing them with EACH OTHER must
        never trip period_grouped -- there is no real disagreement to draw
        two subheads over, and the ordinary single-dateline lift (per_pairs,
        further down in compose()) already handles this card correctly.
        Needs a genuine cross_vein_pairs() coincidence (near-equal 'won'
        magnitudes across the two categories) to clear
        _validate_card_categories at all, same as every other cross-pair
        test here -- picked purely to exercise that gate, not to resemble a
        real spending/avgbill pairing (their real magnitudes -- a whole
        district's turnover against one transaction's size -- are never
        actually close)."""
        S.SALES_Q['en'], S.SALES_Q['ko'] = '2026 Q2', '2026년 2분기'
        pool = [
            S.fact('sales_food', 'spending', 'Food and beverage',
                  '₩800,000', '₩800,000', pin=True, num=800_000, unit='won'),
            S.fact('sales_retail', 'spending', 'Retail',
                  '₩770,000', '₩770,000', pin=True, num=770_000, unit='won'),
            S.fact('avg_food', 'avgbill', 'Food and beverage',
                  '₩780,000', '₩780,000', pin=True, num=780_000, unit='won'),
        ]
        picks = [{'id': f['id'], 'emoji': ''} for f in pool]
        sel = {'opener_en': 'Seoul by the numbers',
              'opener_ko': '숫자로 보는 서울', 'opener_emoji': '', 'picks': picks}
        c = S.compose(sel, pool)
        self.assertFalse(c['period_grouped'])
        self.assertEqual(c['dateline_en'], '2026 Q2')


class BoxofficeScopeMatchesWhatIsActuallyOnTheCard(unittest.TestCase):
    """The footnote must never claim "the day's four most-watched" unless
    all four are actually on this card. TourismBoxofficeCrossPairGroupsBySpan
    above already covers the tourism+boxoffice combination (period_grouped
    strips the claim entirely there); this covers the sibling path a
    LIVE-category cross-pair takes (grouped, not period_grouped), which had
    the identical wording bug with nothing guarding it."""

    def tearDown(self):
        for k in list(S.BOXOFFICE_D):
            S.BOXOFFICE_D[k] = None

    def test_own_vein_card_still_claims_all_four(self):
        # The ordinary case: boxoffice is the card's only category, all four
        # of its own facts are present, and the count claim is true.
        S.BOXOFFICE_D['en'], S.BOXOFFICE_D['ko'] = '27 August', '8월 27일'
        pool = [S.fact(f'bo_{i}', 'boxoffice', f'"Film {i}"', str(1000 * i),
                       str(1000 * i), label_ko=f'"영화 {i}"', pin=True)
                for i in range(1, 5)]
        picks = [{'id': f['id'], 'emoji': ''} for f in pool]
        sel = {'opener_en': 'Cinema admissions in Seoul',
              'opener_ko': '서울 극장가 관객수', 'opener_emoji': '', 'picks': picks}
        c = S.compose(sel, pool)
        self.assertIn('four most-watched', c['note_en'])
        self.assertIn('네 편', c['note_ko'])
        # What the figures count, his call (30 September 2026).
        self.assertIn('Admissions on Seoul screens, the day’s four most-watched',
                      c['note_en'])
        self.assertIn('서울 극장 관객수, 그날 상위 네 편', c['note_ko'])

    def test_a_live_vein_cross_pair_does_not_claim_four(self):
        # boxoffice contributes exactly ONE line here, paired with a LIVE
        # category (crowd) rather than a scoped one, so this takes the
        # 'grouped' path, not 'period_grouped' -- the path that had no fix.
        S.BOXOFFICE_D['en'], S.BOXOFFICE_D['ko'] = '30 August', '8월 30일'
        pool = [
            S.fact('bo_1', 'boxoffice', '"Small Film"', '4,652', '4,652',
                  label_ko='"작은 영화"', pin=True, num=4652, unit='people'),
            S.fact('crowd_1', 'crowd', 'Estimated crowd, Nodeul Island',
                  '4,500', '4,500', label_ko='노들섬 추정 인구',
                  pin=True, num=4500, unit='people', estimated=True),
            S.fact('crowd_2', 'crowd', 'Estimated crowd, Ttukseom',
                  '4,300', '4,300', label_ko='뚝섬 추정 인구',
                  pin=True, num=4300, unit='people', estimated=True),
        ]
        picks = [{'id': f['id'], 'emoji': ''} for f in pool]
        sel = {'opener_en': 'Seoul by the numbers',
              'opener_ko': '숫자로 보는 서울', 'opener_emoji': '', 'picks': picks}
        c = S.compose(sel, pool)
        self.assertTrue(c['grouped'])
        self.assertFalse(c['period_grouped'])
        self.assertIn('Seoul screens', c['note_en'])
        self.assertNotIn('most-watched', c['note_en'])
        self.assertNotIn('four', c['note_en'])
        self.assertIn('서울 극장 관객수', c['note_ko'])
        self.assertNotIn('상위', c['note_ko'])
        # The footnote reads in the card's order (30 September 2026): the
        # box office rows come first, so what they count leads, and the KT
        # caveat for the "Right now" crowd rows below them comes last.
        self.assertEqual(c['note_en'],
                         'Admissions on Seoul screens · Crowds are KT-estimated')
        self.assertEqual(c['note_ko'], '서울 극장 관객수 · 인구는 KT 추정')


class LibraryRatioOnTheCard(unittest.TestCase):
    """The "1 in N" beside a library count is a ratio between two publishers.

    The numerator is Seoul Library's members and the denominator is KOSIS's
    registered population of that age — and the two do NOT cover the same
    people: 서울도서관's 준회원 class is open to any Korean national with no Seoul
    connection at all, and 정회원 covers people who work or study in Seoul while
    living elsewhere. So the card may state the ratio and must never state a
    share, which is what "Members need not live in Seoul" is doing in the
    footnote. A card that ships the ratio without it is misreporting, and
    nothing in the rendered output would look wrong.
    """

    RATIO = [('library_30', '30s', '30대', '70,339 (1 in 21)', 70339),
             ('library_10', 'Teens', '10대', '10,921 (1 in 65)', 10921),
             ('library_80', '80s', '80대', '684 (1 in 551)', 684)]
    BARE = [('library_30', '30s', '30대', '70,339', 70339),
            ('library_10', 'Teens', '10대', '10,921', 10921),
            ('library_80', '80s', '80대', '684', 684)]

    def setUp(self):
        S.LIBRARY_POP['en'], S.LIBRARY_POP['ko'] = 'July 2026', '2026년 7월'

    def tearDown(self):
        S.LIBRARY_POP['en'] = S.LIBRARY_POP['ko'] = ''

    def _compose(self, rows):
        pool, picks = [], []
        for fid, en, ko, v, n in rows:
            cat = fid.split('_')[0]
            pool.append(S.fact(fid, cat, en, v, v, pair=f'{cat}_pair',
                               estimated=(cat == 'crowd'), pin=(cat == 'library'),
                               num=n, unit='people'))
            picks.append({'id': fid, 'label_en': en, 'label_ko': ko, 'emoji': ''})
        return S.compose({'opener_en': 'Who holds a card at Seoul Library',
                          'opener_ko': '서울도서관 회원증을 가진 사람',
                          'opener_emoji': '📚', 'picks': picks}, pool)

    def test_the_ratio_credits_kosis_as_a_national_card_does(self):
        c = self._compose(self.RATIO)
        self.assertIn('kosis.kr', c['src_en'])
        self.assertIn('Statistics Korea', c['src_en'])
        self.assertIn('통계청', c['src_ko'])

    def test_the_footnote_says_what_is_divided_by_and_who_is_counted(self):
        c = self._compose(self.RATIO)
        self.assertIn('registered population that age', c['note_en'])
        self.assertIn('July 2026', c['note_en'])
        self.assertIn('Members need not live in Seoul', c['note_en'])
        self.assertIn('주민등록인구 대비', c['note_ko'])
        self.assertIn('서울 거주자에 한정되지 않음', c['note_ko'])

    def test_the_population_month_never_becomes_the_cards_dateline(self):
        """The vintage rides in the DESCRIPTOR, not the period slot.

        A period there would be the card's only one, lift to the masthead, and
        date the MEMBERSHIP figures as July 2026 — and the membership service
        publishes no date at all, so that masthead would be an invention.
        """
        c = self._compose(self.RATIO)
        self.assertEqual(c.get('dateline_en', ''), '')
        self.assertEqual(S._card_payload(c, 'en')[3], '')
        self.assertEqual(S._card_payload(c, 'ko')[3], '')

    def test_the_card_still_sorts_by_member_count(self):
        """_sortkey strips the trailing parenthetical, so the size order that
        every library card has always had survives the ratio."""
        labels = [it['label'] for it in self._compose(self.RATIO)['items_en']
                  if 'subhead' not in it]
        self.assertEqual(labels, ['30s', 'Teens', '80s'])

    def test_no_ratio_means_no_kosis_credit_and_no_claim_about_one(self):
        """A KOSIS outage leaves the same library lines with bare counts. The
        credit and both notes must go with the ratio, not linger from it."""
        S.LIBRARY_POP['en'] = S.LIBRARY_POP['ko'] = ''
        c = self._compose(self.BARE)
        self.assertNotIn('kosis.kr', c['src_en'])
        self.assertNotIn('Statistics Korea', c['src_en'])
        self.assertNotIn('registered population', c['note_en'])
        self.assertNotIn('Members need not live in Seoul', c['note_en'])
        self.assertIn('Members of Seoul Library', c['note_en'])   # unchanged


class ThenAndNowGroupsByMetric(unittest.TestCase):
    """The fifty-year weather pairs draw the metric once as a group subhead with
    the periods bolded beneath it (26 August 2026).

    ⚠️ THE REFUSAL TESTS ARE THE POINT, not the one that groups. A subhead over a
    single row is a heading over nothing, and one un-split row sitting beside
    grouped ones reads as an orphan — both are silently ugly rather than loudly
    broken, so nothing would report them. The flat layout is always correct, just
    longer, which is why it is what the card falls back to.

    No network and no model call: the facts are built by hand in the shape
    kma_facts() emits, so this pins the CONTRACT between the harvester and
    compose() rather than a live sky.
    """

    @staticmethod
    def _wx(fid, head, period, value, head_ko=None, period_ko=None):
        return S.fact(fid, 'weather', f'{head}, {period}', value, value,
                      pin=True, label_ko=f'{head_ko or head}, {period_ko or period}',
                      head_en=head, head_ko=head_ko or head,
                      period_en=period, period_ko=period_ko or period)

    TROPICAL = 'Nights never below 25°C (77°F)'
    SWELTER = 'Days of 33°C (91°F) or more'

    def _compose(self, pool):
        sel = {'opener_en': '50 years apart', 'opener_ko': '50년의 차이',
               'opener_emoji': '',
               'picks': [{'id': f['id'], 'label_en': '', 'label_ko': '',
                          'emoji': ''} for f in pool]}
        return S.compose(sel, pool)

    def _pairs(self):
        # Deliberately in an order the VALUE sort would scramble: 23, 15, 2, 0
        # interleaves the two pairs, which is what shipped on 26 August 2026.
        return [self._wx('wx_s_tropical_now', self.TROPICAL, 'Summer 2026', '23'),
                self._wx('wx_s_swelter_now', self.SWELTER, 'Summer 2026', '15'),
                self._wx('wx_s_swelter_then', self.SWELTER, 'Summer 1976', '2'),
                self._wx('wx_s_tropical_then', self.TROPICAL, 'Summer 1976', '0')]

    def test_metric_heads_its_group_and_periods_bold_beneath_it(self):
        items = self._compose(self._pairs())['items_en']
        self.assertEqual(
            [it.get('subhead') or it['label'] for it in items],
            [self.TROPICAL, 'Summer 2026', 'Summer 1976',
             self.SWELTER, 'Summer 2026', 'Summer 1976'])
        rows = [it for it in items if 'subhead' not in it]
        self.assertTrue(all(r['bold'] for r in rows))
        self.assertEqual([r['value'] for r in rows], ['23', '0', '15', '2'])

    def test_pairs_are_adjacent_and_ordered_newest_first_not_by_value(self):
        """⚠️ The regression this exists for. Value-sorted, the card read
        23, 15, 2, 0 — neither pair beside itself. And the order must NOT come
        from the values even now: which of 1976 and 2026 is larger is the thing
        the card is asking, so letting it choose the order answers the question
        in the layout before the reader has read a number."""
        pool = self._pairs()
        # 1976 hotter than 2026 on the swelter pair: a value sort would put the
        # older year first in that group alone, and the two groups would then
        # disagree about which way time runs down the card.
        pool[1]['value_en'] = pool[1]['value_ko'] = '2'
        pool[2]['value_en'] = pool[2]['value_ko'] = '15'
        rows = [it for it in self._compose(pool)['items_en']
                if 'subhead' not in it]
        self.assertEqual([r['label'] for r in rows],
                         ['Summer 2026', 'Summer 1976',
                          'Summer 2026', 'Summer 1976'])

    def test_korean_card_groups_on_its_own_words(self):
        ko_trop, ko_swel = '최저기온 25°C 이상인 날', '최고기온 33°C 이상인 날'
        pool = [self._wx('a_now', self.TROPICAL, 'Summer 2026', '23',
                         head_ko=ko_trop, period_ko='2026년 여름'),
                self._wx('a_then', self.TROPICAL, 'Summer 1976', '0',
                         head_ko=ko_trop, period_ko='1976년 여름'),
                self._wx('b_now', self.SWELTER, 'Summer 2026', '15',
                         head_ko=ko_swel, period_ko='2026년 여름'),
                self._wx('b_then', self.SWELTER, 'Summer 1976', '2',
                         head_ko=ko_swel, period_ko='1976년 여름')]
        items = self._compose(pool)['items_ko']
        self.assertEqual([it.get('subhead') or it['label'] for it in items],
                         [ko_trop, '2026년 여름', '1976년 여름',
                          ko_swel, '2026년 여름', '1976년 여름'])

    def test_a_metric_with_one_line_refuses_to_group(self):
        """A subhead over a single row is a heading over nothing."""
        # tropical now, swelter now, hot now, wet now: four metrics, one line
        # each, so every subhead would head a single row.
        pool = self._pairs()[:2] + [
            self._wx('wx_s_hot_now', 'Hottest day', 'Summer 2026', '38.0°C'),
            self._wx('wx_s_wet_now', 'Wettest day', 'Summer 2026', '119.7mm')]
        items = self._compose(pool)['items_en']
        self.assertFalse(any('subhead' in it for it in items))
        self.assertIn('Summer 2026', items[0]['label'])   # full label, unsplit

    def test_one_unsplit_line_stops_the_whole_card_grouping(self):
        """wx_yday_* carry no metric/period split — there is no sibling year to
        set them against. One of them on the card and the layout goes flat, so a
        bare row never sits orphaned beside two grouped ones."""
        pool = self._pairs() + [S.fact('wx_yday_hi', 'weather',
                                       "Seoul's high yesterday", '32.7°C',
                                       '32.7°C', pin=True)]
        items = self._compose(pool)['items_en']
        self.assertFalse(any('subhead' in it for it in items))

    def test_two_unsplit_lines_still_stop_the_grouping(self):
        """⚠️ The case the every-metric-has-two-rows guard CANNOT see. Two
        yesterday lines share the same absent head, so they count as a group of
        two and sail past that guard — and the card then draws a subhead with no
        text in it, over rows whose label is None. Nothing else would report
        that, because an empty subhead renders as an empty line."""
        pool = self._pairs()[:2] + [
            S.fact('wx_yday_hi', 'weather', "Seoul's high yesterday",
                   '32.7°C', '32.7°C', pin=True),
            S.fact('wx_yday_lo', 'weather', "Seoul's low yesterday",
                   '25.2°C', '25.2°C', pin=True)]
        items = self._compose(pool)['items_en']
        self.assertFalse(any('subhead' in it for it in items))
        self.assertTrue(all(it.get('label') for it in items))

    def test_the_whole_label_survives_for_the_checker_and_the_fallback(self):
        """The card draws the split; `lines` keeps the self-describing string.
        It is what check_labels judges and what a failed render posts as text,
        and a bare "Summer 1976: 0" in either place measures nothing."""
        c = self._compose(self._pairs())
        self.assertIn(f'{self.TROPICAL}, Summer 1976',
                      [l['label_en'] for l in c['lines']])


class BoldPeriodRow(unittest.TestCase):
    """The renderer half of the metric grouping. Pure string work — no Chrome,
    no screenshot — so the one line that turns compose()'s `bold` flag into
    markup is covered rather than trusted."""

    def test_a_flagged_row_bolds_its_whole_label(self):
        html = C._row_html({'emoji': '', 'label': 'Summer 1976', 'value': '0',
                            'bold': True})
        self.assertIn('<b>Summer 1976</b>', html)

    def test_an_unflagged_row_is_not_bolded(self):
        html = C._row_html({'emoji': '', 'label': 'Summer 1976', 'value': '0'})
        self.assertNotIn('<b>', html)

    def test_a_leading_year_still_bolds_just_the_year(self):
        """The older _YEAR_LEAD rule owns "2026: The Odyssey" and must keep it:
        there the year is the scannable part and the title is not."""
        html = C._row_html({'emoji': '', 'label': '2026: The Odyssey',
                            'value': '1', 'bold': True})
        self.assertIn('<b>2026:</b>', html)
        self.assertNotIn('<b>2026: The Odyssey</b>', html)


class NoLeaderRow(unittest.TestCase):
    """The renderer half of the sunrise/sunset row's dropped dotted leader —
    see seoul_weather_post.py's build_card_lines(). Pure string work, same
    shape as BoldPeriodRow above."""

    def test_a_flagged_row_gets_the_plain_led_class(self):
        html = C._row_html({'emoji': '', 'label': 'Sunrise 5:33 a.m.',
                            'value': '6:56 p.m.', 'no_leader': True})
        self.assertIn('class="led plain"', html)

    def test_an_unflagged_row_keeps_the_dotted_leader(self):
        html = C._row_html({'emoji': '', 'label': 'High', 'value': '29°C'})
        self.assertIn('class="led"', html)
        self.assertNotIn('led plain', html)


class WeatherCreditNamesTheStation(unittest.TestCase):
    """"(108)" became words, and the span joined it, on the card footnote
    (26 August 2026)."""

    def _compose(self, pool):
        sel = {'opener_en': 'Yesterday', 'opener_ko': '어제', 'opener_emoji': '',
               'picks': [{'id': f['id'], 'label_en': '', 'label_ko': '',
                          'emoji': ''} for f in pool]}
        return S.compose(sel, pool)

    # Three, because compose() refuses a card of fewer.
    YDAY = [('wx_yday_hi', "Seoul's high yesterday", '32.7°C'),
            ('wx_yday_lo', "Seoul's low yesterday", '25.2°C'),
            ('wx_yday_rain', 'Rain on Seoul yesterday', '20.1mm')]

    def _yday_pool(self):
        return [S.fact(i, 'weather', en, v, v, pin=True) for i, en, v in self.YDAY]

    def test_the_station_is_named_in_words_on_the_card(self):
        c = self._compose(self._yday_pool())
        self.assertIn('reference station', c['note_en'])
        self.assertIn('대표 관측소', c['note_ko'])
        self.assertNotIn('108', c['note_en'])   # a station index number names
        self.assertNotIn('108', c['note_ko'])   # it only to someone who knew

    def test_it_is_not_repeated_on_the_source_reply(self):
        """The reply sits one post under the image. ⚠️ This is the repo’s
        standing rule, the same one that keeps the KT-estimate caveat off the
        reply: whatever the card footnote says, the reply must not say again."""
        c = self._compose(self._yday_pool())
        self.assertNotIn('reference station', c['src_en'])
        self.assertNotIn('관측소', c['src_ko'])
        self.assertEqual(c['src_en'], 'Source: data.kma.go.kr · KMA')

    def test_the_span_never_becomes_the_red_masthead_line(self):
        """⚠️ The trap this vein sits one character away from. A scope entry
        carrying a PERIOD is promoted to the dateline, which draws it in red
        under the title in the same weight as the metric subheads: three reds
        competing, with a date range leading the card. Judged by eye and
        rejected on 26 August 2026. The period slot must stay None, and nothing
        about that is visible at the call site."""
        S.WX_SEASON['en'], S.WX_SEASON['ko'] = '1 June–25 August', '6월 1일–8월 25일'
        c = self._compose(self._yday_pool() + self._summer())
        self.assertEqual(c['dateline_en'], '')
        self.assertEqual(c['dateline_ko'], '')
        self.assertIn('1 June–25 August', c['note_en'])

    def test_the_observing_year_is_1907_and_reaches_the_reader(self):
        """⚠️ Not 1904 — that is when Korea's network began, not this station.
        Settled against the bot's own source: station 108's first daily row in
        the ASOS API is 1907-10-01 and every span before it returns NO_DATA. It
        is published prose now, so a wrong year is a wrong claim in the feed."""
        self.assertEqual(S.WX_OBSERVING_SINCE, 1907)
        c = self._compose(self._yday_pool())
        self.assertIn('observing since 1907', c['note_en'])
        self.assertIn('1907년 관측 개시', c['note_ko'])

    @staticmethod
    def _summer():
        return [S.fact('wx_s_swelter_now', 'weather',
                       'Days of 33°C (91°F) or more, 1 June–25 August 2026',
                       '15', '15', pin=True,
                       label_ko='최고기온 33°C 이상인 날, 2026년 6월 1일–8월 25일',
                       head_en='Days of 33°C (91°F) or more',
                       head_ko='최고기온 33°C 이상인 날',
                       period_en='Summer 2026', period_ko='2026년 여름')]

    def test_the_summer_span_rides_only_when_a_summer_line_does(self):
        """A row saying "Summer 2026" needs the window spelled out somewhere,
        and the window is still growing. But a card of last month's readings
        carries no summer row, and a span covering none of its figures would be
        worse than no span at all."""
        S.WX_SEASON['en'], S.WX_SEASON['ko'] = '1 June–25 August', '6월 1일–8월 25일'
        self.assertNotIn('1 June–25 August',
                         self._compose(self._yday_pool())['note_en'])
        c = self._compose(self._yday_pool() + self._summer())
        self.assertIn('1 June–25 August', c['note_en'])
        self.assertIn('6월 1일–8월 25일', c['note_ko'])

    def test_the_span_leads_the_footnote_and_the_station_follows(self):
        """Reading order on the card: which days, then whose instrument."""
        S.WX_SEASON['en'], S.WX_SEASON['ko'] = '1 June–25 August', '6월 1일–8월 25일'
        c = self._compose(self._yday_pool() + self._summer())
        self.assertEqual(
            c['note_en'],
            '1 June–25 August · Seoul’s reference station, observing since 1907')



class BoldTheVariablePlace(unittest.TestCase):
    """A card whose rows are one metric read at four places bolds the PLACE and
    leaves the shared wording alone (26 August 2026). Same rule as the
    then-and-now subheads: bold what changes.

    ⚠️ THE REFUSALS ARE THE POINT. Bold means "this is what differs", so a card
    where it lands on every row, or on rows that differ in more than the place,
    is worse than a card with no bold at all — and both render perfectly, so
    nothing would report them.
    """

    @staticmethod
    def _p(fid, cat, label, value, en, ko, label_ko=None):
        return S.fact(fid, cat, label, value, value, pin=True,
                      label_ko=label_ko or label, place_en=en, place_ko=ko)

    def _compose(self, pool, opener='Seoul, right now'):
        sel = {'opener_en': opener, 'opener_ko': '지금 서울은', 'opener_emoji': '',
               'picks': [{'id': f['id'], 'label_en': '', 'label_ko': '',
                          'emoji': ''} for f in pool]}
        return S.compose(sel, pool)

    # ⚠️ Tourism, not crowd, since 25 September 2026: crowd-count rows are
    # worded as a run by crowd_rows() and set their own bold, so they no longer
    # exercise this rule. Tourism's "Visitors to X" still does.
    CROWD = [('Gyeongbokgung', '경복궁', '87,648'),
             ('Seoul Sky', '서울스카이', '86,492'),
             ('Bukchon', '북촌', '12,004')]

    def _crowd(self):
        return [self._p(f'tour_{en}', 'tourism', f'Visitors to {en}', v,
                        en, ko, label_ko=f'{ko} 방문객')
                for en, ko, v in self.CROWD]

    def test_the_place_bolds_and_the_shared_wording_does_not(self):
        items = self._compose(self._crowd(), 'Seoul’s sights in July')['items_en']
        self.assertEqual([it['emph'] for it in items],
                         ['Gyeongbokgung', 'Seoul Sky', 'Bukchon'])

    def test_bare_name_rows_are_never_bolded(self):
        """⚠️ The guard that makes bold mean anything. River and water label
        their rows with BARE NAMES, so cutting the place out leaves nothing and
        every remainder is trivially equal: the test passes and the card comes
        out entirely in bold, which is the same as no bold, only heavier."""
        pool = [self._p('river_air', 'river', 'The air', '31.3°C',
                        'The air', '기온'),
                self._p('river_a', 'river', 'The Anyangcheon', '28.5°C',
                        'The Anyangcheon', '안양천'),
                self._p('river_h', 'river', 'The Han at Seonyu', '27.2°C',
                        'The Han at Seonyu', '선유 한강')]
        items = self._compose(pool, 'Water and air in Seoul')['items_en']
        self.assertFalse(any('emph' in it for it in items))

    def test_rows_differing_in_more_than_the_place_are_not_bolded(self):
        """Same vein, different card. Four "Visitors to X" qualify; the moment a
        row measures something else the place is no longer the variable, and
        bolding it would point at the wrong difference."""
        pool = [self._p('tour_a', 'tourism', 'Visitors to Gyeongbokgung',
                        '87,648', 'Gyeongbokgung', '경복궁'),
                self._p('tour_b', 'tourism', 'Visitors to Seoul Sky',
                        '86,492', 'Seoul Sky', '서울스카이'),
                self._p('tour_c', 'tourism', 'Foreign visitors to Bukchon',
                        '12,004', 'Bukchon', '북촌')]
        self.assertFalse(any('emph' in it for it in
                             self._compose(pool)['items_en']))

    def test_a_line_with_no_place_at_all_takes_the_card_back_to_plain(self):
        """⚠️ Cards mix veins. A crowd line can sit beside a citywide total that
        is about no place whatever, and there the place is not the variable —
        one row would have nothing to bold while three did. Without the
        all-places precondition this does not merely bold wrongly, it reaches a
        None substring test and raises, which on a scheduled run is a card that
        never posts."""
        pool = [self._p(f'visitor_{en}', 'crowd',
                        f'Estimated share in {en} who don’t live there', v,
                        en, ko, label_ko=f'{ko} 비거주자 비율')
                for en, ko, v in (('Hongdae', '홍대', '61%'),
                                  ('Jamsil', '잠실', '58%'))] + [
            S.fact('prop_filed', 'property', 'Apartment sales filed citywide',
                   '4,001', '4,001', pin=True)]
        items = self._compose(pool)['items_en']
        self.assertFalse(any('emph' in it for it in items))

    def test_all_rows_or_none(self):
        """A label that does not contain its own place (the selector reworded
        it) takes the whole card back to plain. Three bolded rows and one not
        reads as a claim about the fourth."""
        pool = self._crowd()
        pool[1]['label_en'] = 'Visitors to the tallest tower in the city'
        self.assertFalse(any('emph' in it for it in
                             self._compose(pool)['items_en']))

    def test_each_language_is_judged_on_its_own_labels(self):
        """⚠️ The Korean labels are the selector's, so they can disagree with
        the English. A card bolded in one language and not the other is fine;
        a card half-bolded in one is not."""
        pool = self._crowd()
        pool[2]['label_ko'] = '한옥마을 방문객'      # place absent from the label
        c = self._compose(pool)
        self.assertTrue(all('emph' in it for it in c['items_en']))
        self.assertFalse(any('emph' in it for it in c['items_ko']))

    def test_korean_can_fail_the_test_while_holding_every_place(self):
        """⚠️ The sharper half of the same rule, and the one the check above
        cannot see: every Korean label CONTAINS its place, so the all-rows check
        passes, and only comparing the Korean remainders to each other catches
        that they are not the same sentence. Judge Korean off the English labels
        and this card bolds on a difference the reader is not looking at."""
        pool = self._crowd()
        pool[1]['label_ko'] = '서울스카이 외국인 방문객'  # others read "… 방문객"
        c = self._compose(pool)
        self.assertTrue(all('emph' in it for it in c['items_en']))
        self.assertFalse(any('emph' in it for it in c['items_ko']))


class CrowdLabelIsOneShape(unittest.TestCase):
    """⚠️ The rewording this replaced is in the feed: the 24 August card read
    "Estimated crowd, Gangnam Station", "Estimated crowd in Seoul Station right
    now" and "Estimated crowd at Nodeul Island the same minute" — three
    sentences for one metric, the last of them wrapping. The place has to sit in
    the same position on every row or it cannot be bolded, and the selector
    cannot be asked for that."""

    def test_the_pool_label_puts_the_place_last_and_pins_it(self):
        got = [{'en': 'Gangnam Station', 'ko': '강남역', 'mid': 81000,
                'visitor': '31.1', 'female': '48.0', 'twenties': '22.3'}]
        facts = []
        for g in got:                       # mirrors crowd_facts' own loop
            facts.append(S.fact(f'crowd_{g["en"]}', 'crowd',
                                f'Estimated crowd, {g["en"]}', '1', '1',
                                pin=True, place_en=g['en'], place_ko=g['ko']))
        self.assertEqual(facts[0]['label_en'], 'Estimated crowd, Gangnam Station')
        self.assertTrue(facts[0]['pin'])

    def test_the_live_harvester_agrees_with_that_shape(self):
        """Read off the module rather than restated here, so the two cannot
        drift: a reworded pool label must break this test, not the card."""
        import inspect
        src = inspect.getsource(S.crowd_facts)
        head = src.split('facts.append')[1]      # the main crowd fact alone
        self.assertIn("f'Estimated crowd, {g[\"en\"]}'", head)
        self.assertIn('place_en=g[\'en\']', head)
        # ⚠️ Unpinned, the selector rewords this line per row and the four
        # places stop lining up — which is the state the 24 August card shipped
        # in, and the reason the place cannot be bolded without it.
        self.assertIn('pin=True', head)
        # ⚠️ And `pin` covers ENGLISH ONLY. With label_ko left None the selector
        # translates each row on its own, so the Korean card keeps the four
        # shapes and never bolds: the EN twin fixed and the KO twin not.
        self.assertIn('label_ko=f\'{g["ko"]} 추정 인파\'', head)


class CrowdContrastPairIsThePlacesOwnFacts(unittest.TestCase):
    """⚠️ Post 3mxfmn6b27m2g, 9 October 2026: the fullest/quietest pair was
    two extra UNPINNED facts, so its rows read "Estimated crowd, Gangnam
    Station" and "Estimated crowd at the Gangseo riverbank the same minute"
    beside "The crowd in Jamsil" / "In Yeonnam-dong", neither place bolded,
    and the second shipped in English on the Korean card. The pair now lives
    on the places' own pinned facts, which crowd_rows() words and bolds."""

    def facts(self):
        spots = [{'area': a, 'en': e, 'ko': k} for a, e, k in (
            ('강남역', 'Gangnam Station', '강남역'),
            ('잠실 관광특구', 'Jamsil', '잠실'),
            ('강서한강공원', 'the Gangseo riverbank', '강서한강공원'))]
        mids = {'강남역': 29000, '잠실 관광특구': 23000, '강서한강공원': 50}

        def get(url):
            area = next(a for a in mids if S._url(a) in url)
            return {'SeoulRtd.citydata_ppltn': [{
                'AREA_PPLTN_MIN': mids[area], 'AREA_PPLTN_MAX': mids[area],
                'NON_RESNT_PPLTN_RATE': '30', 'FEMALE_PPLTN_RATE': '50',
                'PPLTN_RATE_20': '20'}]}
        with unittest.mock.patch.object(S, 'http_get_json', get), \
                unittest.mock.patch.object(S, 'check_crowd_row',
                                           lambda r, a: None):
            return S.crowd_facts('K', spots)

    def test_no_crowd_count_fact_is_unpinned(self):
        for f in self.facts():
            if f['id'].startswith('crowd'):
                self.assertTrue(f['pin'], f['id'])
                self.assertTrue(f['label_ko'], f['id'])

    def test_the_pair_marks_the_fullest_and_quietest_places(self):
        gap = sorted(f['id'] for f in self.facts() if f['pair'] == 'crowd_gap')
        self.assertEqual(gap, ['crowd_Gangnam Station',
                               'crowd_the Gangseo riverbank'])

    def test_all_shapes_word_as_one_bolded_run(self):
        lines = [{'crowd_count': True, 'place_en': f['place_en'],
                  'place_ko': f['place_ko']}
                 for f in self.facts() if f['id'].startswith('crowd_')]
        S.crowd_rows(lines)
        self.assertEqual([l['label_en'] for l in lines],
                         ['The crowd at Gangnam Station', 'In Jamsil',
                          'At the Gangseo riverbank'])
        self.assertEqual(lines[2]['emph_en'], 'the Gangseo riverbank')


class EmphRendersAsOneBoldRun(unittest.TestCase):
    def test_the_run_bolds_and_the_rest_does_not(self):
        html = C._row_html({'emoji': '', 'label': 'Estimated crowd, Seoul Station',
                            'value': '23,000', 'emph': 'Seoul Station'})
        self.assertIn('Estimated crowd, <b>Seoul Station</b>', html)

    def test_a_run_that_is_not_in_the_label_changes_nothing(self):
        """compose() takes the run from the harvester and the label can be the
        selector's rewrite, so a miss must be silent rather than an error."""
        html = C._row_html({'emoji': '', 'label': 'Estimated crowd downtown',
                            'value': '1', 'emph': 'Seoul Station'})
        self.assertNotIn('<b>', html)

    def test_a_place_that_also_appears_in_the_shared_wording_bolds_once(self):
        html = C._row_html({'emoji': '', 'label': 'Seoul Station, Seoul Station',
                            'value': '1', 'emph': 'Seoul Station'})
        self.assertEqual(html.count('<b>'), 1)



class GroupedCardStripsFramingEvenFromAPinnedLabel(unittest.TestCase):
    """⚠️ A regression introduced on 26 August 2026 by pinning the crowd label,
    and caught the same day. Pinning made the line exempt from
    _strip_live_frame, so a live+dated cross pair drew "Estimated crowd,
    Hongdae" under a "Right now" subhead over a footnote reading "Crowds are
    KT-estimated": the duplication that function exists to remove. 9 of the 79
    cards in card_history are crowd crossed with tourism or library, so this was
    roughly one card in nine."""

    def _pool(self):
        S.TOUR_M['en'], S.TOUR_M['ko'] = 'July 2026', '2026년 7월'
        crowd = [S.fact(f'crowd_{en}', 'crowd', f'Estimated crowd, {en}', v, v,
                        estimated=True, pin=True, label_ko=f'{ko} 추정 인파',
                        place_en=en, place_ko=ko,
                        num=int(v.replace(',', '')), unit='people')
                 for en, ko, v in (('Hongdae', '홍대', '77,000'),
                                   ('Jamsil', '잠실', '63,000'))]
        tour = [S.fact(f'tour_{ko}', 'tourism', f'Visitors to {en}', v, v,
                       num=int(v.replace(',', '')), unit='people',
                       place_en=en, place_ko=ko)
                for en, ko, v in (('Gyeongbokgung', '경복궁', '87,648'),
                                  ('Seoul Sky', '서울스카이', '86,492'))]
        return crowd + tour

    def _compose(self, pool):
        sel = {'opener_en': 'Seoul by the numbers', 'opener_ko': '숫자로 보는 서울',
               'opener_emoji': '',
               'picks': [{'id': f['id'], 'label_en': '', 'label_ko': '',
                          'emoji': ''} for f in pool]}
        return S.compose(sel, pool)

    def test_estimated_is_stripped_in_both_languages(self):
        c = self._compose(self._pool())
        self.assertTrue(c['grouped'])
        labels = [it.get('subhead') or it['label']
                  for it in c['items_en']] + [it.get('subhead') or it['label']
                                              for it in c['items_ko']]
        # Worded as a run by crowd_rows() since 25 September 2026.
        self.assertIn('The crowd in Hongdae', labels)
        self.assertIn('In Jamsil', labels)
        self.assertIn('홍대 인파', labels)
        self.assertIn('잠실', labels)
        self.assertNotIn('Estimated crowd, Hongdae', labels)
        self.assertNotIn('홍대 추정 인파', labels)

    def test_the_card_still_says_it_once(self):
        """⚠️ The claim that makes stripping a PINNED label safe: this removes
        only framing the card states elsewhere. If the footnote ever stopped
        carrying the caveat, the strip would be deleting the only copy."""
        c = self._compose(self._pool())
        self.assertIn('KT-estimated', c['note_en'])
        self.assertIn('KT 추정', c['note_ko'])
        self.assertIn('Right now', [it.get('subhead') for it in c['items_en']])

    def test_a_dated_line_keeps_its_own_framing(self):
        """⚠️ Why the strip is confined to the LIVE lines. The subhead that
        makes "right now" redundant sits over the live group only, and the KT
        caveat belongs to estimated lines only — so on a dated line the same two
        words are the card's only copy, and stripping them deletes information
        rather than a duplicate. The selector writes these labels, so a dated
        line beginning "Estimated" is a wording it can produce at any time."""
        pool = self._pool()
        for f in pool:
            if f['cat'] == 'tourism':
                f['label_en'] = 'Estimated ' + f['label_en'].lower()
                f['pin'] = True
        labels = [it.get('subhead') or it['label']
                  for it in self._compose(pool)['items_en']]
        self.assertIn('Estimated visitors to gyeongbokgung', labels)

    def test_an_ungrouped_crowd_card_is_worded_as_a_run_too(self):
        """Since 25 September 2026 (his call, "everywhere") the plain crowd
        card reads the same as the grouped one: the first row names the
        metric and bolds its place, the rest carry the place alone. "Estimated"
        goes because the footnote says "Crowds are KT-estimated" on this card
        as on every other."""
        pool = [f for f in self._pool() if f['cat'] == 'crowd']
        pool += [S.fact('crowd_Gwanghwamun', 'crowd',
                        'Estimated crowd, Gwanghwamun', '23,000', '23,000',
                        estimated=True, pin=True, label_ko='광화문 추정 인파',
                        place_en='Gwanghwamun', place_ko='광화문')]
        c = self._compose(pool)
        self.assertFalse(c['grouped'])
        self.assertEqual([l['label_en'] for l in c['lines']],
                         ['The crowd in Hongdae', 'In Jamsil', 'In Gwanghwamun'])
        self.assertEqual([l['label_ko'] for l in c['lines']],
                         ['홍대 인파', '잠실', '광화문'])
        self.assertEqual([it.get('emph') for it in c['items_en']],
                         ['Hongdae', 'Jamsil', 'Gwanghwamun'])
        self.assertIn('KT-estimated', c['note_en'])


class RushBesideCrowdNamesWhatItCounts(unittest.TestCase):
    """His call, 25 September 2026, on 3mwctkkduay2t: a bare "July 2026" over
    "Jonggak, 8 a.m." beside three crowd rows read as one more crowd. The
    subhead now says "Subway boardings, July 2026"; the footnote still says
    each figure is the whole month of that hour."""

    def _compose(self):
        S.RUSH_M['en'], S.RUSH_M['ko'] = 'July 2026', '2026년 7월'
        pool = [S.fact('rush_0_8', 'rush', 'Jonggak, 8 a.m.', '10,872', '10,872',
                       pair='rush_0', pin=True, label_ko='종각, 오전 8시',
                       num=10872, unit='people', place_en='Jonggak',
                       place_ko='종각')]
        for en, ko, v in (('Insadong', '인사동', 15000),
                          ('Namdaemun Market', '남대문시장', 11000)):
            pool.append(S.fact(f'crowd_{en}', 'crowd', f'Estimated crowd, {en}',
                               S.grouped(v), S.grouped(v), estimated=True,
                               num=v, unit='people', pin=True,
                               label_ko=f'{ko} 추정 인파',
                               place_en=en, place_ko=ko))
        sel = {'opener_en': 'Seoul by the numbers', 'opener_ko': '숫자로 보는 서울',
               'opener_emoji': '',
               'picks': [{'id': f['id'], 'label_en': '', 'label_ko': '',
                          'emoji': ''} for f in pool]}
        return S.compose(sel, pool)

    def test_the_subhead_names_the_count(self):
        c = self._compose()
        self.assertTrue(c['grouped'])
        self.assertEqual([it['subhead'] for it in c['items_en'] if 'subhead' in it],
                         ['Subway boardings, July 2026', 'Right now'])
        self.assertEqual([it['subhead'] for it in c['items_ko'] if 'subhead' in it],
                         ['2026년 7월 지하철 승차', '지금'])

    def test_the_footnote_still_says_it_is_a_month_of_that_hour(self):
        c = self._compose()
        self.assertIn('The total monthly boardings during the designated hour',
                      c['note_en'])
        self.assertIn('해당 시간대 승차 인원, 한 달 합계', c['note_ko'])


class CrowdRowsReadAsARun(unittest.TestCase):
    """His call, 25 September 2026, on the rush + crowd card of that day
    (3mwctkkduay2t), whose rows read "Crowd, Insadong", "Crowd, Namdaemun
    Market", "Crowd, Sillim Station"."""

    @staticmethod
    def _line(en, ko, crowd=True):
        return {'label_en': f'Estimated crowd, {en}', 'label_ko': f'{ko} 추정 인파',
                'place_en': en, 'place_ko': ko, 'crowd_count': crowd,
                'emph_en': en, 'emph_ko': ko}

    def test_the_first_names_the_metric_and_the_rest_carry_the_place(self):
        lines = [self._line('Insadong', '인사동'),
                 self._line('Namdaemun Market', '남대문시장'),
                 self._line('Sillim Station', '신림역')]
        S.crowd_rows(lines)
        self.assertEqual([l['label_en'] for l in lines],
                         ['The crowd in Insadong', 'In Namdaemun Market',
                          'At Sillim Station'])
        self.assertEqual([l['label_ko'] for l in lines],
                         ['인사동 인파', '남대문시장', '신림역'])
        self.assertEqual([l.get('emph_en') for l in lines],
                         ['Insadong', 'Namdaemun Market', 'Sillim Station'])
        self.assertEqual([l.get('emph_ko') for l in lines],
                         ['인사동', '남대문시장', '신림역'])

    def test_the_preposition_follows_the_place_on_the_first_row_too(self):
        lines = [self._line('Nodeul Island', '노들섬'),
                 self._line('the Yeouido riverbank', '여의도 한강공원')]
        S.crowd_rows(lines)
        self.assertEqual([l['label_en'] for l in lines],
                         ['The crowd on Nodeul Island', 'At the Yeouido riverbank'])

    def test_rows_of_another_kind_are_left_alone(self):
        rush = {'label_en': 'Jonggak, 8 a.m.', 'label_ko': '종각, 오전 8시',
                'place_en': 'Jonggak', 'place_ko': '종각', 'crowd_count': False,
                'emph_en': 'Jonggak', 'emph_ko': '종각'}
        lines = [rush, self._line('Insadong', '인사동')]
        S.crowd_rows(lines)
        self.assertEqual(rush['label_en'], 'Jonggak, 8 a.m.')
        self.assertEqual(rush['emph_en'], 'Jonggak')
        self.assertEqual(lines[1]['label_en'], 'The crowd in Insadong')

    def test_every_preposition_names_a_real_spot(self):
        """A key that matches no spot's 'en' is a place that silently takes
        "in" after a rename."""
        names = {s['en'] for s in S.CROWD_SPOTS}
        self.assertEqual(set(S.CROWD_PREP) - names, set())



class TheKoreanCardMustBeInKorean(unittest.TestCase):
    """⚠️ Replays the card that shipped on 24 August 2026: three of four Korean
    labels still in English, on a live account, unnoticed. check_labels asks a
    MODEL whether a label still says what its figure is, and an English label
    does say that — so the fault sailed past the only check that looked."""

    AUG24 = [('강남역 추정 인파', 'Estimated crowd, Gangnam Station'),
             ('Estimated crowd in Seoul Station right now',
              'Estimated crowd in Seoul Station right now'),
             ('Estimated crowd in Gyeongbokgung right now',
              'Estimated crowd in Gyeongbokgung right now'),
             ('Estimated crowd at Nodeul Island the same minute',
              'Estimated crowd at Nodeul Island the same minute')]

    @staticmethod
    def _lines(pairs):
        return [{'label_ko': ko, 'label_en': en} for ko, en in pairs]

    def setUp(self):
        S.DRY_RUN = True          # keeps the estate observation log out of tests

    def test_it_catches_the_card_that_actually_shipped(self):
        bad = S.check_korean(self._lines(self.AUG24), '지금 서울은',
                             'Seoul, right now', log=lambda *_: None)
        self.assertEqual(len(bad), 3)
        self.assertTrue(all(b['copied'] for b in bad))

    def test_a_healthy_card_says_nothing(self):
        good = [('홍대 추정 인파', 'Estimated crowd, Hongdae'),
                ('잠실 추정 인파', 'Estimated crowd, Jamsil')]
        self.assertEqual(S.check_korean(self._lines(good), '지금 서울은',
                                        'Seoul, right now'), [])

    def test_the_opener_is_judged_too(self):
        good = [('홍대 추정 인파', 'Estimated crowd, Hongdae')]
        bad = S.check_korean(self._lines(good), 'Seoul, right now',
                             'Seoul, right now', log=lambda *_: None)
        self.assertEqual(len(bad), 1)
        self.assertTrue(bad[0]['opener'])

    def test_one_hangul_syllable_is_enough(self):
        """⚠️ The false positive to fear. Korean labels legitimately carry Latin
        — a brand, a station romanization, a film title — and flagging those
        would put a finding in the log on healthy cards, which is how a log
        stops being read. Measured 26 August 2026: across 99 Korean cards in the
        feed the ONLY Latin-only labels were the three above."""
        mixed = [('Seoul Sky 서울스카이', 'Seoul Sky (Lotte World Tower)'),
                 ('F1 더 무비', 'F1 The Movie')]
        self.assertEqual(S.check_korean(self._lines(mixed), '지금 서울은',
                                        'Seoul, right now'), [])

    def test_hanja_is_not_korean_for_this_bot(self):
        """⚠️ Why the range is Hangul syllables and NOT the CJK ideographs.
        Widening it would let a label of pure Hanja pass as Korean, and this
        account writes its Korean in Hangul — 90 days of all six bot feeds held
        not one Hanja. Without this the range is only a comment claiming to be
        load-bearing: a mutation widening it passed the whole suite."""
        hanja = [('漢江 水溫', 'Water temperature in the Han')]
        bad = S.check_korean(self._lines(hanja), '지금 서울은',
                             'Seoul, right now', log=lambda *_: None)
        self.assertEqual(len(bad), 1)
        self.assertFalse(bad[0]['copied'])     # not a copy, simply not Hangul

    def test_it_runs_with_the_model_checker_switched_off(self):
        """⚠️ The whole point: it is deterministic, so it must not sit behind
        CHECK_LABELS. A card built when the model checker is off, unreachable or
        out of quota is exactly when this is the only thing looking."""
        import inspect
        src = inspect.getsource(S.compose)
        i_check = src.index('check_korean(lines')
        i_gate = src.index('if CHECK_LABELS:')
        self.assertLess(i_check, i_gate)

    @unittest.mock.patch.object(S, 'REFUSE_UNTRANSLATED', True)
    def test_it_refuses_the_card(self):
        """Reversed 9 October 2026, his call: it used to let the card post
        ("a card that never posts is a dead bot"). English on the Korean card
        now refuses it."""
        pool = [S.fact(f'crowd_{i}', 'crowd', f'Estimated crowd, Place {i}',
                       f'{i},000', f'{i},000', pin=True,
                       label_ko=f'Estimated crowd, Place {i}')
                for i in (1, 2, 3)]
        sel = {'opener_en': 'Seoul, right now', 'opener_ko': 'Seoul, right now',
               'opener_emoji': '',
               'picks': [{'id': f['id'], 'label_en': '', 'label_ko': '',
                          'emoji': ''} for f in pool]}
        with self.assertRaises(S.CardRefused):
            S.compose(sel, pool)

    def test_main_exits_without_posting_on_a_refusal(self):
        import inspect
        src = inspect.getsource(S.main)
        self.assertIn('except CardRefused', src)
        # Caught before the login and every send, so nothing reaches Bluesky.
        self.assertLess(src.index('except CardRefused'), src.index('bsky_session.login'))

    def test_a_dry_run_writes_nothing_to_the_estate_log(self):
        """A test filing itself with the Sunday review is a fault invented by
        the reporting of it. Same rule as _observe_labels."""
        calls = []
        real = S.subprocess.run
        S.subprocess.run = lambda *a, **k: calls.append(a) or real(
            ['true'], capture_output=True)
        try:
            S.DRY_RUN = True
            S.check_korean(self._lines(self.AUG24), '지금 서울은',
                           'Seoul, right now', log=lambda *_: None)
        finally:
            S.subprocess.run = real
        self.assertEqual(calls, [])



class RotationStamp(unittest.TestCase):
    """last_rotation_at is what bot_health_check.py reads for the four
    rotation slots; the side slots must never refresh it (28 November 2026)."""

    def test_rotation_run_stamps_it(self):
        state = {'last_success_at': '2026-11-28T03:43:04+00:00'}
        with unittest.mock.patch.object(S, 'ONLY_CAT', None):
            S.stamp_rotation(state)
        self.assertEqual(state['last_rotation_at'], state['last_success_at'])

    def test_daily_or_only_run_leaves_it_alone(self):
        state = {'last_success_at': '2026-11-28T00:23:02+00:00',
                 'last_rotation_at': '2026-11-24T03:31:00+00:00'}
        with unittest.mock.patch.object(S, 'ONLY_CAT', 'wxday'):
            S.stamp_rotation(state)
        self.assertEqual(state['last_rotation_at'], '2026-11-24T03:31:00+00:00')


if __name__ == '__main__':
    unittest.main(verbosity=2)

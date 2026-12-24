"""Synthetic member stories. Never read or write a real journal."""
from datetime import datetime, timezone
import json
import unittest

from gbop_voice_web import journal_coach as coach
from gbop_voice_web.journal_story import fresh_narration, journal_today
from gbop_voice_web.voice_policy import STORY_VOICE_PROMPT
import test_journal_story as fixture


class NarrationTests(unittest.TestCase):
    setUp = fixture.JournalStoryTests.setUp
    tearDown = fixture.JournalStoryTests.tearDown
    review = fixture.JournalStoryTests.review
    call = fixture.JournalStoryTests.call
    saved = fixture.JournalStoryTests.saved
    clock = datetime(2040, 1, 11, 2, 30, tzinfo=timezone.utc).timestamp()

    def stage(self, text, values, **kwargs):
        self.context.begin_turn(None, now=self.clock)
        return self.context.run('stage_journal_story',
            dict(raw_story=text, story_json=json.dumps(values), **kwargs),
            lambda n,a: coach.coach_tool(self.db,10,20,n,a))

    def test_opening_then_fresh_setup_skips_unrelated_drafts_and_prior_trade(self):
        bus = self.stage('I traded silver long on the Bus.', {
            'asset':'XAGUSD','play':'11 O’Clock Bus','direction':'Bullish'})
        self.assertTrue(self.saved(bus)['saved'])
        for asset in ('EURUSD', 'USDJPY'):
            self.stage('I traded ' + asset + ' during my shift.', {'asset':asset})
        before = [tuple(r) for r in self.conn.execute('SELECT * FROM journal_story_drafts ORDER BY id')]
        self.assertEqual(len(before), 3)
        opening = self.stage('I would like to journal my trades from today.', {})
        self.assertTrue(opening['ok'],opening)
        self.assertIsNone(opening['next_question'])
        self.assertFalse(opening['ready_to_finalize'])
        self.assertEqual(opening['story']['trade_date'],'2040-01-10')
        narration = ('I missed a bearish move on silver. I went for a Young Lefty reversal bullishly. '
                     'It moved against me.')
        data = {'asset':'XAGUSD','play':'Young Lefty','direction':'Bearish','session':'day',
                'reported_outcome':'loss','result_r':-1,
                'entries':[{'entry_index':1,'status':'closed','pnl_text':'lost'}]}
        draft = self.stage(narration, data)
        self.assertEqual(draft['draft_id'],opening['draft_id'])
        self.assertTrue(draft['ready_to_finalize'],draft)
        self.assertIsNone(draft['next_question'])
        review = draft['review_before_finalize']
        self.assertEqual((review['direction'],review['trade_date'],review['session']),
                         ('Bullish','2040-01-10','day'))
        self.assertEqual(review['reported_outcome'],'unknown')
        self.assertIsNone(review['result_r'])
        self.assertEqual(draft['story']['entries'],[{'entry_index':1}])
        self.assertFalse(self.call('save_journal_story',{'draft_id':draft['draft_id']},'Okay.')['ok'])
        saved = self.saved(draft)
        self.assertTrue(saved['saved'],saved)
        self.assertEqual(saved['trade_number'],2)
        self.assertTrue(self.saved(draft)['saved'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM journals').fetchone()[0],2)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM thesis_executions').fetchone()[0],0)
        self.assertEqual(before,[tuple(r) for r in self.conn.execute(
            'SELECT * FROM journal_story_drafts WHERE id<>? ORDER BY id',(draft['draft_id'],))])

    def test_spoken_attempt_direction_survives_followups_and_save(self):
        opening = self.stage('Journal my trade today.', {})
        draft = self.stage('It was a bearish Young Lefty. I tried to double purge it, bullishly, '
                           'and the pattern did not complete.',
                           {'play':'Young Lefty','direction':'Bearish'})
        self.assertEqual(draft['draft_id'], opening['draft_id'])
        self.assertEqual(draft['review_before_finalize']['direction'], 'Bullish')
        self.assertIn('bullishly', draft['provenance']['direction']['evidence'])
        self.assertNotIn('reported_outcome', draft['story'])
        self.assertTrue(draft['next_question'])
        asset = self.stage('It was silver.', {'asset':'XAGUSD','direction':'Bearish'},
                           draft_id=draft['draft_id'])
        self.assertEqual(asset['story']['direction'], 'Bullish')
        update = self.stage('The outcome was a loss. It was a bearish Young Lefty on day shift.',
                            {'session':'day','reported_outcome':'loss','direction':'Bearish'},
                            draft_id=draft['draft_id'])
        self.assertTrue(self.saved(update)['saved'])
        meta = json.loads(self.conn.execute('SELECT metadata FROM journal_details').fetchone()[0])
        story = json.loads(meta['journal_story'])
        self.assertEqual(meta['title'], 'XAGUSD · Young Lefty · long · 2040-01-10')
        self.assertEqual(story['title'], meta['title'])
        self.assertEqual((meta['direction'], story['direction'], story['session'],
                          story['reported_outcome']), ('Bullish','Bullish','day','loss'))
        self.assertEqual(self.conn.execute('SELECT direction FROM theses').fetchone()[0], 'Bullish')
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM thesis_executions').fetchone()[0], 0)

    def test_opposite_attempt(self):
        first = self.stage('It was a bullish Young Lefty. I tried to double-purge it bearishly.',
                           {'asset':'NAS100','play':'Young Lefty','direction':'Bullish'})
        self.assertEqual(first['story']['direction'],'Bearish')
        self.assertIn('short',first['story']['title'])

    def test_no_guess_when_side_is_missing(self):
        missing = self.stage('It was a bullish Young Lefty. I tried to double purge it.',
                             {'asset':'NAS100','play':'Young Lefty','direction':'Bullish'})
        self.assertNotIn('direction',missing['story'])
        self.assertIn('position',missing['next_question'])

    def test_only_actual_first_person_attempts_are_directional(self):
        from gbop_voice_web.journal_direction import narrated_direction
        for text in ('If I tried a bullish double purge, I would wait.',
                     'She said I tried a bullish double purge.', 'I never tried a bearish double purge.',
                     'I tried to double purge it bullishly or bearishly.',
                     'Price tried to double purge it bullishly.', 'I tried to double purge it bullishly but never entered.'):
            self.assertFalse(narrated_direction(text),text)
        for text in ('I tried a bullish double purge.', 'I attempted the double purge bullishly.',
                     'My setup was bearish, so I went for a bullish double purge.'):
            self.assertEqual({d for d,_ in narrated_direction(text)}, {'Bullish'},text)
        fragment = 'It was a bullish setup, so I tried a double purge it bearishly and it did not work.'
        self.assertEqual({d for d,_ in narrated_direction(fragment)}, {'Bearish'})
        both = self.stage('I went short. Then I tried a bullish double purge.', {'asset':'NAS100'})
        self.assertNotIn('direction',both['story'])
        self.assertIn('conflicting',both['direction_status'])

    def test_day_attempt_uses_each_passage_and_keeps_side_on_followup(self):
        passages = ['It was a bullish Young Lefty. I tried the double purge bearishly.',
                    'It was a bearish Young Lefty. I tried a bullish double purge.']
        self.context.begin_turn(None,now=self.clock)
        args = {'raw_story':'Journal my trades from today. '+' '.join(passages), 'day_json':json.dumps({
            'trades':[{'trade_key':key,'narration':passage,'story':{
                'asset':asset,'play':'Young Lefty','direction':side}}
                for key,passage,asset,side in zip(('one','two'),passages,('NAS100','XAGUSD'),('Bullish','Bearish'))]})}
        out = self.context.run('stage_journal_day',args,lambda n,a:coach.coach_tool(self.db,10,20,n,a))
        self.assertTrue(out['ok'],out)
        self.assertEqual([t['story']['direction'] for t in out['trades']],['Bearish','Bullish'])
        update = self.call('stage_journal_day', {'draft_id':out['draft_id'],'day_json':json.dumps({
            'trades':[{'trade_key':'two','story':{'session':'day','direction':'Bearish'}}]})}, 'Second was day shift.')
        self.assertEqual([t['story']['direction'] for t in update['trades']],['Bearish','Bullish'])

    def test_different_known_play_does_not_prompt_even_for_a_legacy_draft(self):
        prior = self.stage('I traded gold long.',{'asset':'XAUUSD','play':"11 O'Clock Bus",'direction':'Bullish'})
        self.assertTrue(self.saved(prior)['saved'])
        draft = self.stage('Journal a new draft.',{'asset':'XAUUSD','play':'Young Lefty','direction':'Bullish'},new_draft=True)
        self.assertFalse(draft['new_trade'])
        self.assertEqual(self.saved(draft)['trade_number'],2)

    def test_typed_capture_then_extraction_keeps_exact_id(self):
        text = 'I would like to journal my trade from today. I went long on NAS.'
        self.context.begin_turn(text, now=self.clock)
        current = self.context._journal_story['id']
        result = self.context.run('stage_journal_story',dict(new_draft=True,story_json='{}'),
            lambda n,a: coach.coach_tool(self.db,10,20,n,a))
        self.assertEqual(result['draft_id'],current)
        self.assertEqual(result['story']['trade_date'],'2040-01-10')
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM journal_story_drafts').fetchone()[0],1)

    def test_fresh_voice_without_flags_is_not_attached_to_a_saved_trade(self):
        old = self.stage('I traded gold and lost.',{'asset':'XAUUSD','reported_outcome':'loss'})
        self.assertTrue(self.saved(old)['saved'])
        retarget = self.stage('I took a long trade on gold.',{'asset':'XAUUSD'},trade_number=1)
        self.assertFalse(retarget['ok'])
        draft = self.stage('I took a long trade on gold.',{'asset':'XAUUSD'})
        self.assertNotEqual(draft['draft_id'],old['draft_id'])
        wrong = self.stage('I am unsure of the exact time.',{},draft_id=draft['draft_id'],trade_number=1)
        self.assertFalse(wrong['ok'])
        updated = self.stage('I got dumped on.',{'reported_outcome':'loss'},draft_id=draft['draft_id'])
        self.assertNotIn('reported_outcome',updated['story'])
        changed = self.stage('I closed it for a loss.',{'reported_outcome':'loss'},draft_id=draft['draft_id'])
        self.assertEqual(changed['story']['reported_outcome'],'loss')
        self.assertEqual(self.saved(changed)['trade_number'],2)

    def test_retry_in_same_turn_uses_same_unsaved_draft(self):
        self.context.begin_turn(None, now=self.clock)
        args = dict(new_draft=True, raw_story='I traded gold and lost.', story_json='{"asset":"XAUUSD"}')
        runner = lambda n,a: coach.coach_tool(self.db,10,20,n,a)
        one = self.context.run('stage_journal_story',args,runner)
        two = self.context.run('stage_journal_story',args,runner)
        self.assertEqual(one['draft_id'],two['draft_id'])
        self.assertEqual(one['revision'],two['revision'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM journal_story_drafts').fetchone()[0],1)

    def test_daily_recap_never_conflates_a_missed_setup_or_assumes_an_exit(self):
        self.context.begin_turn(None,now=self.clock)
        passage = 'I missed a bearish move. I went for a reversal bullishly. I got dumped on.'
        args = {'raw_story':'Journal my trades from today. '+passage, 'day_json':json.dumps({
            'trades':[{'trade_key':'morning','narration':passage,'story':{
                'asset':'XAUUSD','direction':'Bearish','reported_outcome':'loss',
                'entries':[{'entry_index':1,'status':'closed'}]}}]})}
        out = self.context.run('stage_journal_day',args,lambda n,a:coach.coach_tool(self.db,10,20,n,a))
        self.assertTrue(out['ok'],out)
        self.assertEqual(out['trade_date'],'2040-01-10')
        self.assertEqual(out['counts']['closed_entries'],0)
        self.assertEqual(out['trades'][0]['story']['direction'],'Bullish')
        self.assertNotIn('reported_outcome',out['trades'][0]['story'])
        self.assertTrue(self.call('save_journal_day',{'draft_id':out['draft_id']},'Finalize it.')['saved'])
        before = list(self.conn.iterdump())
        conflict = self.call('stage_journal_day', {'draft_id':out['draft_id'],'day_json':json.dumps({
            'trades':[{'trade_key':'morning','story':{'asset':'EURUSD'}}]})}, 'I traded EURUSD long.')
        self.assertFalse(conflict['ok'])
        self.assertIn('new trade_key',conflict['error'])
        self.assertEqual(list(self.conn.iterdump()),before)

    def test_only_explicit_relative_dates_use_ny_and_observe_dst(self):
        self.assertIsNone(journal_today('I looked at a chart today.',self.clock))
        self.assertIsNone(journal_today('I traded yesterday. Log my trade today.',self.clock))
        july = datetime(2040,7,11,4,30,tzinfo=timezone.utc).timestamp()
        self.assertEqual(journal_today("Today's day shift",july),'2040-07-11')
        self.assertEqual(journal_today("Today's day shift",self.clock+7200),'2040-01-10')

    def test_continuations_and_hypotheticals_do_not_start_trades(self):
        for words in ('Update Trade #3. I took a long.', 'Resume my journal. I went short.',
                      'If I traded gold tomorrow', 'He said "I went long".',
                      'I took profit.', 'I added to my existing trade.', 'I never entered.',
                      'I traded gold. Do not save it.'):
            self.assertFalse(fresh_narration(words),words)
        self.assertTrue(fresh_narration('Separate new journal.'))
        self.assertTrue(fresh_narration('NAS, short 9ate8. Day shift.'))
        self.assertTrue(fresh_narration('GBAP, I would like to journal my trades from today.'))
        self.assertTrue(fresh_narration("So I went for a double purge bullishly and it didn't work."))
        self.assertIn('no old/new question', STORY_VOICE_PROMPT)
        tools = {t['name']:t['description'] for t in coach.COACH_TOOLS}
        for kind in ('story','day'):
            self.assertIn('Adverse move≠exit/loss', tools['stage_journal_'+kind])
            self.assertIn('read exact draft once', tools['save_journal_'+kind])

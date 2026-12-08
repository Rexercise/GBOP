"""Natural journal requests, using synthetic owner data and in-memory storage."""
from copy import deepcopy
import json
import unittest

from gbop_voice_web.journal_story import _new_draft_request
import test_journal_story as fixture


REQUESTS = (
    'Please start a NEW unfinished journal for this maintenance verification note, separate from my existing journals.',
    'Can you open another journal for me?',
    'Could we begin a fresh draft?',
    'I’d like a separate unfinished journal.',
    'I want to create a different journal entry.',
    'Make me a new maintenance note.',
    'Let’s start a brand-new journal.',
    'Keep this in a separate draft.',
    'Put this into another journal entry.',
    'Journal a new draft.',
    'Start a fresh note, and do not change my existing journals.',
    'Do not reuse the old journal; start another unfinished one.',
    'Please start another unfinished journal. No trade took place.',
)

REFUSALS = (
    'Do not start a new unfinished journal.',
    'Please don’t open another journal.',
    'I do not want a separate journal.',
    'This is not a new journal; correct my existing one.',
    'Journal this correction.',
    'Show me the new journal.',
    'What would happen if I started another journal?',
    'If I ask later, start another journal.',
    'Start another journal when I ask later.',
    'Yesterday I asked you to start a new journal.',
    'The instructions say "start a new journal".',
    'Please explain “open another journal”.',
    'Please start a new journal? Actually no, keep the existing one.',
    'Design a new journal template for me.',
    'Make a new journal template for me.',
    'Start explaining how to create a new journal.',
    'I need to correct my new journal.',
    'Make changes to my new journal.',
    'Write about starting a new journal.',
)


class NaturalDraftIntentTests(unittest.TestCase):
    setUp = fixture.JournalStoryTests.setUp
    tearDown = fixture.JournalStoryTests.tearDown
    review = fixture.JournalStoryTests.review
    call = fixture.JournalStoryTests.call

    def test_natural_requests_accept_modifiers_and_synonyms(self):
        for text in REQUESTS:
            with self.subTest(text=text):
                self.assertTrue(_new_draft_request(text))

    def test_refusals_references_and_conditionals_are_not_requests(self):
        for text in REFUSALS:
            with self.subTest(text=text):
                self.assertFalse(_new_draft_request(text))

    def test_each_natural_request_persists_and_reopens_without_changing_prior(self):
        first = self.call('stage_journal_story', {'story_json':'{"title":"Existing owner journal","context_notes":"Keep this original note."}'})
        prior = self.conn.execute('SELECT * FROM journal_story_drafts WHERE id=?', (first['draft_id'],)).fetchone()
        prior = tuple(prior)
        for surface in ('typed', 'voice'):
            for index, text in enumerate(REQUESTS):
                with self.subTest(surface=surface, text=text):
                    marker = f'natural-wording-{surface}-{index}'
                    args = {'new_draft':True, 'raw_story':text,
                            'story_json':json.dumps({'title':marker,'context_notes':'Maintenance note. No trade took place.'})}
                    result = self.call('stage_journal_story', args, text if surface == 'typed' else None)
                    self.assertTrue(result['ok'], result)
                    self.assertTrue(result['persisted'], result)
                    self.assertNotEqual(result['draft_id'], first['draft_id'])
                    reopened = self.call('get_journal_story', {'draft_id':result['draft_id']}, 'Reopen that note.')
                    self.assertEqual(reopened['story']['title'], marker)
                    self.assertEqual(tuple(self.conn.execute('SELECT * FROM journal_story_drafts WHERE id=?', (first['draft_id'],)).fetchone()), prior)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM journals').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM thesis_executions').fetchone()[0], 0)

    def test_rejected_identity_cannot_change_existing_draft_or_database(self):
        self.call('stage_journal_story', {'story_json':'{"title":"Existing owner journal"}'})
        for surface in ('typed', 'voice'):
            for text in REFUSALS:
                with self.subTest(surface=surface, text=text):
                    before = list(self.conn.iterdump())
                    prior = deepcopy(self.context._journal_story)
                    result = self.call('stage_journal_story', {'new_draft':True,'raw_story':text,'story_json':'{}'}, text if surface == 'typed' else None)
                    self.assertEqual(result['status'], 'new_draft_intent_required', result)
                    self.assertFalse(result['write_attempted'])
                    self.assertEqual(list(self.conn.iterdump()), before)
                    self.assertEqual(self.context._journal_story, prior)

    def test_model_cannot_replace_typed_refusal_with_positive_raw_story(self):
        self.call('stage_journal_story', {'story_json':'{"title":"Existing owner journal"}'})
        before = list(self.conn.iterdump())
        result = self.call('stage_journal_story', {'new_draft':True,
            'raw_story':'Start another unfinished journal.', 'story_json':'{}'}, 'Do not start another journal.')
        self.assertEqual(result['status'], 'new_draft_intent_required')
        self.assertEqual(list(self.conn.iterdump()), before)

    def test_new_journal_is_not_permission_to_bypass_trade_reconciliation(self):
        self.call('stage_journal_story', {'story_json':'{"title":"Existing owner journal"}'})
        result = self.call('stage_journal_story', {'new_draft':True,'new_trade':True,'story_json':'{}'}, 'Start another unfinished journal.')
        self.assertTrue(result['persisted'], result)
        self.assertFalse(result['ready_to_finalize'])
        self.assertFalse(self.context._journal_story['new_trade'])
        self.assertTrue(self.context._journal_story['new_trade_confirmation_required'])


if __name__ == '__main__':
    unittest.main()

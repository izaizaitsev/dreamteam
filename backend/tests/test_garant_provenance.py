import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from app.services.garant_provenance import validate_references, GarantReference
from app.services import draft_chat
from app.services.draft_agents import DraftRevision, ReviewerResponse, ReviewScores
from app.repositories import database as s

REPORT = {'sources': [{'topic': 1, 'text': 'The law requires maintenance.', 'name': 'Law', 'url': 'https://internet.garant.ru/#/document/1'}]}
REF = {'text': 'Maintenance is required.', 'topic': 1, 'source_quote': 'requires maintenance'}


class ProvenanceTests(unittest.TestCase):
    def test_exact_source_and_answer_required(self):
        self.assertEqual(validate_references('Maintenance is required.', [REF], REPORT), [REF])
        self.assertEqual(validate_references('Edited.', [REF], REPORT), [])
        self.assertEqual(validate_references(REF['text'], [REF], None), [])
        self.assertEqual(validate_references(REF['text'], [{**REF, 'topic': 99}], REPORT), [])
        self.assertEqual(validate_references(REF['text'], [{**REF, 'source_quote': 'invented'}], REPORT), [])

    def test_ambiguous_and_overlapping_annotations_removed(self):
        self.assertEqual(validate_references(REF['text'] * 2, [REF], REPORT), [])
        self.assertEqual(validate_references(REF['text'], [REF, REF], REPORT), [REF])

    def test_legacy_model_response_has_empty_references(self):
        from app.schemas.ai import Draft
        self.assertEqual(Draft(header={}, body='Answer', closing=None).garant_references, [])


class ChatProvenanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_persists_annotations_with_text_transactionally(self):
        with TemporaryDirectory() as folder, patch.object(s, 'settings', SimpleNamespace(database_path=str(Path(folder)/'test.sqlite3'))):
            s.init_db()
            s.execute("INSERT INTO appeals (id,external_id,source,text,raw_payload,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)", ('a', 'e', 'test', 'appeal', '{}', 'READY_FOR_REVIEW', s.now(), s.now()))
            payload = {'full_text': 'Old', 'garant_report': {'sources': []}}
            s.execute("INSERT INTO drafts (id,appeal_id,ai_payload,edited_text,status,created_at) VALUES (?,?,?,?,?,?)", ('d', 'a', json.dumps(payload), 'Old', 'PENDING', s.now()))
            reply = DraftRevision(full_text=REF['text'], message='Updated', legal_claims=[REF['text']])
            rating = ReviewerResponse(scores=dict.fromkeys(ReviewScores.model_fields, 2), total=12, errors=[],
                                      recommendations=[], legal_claims=[REF['text']], references=[GarantReference(**REF)])
            current_report = {**REPORT, 'warnings': []}
            with patch('app.ai.gigachat.structured', new_callable=AsyncMock, side_effect=[(reply, {}), (rating, {})]) as model, \
                 patch('app.services.legal_research.collect', new_callable=AsyncMock, return_value=current_report) as collect:
                await draft_chat.refine('d', 'Change', 'Old', 'Old', 'lawyer')
            stored = s.one('SELECT * FROM drafts WHERE id=?', ('d',))
            self.assertEqual(stored['edited_text'], REF['text'])
            self.assertEqual(json.loads(stored['ai_payload'])['garant_references'], [REF])
            self.assertEqual(len(draft_chat.history('d')), 2)
            self.assertEqual(model.call_args.args[2]['garant_sources'], REPORT['sources'])
            self.assertIsNone(model.await_args_list[0].args[2]['garant_report'])
            collect.assert_awaited_once_with(REF['text'])

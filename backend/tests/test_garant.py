import unittest
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch, AsyncMock
import httpx
from app.integrations.garant import GarantClient, GarantError
from app.integrations.garant_settings import update_settings, public_settings
from app.services.legal_research import collect
from app.core.settings import settings


class GarantTests(unittest.IsolatedAsyncioTestCase):
    def test_settings_never_return_token(self):
        with TemporaryDirectory() as directory, patch('app.integrations.garant_settings.settings', SimpleNamespace(garant_settings_path=str(Path(directory)/'garant.json'))):
            with self.assertRaises(ValueError):
                update_settings(True, None)
            self.assertEqual(update_settings(True, 'secret'), {'enabled': True, 'configured': True})
            update_settings(False, None)
            self.assertEqual(public_settings(), {'enabled': False, 'configured': True})

    async def test_disabled_makes_no_requests(self):
        with patch('app.services.legal_research.read_settings', return_value={'enabled': False}), patch.object(GarantClient, 'search', new_callable=AsyncMock) as search:
            self.assertIsNone(await collect('query'))
            search.assert_not_awaited()

    async def test_only_current_document_gets_exported(self):
        with patch('app.services.legal_research.read_settings', return_value={'enabled': True, 'token': 'secret'}), patch.object(GarantClient, 'search', new_callable=AsyncMock, return_value={'documents': [{'topic': 1, 'name': 'Law'}]}), patch.object(GarantClient, 'info', new_callable=AsyncMock, return_value={'status': 'Действующие'}), patch.object(GarantClient, 'redactions', new_callable=AsyncMock, return_value=[{'status': 'rs_Actual'}]), patch.object(GarantClient, 'snippets', new_callable=AsyncMock, return_value={'snippets': [{'entry': 2}]}), patch.object(GarantClient, 'block', new_callable=AsyncMock, return_value={'text': '<p>Law text</p>'}):
            report = await collect('query')
            self.assertIn('Law text', report['sources'][0]['text'])
            self.assertFalse(report['warnings'])

    async def test_api_failure_is_visible(self):
        with patch('app.services.legal_research.read_settings', return_value={'enabled': True, 'token': 'secret'}), patch.object(GarantClient, 'search', new_callable=AsyncMock, side_effect=GarantError('error')):
            self.assertTrue((await collect('query'))['warnings'])


class DraftVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_reviewer_only_confirms_current_garant_quotes(self):
        from app.services.draft_agents import assess, ReviewerResponse, ReviewScores
        from app.services.garant_provenance import GarantReference

        supported = "A confirmed legal statement."
        unsupported = "An unconfirmed deadline."
        answer = f"{supported} {unsupported}"
        report = {"sources": [{"topic": 1, "text": "Exact language in current law."}], "warnings": []}

        async def model(schema, system, payload, *, max_tokens):
            self.assertIs(schema, ReviewerResponse)
            self.assertEqual(max_tokens, settings.draft_review_max_tokens)
            self.assertEqual(payload["full_text"], answer)
            self.assertEqual(payload["garant_sources"], report["sources"])
            self.assertNotIn("feedback", payload)
            return ReviewerResponse(
                scores=dict.fromkeys(ReviewScores.model_fields, 2), total=12,
                references=[
                    GarantReference(text=supported, topic=1, source_quote="Exact language in current law."),
                    GarantReference(text=unsupported, topic=1, source_quote="Fabricated quotation"),
                ],
                legal_claims=[supported, unsupported], errors=[], recommendations=[],
            ), {}

        candidate = {"full_text": answer, "legal_claims": [supported]}
        with patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=report) as collect, \
             patch("app.ai.gigachat.structured", side_effect=model):
            review = await assess(candidate, {"appeal": {"text": "Appeal"}}, 1)

        collect.assert_awaited_once_with(supported)
        self.assertEqual(review["status"], "NEEDS_REVISION")
        self.assertEqual(review["total"], 10)
        self.assertEqual([ref["text"] for ref in candidate["garant_references"]], [supported])
        self.assertIn(unsupported, candidate["garant_report"]["warnings"][0])

    async def test_citation_without_current_sources_cannot_pass(self):
        from app.services.draft_agents import assess, ReviewerResponse, ReviewScores

        candidate = {"full_text": "Срок установлен ст. 161 ЖК РФ.", "legal_claims": []}
        rating = ReviewerResponse(scores=dict.fromkeys(ReviewScores.model_fields, 2), total=12,
                                  errors=["Срок не подтверждён Гарантом.", "Нет даты начала срока."],
                                  recommendations=["Проверьте дату начала срока."], legal_claims=[], references=[])
        with patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None), \
             patch("app.ai.gigachat.structured", new_callable=AsyncMock, return_value=(rating, {})) as model:
            review = await assess(candidate, {}, 1)

        self.assertEqual(review["status"], "NEEDS_REVISION")
        self.assertEqual(review["scores"]["legal_citations"], 1)
        self.assertEqual(candidate["garant_references"], [])
        self.assertIsNone(candidate["garant_report"])
        self.assertFalse(model.await_args.args[2]["garant_enabled"])
        self.assertEqual(review["errors"], ["Нет даты начала срока."])


class LimitsTests(unittest.IsolatedAsyncioTestCase):
    async def test_client_uses_limits_get(self):
        with patch.object(GarantClient, 'request', new_callable=AsyncMock, return_value=[]) as request:
            self.assertEqual(await GarantClient('secret').limits(), [])
            request.assert_awaited_once_with('GET', 'limits')

    async def test_limits_available_when_generation_disabled(self):
        from app.api.settings import garant_limits
        response = [{'title': 'Экспорт', 'value': 0, 'names': ['topic/html']}]
        with patch('app.integrations.garant_settings.read_settings', return_value={'enabled': False, 'token': 'secret'}), patch.object(GarantClient, 'limits', new_callable=AsyncMock, return_value=response):
            self.assertEqual([item.model_dump() for item in await garant_limits()], response)

    async def test_missing_token_does_not_call_api(self):
        from fastapi import HTTPException
        from app.api.settings import garant_limits
        with patch('app.integrations.garant_settings.read_settings', return_value={'enabled': False, 'token': ''}), patch.object(GarantClient, 'limits', new_callable=AsyncMock) as limits:
            with self.assertRaises(HTTPException) as caught:
                await garant_limits()
            self.assertEqual(caught.exception.status_code, 400)
            limits.assert_not_awaited()

    async def test_upstream_and_invalid_response(self):
        from fastapi import HTTPException
        from app.api.settings import garant_limits
        for response in (GarantError('Гарант: HTTP 401'), {'unexpected': 'data'}):
            kwargs = {'side_effect': response} if isinstance(response, Exception) else {'return_value': response}
            with patch('app.integrations.garant_settings.read_settings', return_value={'enabled': False, 'token': 'secret'}), patch.object(GarantClient, 'limits', new_callable=AsyncMock, **kwargs):
                with self.assertRaises(HTTPException) as caught:
                    await garant_limits()
                self.assertEqual(caught.exception.status_code, 502)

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
    async def test_garant_checks_single_draft_and_flags_unsupported_claims(self):
        from app.services import processing
        from app.services.legal_research import DraftCheck
        from app.services.garant_provenance import GarantReference
        from app.schemas.ai import Draft

        row = dict(raw_payload='{}', title='Topic', text='Appeal', applicant_name=None, received_at=None)
        candidates = [{"id": str(i), "appeal_text": "Earlier appeal", "decision_text": None}
                      for i in range(7)]
        supported = "A confirmed legal statement."
        unsupported = "An unconfirmed deadline."
        report = {"sources": [{"topic": 1, "text": "Exact language in current law."}], "warnings": []}
        events = []

        async def model(schema, system, payload):
            if schema is Draft:
                self.assertNotIn("garant_report", payload)
                self.assertEqual([c["id"] for c in payload["similar_cases"]], ["0", "1", "2", "3", "4"])
                events.append("draft")
                return Draft(header={}, body=f"{supported} {unsupported}", closing=None,
                             legal_claims=[supported, unsupported]), {}
            self.assertIs(schema, DraftCheck)
            self.assertEqual(payload["full_text"], f"{supported} {unsupported}")
            events.append("verify")
            return DraftCheck(
                references=[
                    GarantReference(text=supported, topic=1, source_quote="Exact language in current law."),
                    GarantReference(text=unsupported, topic=1, source_quote="Fabricated quotation"),
                ],
                warnings=[],
            ), {}

        async def collect_after_generation(query):
            self.assertEqual(query, f"{supported}\n{unsupported}")
            events.append("garant")
            return report

        with patch.object(processing, "appeal", return_value=row), \
             patch.object(processing, "load_context", return_value=[]), \
             patch.object(processing, "find_templates", new_callable=AsyncMock, return_value=[]), \
             patch.object(processing.s, "latest", return_value=candidates), \
             patch.object(processing, "set_status"), patch.object(processing.s, "execute"), \
             patch.object(processing.s, "result"), patch.object(processing.s, "audit"), \
             patch("app.services.legal_research.collect", side_effect=collect_after_generation), \
             patch.object(processing.ai.gigachat, "structured", side_effect=model):
            result = await processing.generate_draft("appeal")

        self.assertEqual(events, ["draft", "garant", "verify"])
        self.assertNotIn("variants", result)
        self.assertEqual([ref["text"] for ref in result["garant_references"]], [supported])
        self.assertIn(unsupported, result["garant_report"]["warnings"][0])

    async def test_generation_failure_preserves_previous_draft(self):
        from app.services import processing
        row = dict(raw_payload='{}', title='Topic', text='Appeal', applicant_name=None, received_at=None)
        with patch.object(processing, 'appeal', return_value=row), patch.object(processing, 'load_context', return_value=[]), patch.object(processing, 'find_templates', new_callable=AsyncMock, return_value=[]), patch.object(processing.s, 'latest', return_value=[]), patch.object(processing, 'set_status'), patch.object(processing.s, 'execute') as execute, patch('app.services.legal_research.collect', new_callable=AsyncMock, return_value=None), patch.object(processing.ai.gigachat, 'structured', new_callable=AsyncMock, side_effect=RuntimeError('upstream')):
            with self.assertRaises(RuntimeError):
                await processing.generate_draft('appeal')
            execute.assert_not_called()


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

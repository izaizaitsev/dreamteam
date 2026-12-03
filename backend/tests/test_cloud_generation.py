"""Cloud.ru generation uses API keys without OAuth and persists provider selection."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
import httpx
from app.integrations import generation_profile as gp
from app.integrations.gigachat import GigaChatClient
from app.schemas.ai import Draft
from app.services.draft_agents import ReviewerResponse, ReviewScores


class CloudGenerationTests(unittest.IsolatedAsyncioTestCase):
    def test_persist_switch_and_keep_keys_secret(self):
        with TemporaryDirectory() as folder, patch.object(gp, 'settings', SimpleNamespace(database_path=str(Path(folder)/'db'), gigachat_model='direct')), patch.object(gp, 'embedding_key', return_value='embedding-secret'), patch.object(gp, 'gigachat_key', return_value='oauth-secret'):
            self.assertEqual(gp.public_profile()['provider'], 'oauth')
            result = gp.save_profile('cloudru')
            self.assertEqual(result['model'], gp.CLOUD_MODEL)
            self.assertTrue(result['cloud_uses_embedding_key'])
            gp.save_profile('cloudru', 'separate-secret')
            self.assertEqual(gp.cloud_key(), 'separate-secret')
            gp.save_profile('oauth')
            self.assertEqual(gp.cloud_key(), 'separate-secret')
            self.assertNotIn('secret', json.dumps(gp.public_profile()))

    def test_cloud_requires_available_key(self):
        with TemporaryDirectory() as folder, patch.object(gp, 'settings', SimpleNamespace(database_path=str(Path(folder)/'db'))), patch.object(gp, 'embedding_key', return_value=''):
            with self.assertRaises(ValueError):
                gp.save_profile('cloudru')
            self.assertFalse(gp.profile_path().exists())

    async def test_cloud_structured_generation_never_calls_oauth(self):
        calls = []
        def respond(request):
            calls.append(request)
            self.assertEqual(str(request.url), gp.CLOUD_URL + '/chat/completions')
            self.assertEqual(request.headers['Authorization'], 'Bearer api-secret')
            body = json.loads(request.content)
            self.assertEqual(body['model'], gp.CLOUD_MODEL)
            self.assertEqual(body['max_tokens'], 2500)
            self.assertEqual(body['temperature'], 0.1)
            self.assertNotIn('top_p', body)
            return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps({'header': {}, 'body': 'Answer', 'closing': None})}}], 'usage': {'total_tokens': 20}})
        real_client = httpx.AsyncClient
        def factory(**kwargs):
            self.assertIs(kwargs['verify'], True)
            return real_client(transport=httpx.MockTransport(respond), **kwargs)
        with patch('app.integrations.gigachat.profile', return_value={'provider': 'cloudru', 'api_key': 'api-secret'}), patch.object(GigaChatClient, 'access_token', new_callable=AsyncMock) as oauth, patch('app.integrations.gigachat.httpx.AsyncClient', side_effect=factory), patch('app.integrations.gigachat.gigachat_tls_verify') as tls:
            parsed, usage = await GigaChatClient().structured(Draft, 'system', {'header_schema': {'properties': {}}, 'header_values': {}})
            self.assertEqual(parsed.body, 'Answer')
            self.assertEqual(usage['total_tokens'], 20)
            oauth.assert_not_awaited()
            tls.assert_not_called()
            self.assertEqual(len(calls), 1)

    async def test_cloud_401_does_not_trigger_oauth_refresh(self):
        real_client = httpx.AsyncClient
        with patch('app.integrations.gigachat.profile', return_value={'provider': 'cloudru', 'api_key': 'api-secret'}), patch.object(GigaChatClient, 'access_token', new_callable=AsyncMock) as oauth, patch('app.integrations.gigachat.httpx.AsyncClient', side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(lambda request: httpx.Response(401)), **kwargs)):
            with self.assertRaises(httpx.HTTPStatusError):
                await GigaChatClient().complete([])
            oauth.assert_not_awaited()

    async def test_reviewer_uses_larger_budget_and_retries_without_truncated_output(self):
        requests = []
        truncated = '{"errors":["OBSOLETE-PARTIAL'
        review = ReviewerResponse(scores=dict.fromkeys(ReviewScores.model_fields, 2), total=12,
                                  errors=[], recommendations=[], legal_claims=[], references=[])

        def respond(request):
            requests.append(json.loads(request.content))
            content = truncated if len(requests) == 1 else review.model_dump_json()
            return httpx.Response(200, json={"choices": [{
                "finish_reason": "length" if len(requests) == 1 else "stop",
                "message": {"content": content},
            }]})

        client = httpx.AsyncClient
        with patch("app.integrations.gigachat.profile", return_value={"provider": "cloudru", "api_key": "test"}), \
             patch("app.integrations.gigachat.httpx.AsyncClient",
                   side_effect=lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)):
            parsed, _ = await GigaChatClient().structured(ReviewerResponse, "system", {}, max_tokens=4096)

        self.assertEqual(parsed.total, 12)
        self.assertEqual([request["max_tokens"] for request in requests], [4096, 4096])
        self.assertEqual([message["role"] for message in requests[1]["messages"]], ["system", "user"])
        self.assertNotIn(truncated, str(requests[1]["messages"]))
        self.assertIn("Сформируй ответ заново", requests[1]["messages"][0]["content"])

    async def test_reviewer_falls_back_if_provider_rejects_the_output_budget(self):
        budgets = []
        review = ReviewerResponse(scores=dict.fromkeys(ReviewScores.model_fields, 2), total=12,
                                  errors=[], recommendations=[], legal_claims=[], references=[])

        def respond(request):
            budgets.append(json.loads(request.content)["max_tokens"])
            if len(budgets) == 1:
                return httpx.Response(400, json={"error": {"param": "max_tokens", "message": "max_tokens exceeds limit"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": review.model_dump_json()}}]})

        client = httpx.AsyncClient
        with patch("app.integrations.gigachat.profile", return_value={"provider": "cloudru", "api_key": "test"}), \
             patch("app.integrations.gigachat.httpx.AsyncClient",
                   side_effect=lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)):
            parsed, _ = await GigaChatClient().structured(ReviewerResponse, "system", {}, max_tokens=4096)

        self.assertEqual(parsed.total, 12)
        self.assertEqual(budgets, [4096, 2500])

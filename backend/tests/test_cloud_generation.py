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

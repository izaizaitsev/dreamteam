"""Rate-limit retries use provider cooldowns and serialize concurrent callers."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch
import httpx
from fastapi import HTTPException
from app.integrations.gigachat import GigaChatClient, GigaChatRateLimitError, rate_limit_delay
from app.api.dependencies import ai_failure


class RateLimitTests(unittest.IsolatedAsyncioTestCase):
    async def call_with_responses(self, responses):
        real_client = httpx.AsyncClient
        transport = httpx.MockTransport(lambda request: responses.pop(0))
        with patch.object(GigaChatClient, 'access_token', new_callable=AsyncMock, return_value='test-token'), patch('app.integrations.gigachat.gigachat_tls_verify', return_value=True), patch('app.integrations.gigachat.httpx.AsyncClient', side_effect=lambda **kwargs: real_client(transport=transport, **kwargs)), patch('app.integrations.gigachat.asyncio.sleep', new_callable=AsyncMock) as sleep, patch('app.integrations.gigachat.random.uniform', return_value=0):
            result = await GigaChatClient().complete([])
            return result, sleep

    async def test_retry_after_then_success(self):
        result, sleep = await self.call_with_responses([httpx.Response(429, headers={'Retry-After': '17'}), httpx.Response(200, json={'usage': {}})])
        self.assertEqual(result, {'usage': {}})
        sleep.assert_awaited_once_with(17)

    async def test_exhaustion_is_friendly(self):
        with self.assertRaises(GigaChatRateLimitError) as caught:
            await self.call_with_responses([httpx.Response(429) for _ in range(4)])
        self.assertEqual(caught.exception.retry_after, 40)
        self.assertNotIn('chat/completions', str(caught.exception))

    async def test_long_cooldown_not_retried_early(self):
        with self.assertRaises(GigaChatRateLimitError) as caught:
            await self.call_with_responses([httpx.Response(429, headers={'Retry-After': '120'})])
        self.assertEqual(caught.exception.retry_after, 120)

    async def test_concurrent_completions_are_serialized(self):
        client = GigaChatClient()
        active = 0
        maximum = 0
        async def complete(messages, *, max_tokens=None):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0)
            active -= 1
            return {}
        with patch.object(client, '_complete', side_effect=complete):
            await asyncio.gather(client.complete([]), client.complete([]), client.complete([]))
        self.assertEqual(maximum, 1)

    def test_invalid_retry_after_falls_back(self):
        with patch('app.integrations.gigachat.random.uniform', return_value=0):
            self.assertEqual(rate_limit_delay(httpx.Response(429, headers={'Retry-After': 'bad'}), 1), 10)

    def test_http_error_has_retry_header(self):
        with self.assertRaises(HTTPException) as caught:
            ai_failure(GigaChatRateLimitError(30))
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(caught.exception.headers['Retry-After'], '30')

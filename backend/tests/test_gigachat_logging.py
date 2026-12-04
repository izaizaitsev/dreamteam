"""Model request logs record outcomes without credentials or prompt content."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.integrations.gigachat import GigaChatClient, parse_model_json
from app.schemas.ai import Draft


class GigaChatLoggingTest(unittest.TestCase):
    def test_recovers_only_decorative_json_suffix(self):
        for text in ('{"text":"Ответ"}}', '{"text":"Ответ"};\n```'):
            with self.subTest(text=text):
                self.assertEqual(parse_model_json(text), {"text": "Ответ"})
        self.assertEqual(parse_model_json('{"text":"Первая строка\nВторая строка"}}'),
                         {"text": "Первая строка\nВторая строка"})
        for text in ('{"text":"Ответ"} {"text":"Другой ответ"}', '{"text":"Ответ"} пояснение', '{"text":"обрыв'):
            with self.subTest(text=text), self.assertRaises(json.JSONDecodeError):
                parse_model_json(text)

    def test_invalid_json_retry_does_not_repeat_bad_output(self):
        draft = json.dumps({"header": {}, "body": "Ответ", "closing": None})
        payload = {"header_schema": {"properties": {}}, "header_values": {}}
        sent = []

        async def complete(messages, *, max_tokens=None):
            sent.append([*messages])
            content = draft + " {}" if len(sent) == 1 else draft
            return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}

        with patch.object(GigaChatClient, "complete", side_effect=complete):
            parsed, _ = asyncio.run(GigaChatClient().structured(Draft, "system", payload))

        self.assertEqual(parsed.body, "Ответ")
        self.assertEqual([message["role"] for message in sent[1]], ["system", "user"])

    def test_example_documents_allow_the_application_to_assemble_full_text(self):
        draft = {"header": {}, "body": "Текст проекта", "closing": None, "full_text": ""}
        reply = {"choices": [{"message": {"content": json.dumps(draft)}}]}
        payload = {"templates": [{"id": "example", "body": "Образец ответа"}],
                   "header_schema": {"properties": {}}, "header_values": {}}
        with patch.object(GigaChatClient, "complete", new=AsyncMock(return_value=reply)) as complete:
            parsed, _ = asyncio.run(GigaChatClient().structured(Draft, "system", payload))
        self.assertEqual(parsed.body, "Текст проекта")
        self.assertEqual(parsed.full_text, "")
        self.assertEqual(complete.await_count, 1)

    def test_empty_body_is_retried(self):
        draft = {"header": {}, "closing": None, "full_text": ""}
        empty = {"choices": [{"message": {"content": json.dumps({**draft, "body": ""})}}]}
        filled = {"choices": [{"message": {"content": json.dumps({**draft, "body": "Текст ответа"})}}]}
        payload = {"templates": [], "header_schema": {"properties": {}}, "header_values": {}}
        with patch.object(GigaChatClient, "complete", new=AsyncMock(side_effect=[empty, filled])) as complete:
            with self.assertLogs("uvicorn.error", level="WARNING"):
                parsed, _ = asyncio.run(GigaChatClient().structured(Draft, "system", payload))
        self.assertEqual(parsed.body, "Текст ответа")
        self.assertEqual(complete.await_count, 2)

    def test_chat_response_is_logged_without_payload(self):
        def respond(request: httpx.Request):
            self.assertEqual(request.headers["Authorization"], "Bearer test-token")
            return httpx.Response(200, json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"total_tokens": 17},
            })

        real_client = httpx.AsyncClient

        def mock_client(**kwargs):
            return real_client(transport=httpx.MockTransport(respond), **kwargs)

        with patch.object(GigaChatClient, "access_token", new=AsyncMock(return_value="test-token")), \
             patch("app.integrations.gigachat.gigachat_tls_verify", return_value=True), \
             patch("app.integrations.gigachat.httpx.AsyncClient", side_effect=mock_client):
            with self.assertLogs("uvicorn.error", level="INFO") as logs:
                result = asyncio.run(GigaChatClient().complete([
                    {"role": "user", "content": "Секретное обращение"},
                ]))

        self.assertEqual(result["usage"]["total_tokens"], 17)
        self.assertIn("GigaChat request", logs.output[0])
        self.assertIn("GigaChat response", logs.output[1])
        self.assertIn("total_tokens=17", logs.output[1])
        self.assertNotIn("test-token", " ".join(logs.output))
        self.assertNotIn("Секретное обращение", " ".join(logs.output))


if __name__ == "__main__":
    unittest.main()

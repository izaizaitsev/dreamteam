"""End-to-end workflow with local AI adapters replaced by deterministic fakes."""
import asyncio
import unittest
import json
import ssl
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch
import httpx
from docx import Document

from fastapi.testclient import TestClient
from fastapi import Request
from app import ai
from app.api.draft_progress import draft_response
from app.main import app
from app.core.settings import settings
from app.integrations.credentials import gigachat_key
from app.services.template_documents import DOCX_MEDIA_TYPE
from app.services.draft_agents import DraftRevision, ReviewerResponse, ReviewScores
from app.repositories import database as s


def rating(*, errors=(), recommendations=(), **overrides):
    scores = {**dict.fromkeys(ReviewScores.model_fields, 2), **overrides}
    return ReviewerResponse(scores=scores, total=sum(scores.values()), errors=list(errors),
                            recommendations=list(recommendations), legal_claims=[], references=[])


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        Path("backend/data").mkdir(parents=True, exist_ok=True)
        self.db_path = Path("backend/data/test_workflow.sqlite3").resolve()
        self.db_path.unlink(missing_ok=True)
        self.key_path = Path("backend/data/test_gigachat_auth_key").resolve()
        self.key_path.unlink(missing_ok=True)
        self.original_key_path = settings.gigachat_key_path
        object.__setattr__(settings, "gigachat_key_path", str(self.key_path))
        self.keys = (settings.api_key, settings.admin_api_key, settings.lawyer_api_key,
                     settings.operator_api_key)
        self.original_database_path = settings.database_path
        self.original_admin_password = settings.admin_password
        object.__setattr__(settings, "database_path", str(self.db_path))
        object.__setattr__(settings, "admin_password", "test-password-only")
        object.__setattr__(settings, "api_key", "workflow-test-key")
        self.client = TestClient(app, headers={"X-API-Key": "workflow-test-key"})
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        object.__setattr__(settings, "database_path", self.original_database_path)
        object.__setattr__(settings, "admin_password", self.original_admin_password)
        for name, value in zip(("api_key", "admin_api_key", "lawyer_api_key", "operator_api_key"), self.keys):
            object.__setattr__(settings, name, value)
        object.__setattr__(settings, "gigachat_key_path", self.original_key_path)
        self.key_path.unlink(missing_ok=True)
        self.db_path.unlink(missing_ok=True)

    def test_gigachat_tls_and_analysis_error(self):
        self.assertIsInstance(ai.gigachat_tls_verify(), ssl.SSLContext)
        self.client.post("/api/import/appeals", json=[{"external_id": "SSL-1", "text": "Протечка трубы"}])
        appeal_id = self.client.get("/api/appeals").json()[0]["id"]

        async def fail_search(_appeal_id, *, track_status):
            raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")

        with patch("app.services.processing.search", fail_search):
            response = self.client.post(f"/api/appeals/{appeal_id}/process")
        self.assertEqual(response.status_code, 502)
        self.assertIn("сертификат", response.json()["detail"])
        self.assertEqual(self.client.get(f"/api/appeals/{appeal_id}").json()["status"], "ERROR")

    def test_manual_appeal_opens_as_new_and_can_generate_a_draft(self):
        self.assertEqual(self.client.post("/api/appeals", json={"text": "  "}).status_code, 400)
        created = self.client.post("/api/appeals", json={
            "title": " Тема ", "text": "Описание обращения", "applicant_name": " Заявитель ",
        })
        self.assertEqual(created.status_code, 201, created.text)
        appeal_id = created.json()["id"]
        path = f"/api/appeals/{appeal_id}"
        card = self.client.get(path).json()
        self.assertEqual((card["status"], card["source"], card["title"], card["applicant_name"]),
                         ("NEW", "Вручную", "Тема", "Заявитель"))
        self.assertTrue(card["external_id"].startswith("MANUAL-"))
        self.assertIsNone(card["draft"])
        self.assertEqual(card["audit"][0]["action"], "appeal_created")
        self.assertIn(appeal_id, [row["id"] for row in self.client.get("/api/appeals").json()])

        instruction = "Ответь в двух абзацах"
        self.assertEqual(self.client.post(f"{path}/generate-draft", json={"instruction": "x" * 4001}).status_code, 422)
        with patch.object(ai.gigachat, "structured", new_callable=AsyncMock,
                          side_effect=[(ai.Draft(header={}, body="Ответ", closing=None), {}), (rating(), {})]) as model, \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None):
            generated = self.client.post(f"{path}/generate-draft", json={"instruction": f" {instruction} "})
        self.assertEqual(generated.status_code, 200, generated.text)
        model_payload = model.await_args_list[0].args[2]
        self.assertEqual(model_payload["user_instruction"], instruction)
        self.assertEqual(model_payload["appeal"]["text"], "Описание обращения")
        saved = self.client.get(path).json()
        self.assertEqual(saved["text"], "Описание обращения")
        self.assertEqual(saved["draft"]["edited_text"], "Ответ")
        self.assertEqual(saved["draft"]["ai_payload"]["generation_instruction"], instruction)

    def test_draft_review_survives_missing_references_and_extra_closing_brace(self):
        response = self.client.post("/api/appeals", json={"text": "Прошу сообщить о результатах осмотра."})
        appeal_id = response.json()["id"]

        async def complete(messages, *, max_tokens=None):
            payload = json.loads(messages[1]["content"])
            if "header_schema" in payload:
                draft = {"header": dict.fromkeys(payload["header_schema"]["required"]),
                         "body": "Обращение получено.", "closing": None}
                content = json.dumps(draft, ensure_ascii=False)
            else:
                content = rating().model_dump_json(exclude={"references"}) + "}"
            return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}

        with patch.object(ai.gigachat, "complete", side_effect=complete) as model:
            response = self.client.post(f"/api/appeals/{appeal_id}/generate-draft")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(model.await_count, 2)
        result = response.json()
        self.assertEqual(result["quality_review"]["status"], "PASSED")
        self.assertEqual(result["quality_review"]["total"], 12)
        self.assertEqual(result["garant_references"], [])
        saved = self.client.get(f"/api/appeals/{appeal_id}/draft").json()
        self.assertEqual(saved["edited_text"], "Обращение получено.")
        self.assertEqual(saved["ai_payload"]["quality_review"]["status"], "PASSED")

    def test_two_review_iterations_end_in_manual_review_if_issues_remain(self):
        appeal_id = self.client.post("/api/appeals", json={"text": "Запрос о состоянии трубы"}).json()["id"]
        reviewed = []

        async def model(schema, system, payload, *, max_tokens=None):
            if schema is ai.Draft:
                return ai.Draft(header={}, body="Первая версия", closing=None), {}
            if schema is DraftRevision:
                self.assertEqual(payload["feedback"]["errors"], ["Нет ответа на вопрос о трубе"])
                self.assertEqual(payload["feedback"]["recommendations"], ["Ответьте на вопрос о трубе"])
                return DraftRevision(full_text="Вторая версия", message="Ответ уточнён"), {}
            self.assertIs(schema, ReviewerResponse)
            self.assertNotIn("feedback", payload)
            self.assertNotIn("current_text", payload)
            reviewed.append(payload["full_text"])
            return rating(completeness=1, errors=["Нет ответа на вопрос о трубе"],
                          recommendations=["Ответьте на вопрос о трубе"]), {}

        with patch.object(ai.gigachat, "structured", side_effect=model) as llm, \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None) as garant:
            response = self.client.post(f"/api/appeals/{appeal_id}/generate-draft",
                                        headers={"Accept": "application/x-ndjson"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("application/x-ndjson", response.headers["Content-Type"])
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertTrue(all(event["max_iterations"] == 2 for event in events[:-1]))
        phases = [(event["stage"], event["iteration"]) for event in events[:-1]]
        self.assertEqual(phases, [
            ("retrieval", None), ("context", None), ("generating", 1), ("sources", 1), ("reviewing", 1),
            ("correcting", 2), ("sources", 2), ("reviewing", 2), ("saving", 2),
        ])
        self.assertEqual(events[-1]["type"], "result")
        draft = events[-1]["data"]
        self.assertEqual(draft["quality_review"]["status"], "MANUAL_REQUIRED")
        self.assertEqual(draft["quality_review"]["iteration"], 2)
        self.assertEqual(draft["quality_review"]["max_iterations"], 2)
        self.assertEqual(draft["quality_review"]["total"], 11)
        self.assertEqual(llm.await_count, 4)
        self.assertEqual([call.args[0] for call in garant.await_args_list], reviewed)
        versions = s.all_rows("SELECT * FROM draft_versions WHERE draft_id=? ORDER BY iteration", (draft["draft_id"],))
        self.assertEqual([row["answer"] for row in versions], reviewed)
        self.assertEqual([json.loads(row["assessment"])["status"] for row in versions],
                         ["NEEDS_REVISION", "MANUAL_REQUIRED"])
        self.assertEqual(self.client.get(f"/api/appeals/{appeal_id}/draft").json()["status"], "PENDING")

    def test_fresh_review_after_chat_and_edited_approval_request(self):
        appeal_id = self.client.post("/api/appeals", json={"text": "Проверка трубы"}).json()["id"]
        route = f"/api/appeals/{appeal_id}/generate-draft"
        older_history = [{"role": "user", "content": f"Уточнение {index}"} for index in range(14)]

        async def model(schema, system, payload, *, max_tokens=None):
            if schema is ai.Draft:
                return ai.Draft(header={}, body="Первый ответ", closing=None), {}
            if schema is DraftRevision:
                if not payload["preserve_text"]:
                    self.assertEqual(payload["history"], [*older_history, {"role": "user", "content": "Новые данные"}])
                return DraftRevision(full_text="Ответ после уточнения", message="Ответ уточнён"), {}
            self.assertIs(schema, ReviewerResponse)
            self.assertNotIn("feedback", payload)
            if payload["full_text"] == "Ответ после уточнения":
                self.assertEqual(payload["history"], [*older_history, {"role": "user", "content": "Новые данные"}])
            if payload["full_text"] == "Правка сотрудника":
                raise RuntimeError("Reviewer unavailable")
            return rating(), {}

        with patch.object(ai.gigachat, "structured", side_effect=model), \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None) as garant:
            first_draft_id = self.client.post(route).json()["draft_id"]
            for item in older_history:
                s.execute("INSERT INTO draft_chat VALUES (?,?,?,?,?,?)",
                          (s.uid(), first_draft_id, item["role"], item["content"], "Первый ответ", s.now()))
            draft_id = self.client.post(route).json()["draft_id"]
            path = f"/api/drafts/{draft_id}"
            headers = {"Accept": "application/x-ndjson"}
            invalid = self.client.post(f"{path}/chat", headers=headers, json={
                "base_text": "Устаревший текст", "text": "Первый ответ", "instruction": "Новые данные",
            })
            self.assertEqual(json.loads(invalid.text)["status"], 409)
            chatbot = self.client.post(f"{path}/chat", json={
                "base_text": "Первый ответ", "text": "Первый ответ", "instruction": "Новые данные",
            }, headers=headers)
            self.assertEqual(chatbot.status_code, 200, chatbot.text)
            chat_events = [json.loads(line) for line in chatbot.text.splitlines()]
            self.assertEqual([event["stage"] for event in chat_events[:-1]],
                             ["context", "generating", "sources", "reviewing", "saving"])
            chat_result = chat_events[-1]["data"]
            self.assertEqual(chat_result["quality_review"]["total"], 12)
            submitted = self.client.post(f"{path}/approve", json={
                "actor": "Юрист", "text": "Правка сотрудника", "base_text": "Ответ после уточнения",
            })
            self.assertEqual(submitted.status_code, 200, submitted.text)
            self.assertTrue(submitted.json()["confirmation_required"])
            self.assertEqual(submitted.json()["quality_review"]["status"], "MANUAL_REQUIRED")
            self.assertIsNone(submitted.json()["quality_review"]["total"])
        self.assertEqual(garant.await_count, 4)
        saved = self.client.get(f"/api/appeals/{appeal_id}/draft").json()
        self.assertEqual((saved["status"], saved["edited_text"]), ("PENDING", "Правка сотрудника"))
        stale = self.client.post(f"{path}/approve", json={"actor": "Юрист", "base_text": "Ответ после уточнения"})
        self.assertEqual(stale.status_code, 409)
        stale_review = self.client.post(f"{path}/approve", json={
            "actor": "Юрист", "base_text": "Правка сотрудника",
            "base_review_run_id": chat_result["ai_payload"]["review_run_id"],
        })
        self.assertEqual(stale_review.status_code, 409)
        confirmed = self.client.post(f"{path}/approve", json={
            "actor": "Юрист", "base_text": "Правка сотрудника",
            "base_review_run_id": saved["ai_payload"]["review_run_id"],
        })
        self.assertEqual(confirmed.json()["status"], "APPROVED")
        saved_versions = s.all_rows("SELECT * FROM draft_versions WHERE draft_id=? ORDER BY created_at", (draft_id,))
        self.assertEqual([json.loads(row["assessment"])["total"] for row in saved_versions], [12, 12, None])

    def test_garant_failure_hands_first_candidate_to_human(self):
        appeal_id = self.client.post("/api/appeals", json={"text": "Проверка трубы"}).json()["id"]
        report = {"sources": [], "warnings": ["Ошибка Гаранта"], "check_failed": True}
        with patch.object(ai.gigachat, "structured", new_callable=AsyncMock,
                          side_effect=[(ai.Draft(header={}, body="Ответ", closing=None), {}), (rating(), {})]) as llm, \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=report):
            result = self.client.post(f"/api/appeals/{appeal_id}/generate-draft")
        self.assertEqual(result.status_code, 200, result.text)
        review = result.json()["quality_review"]
        self.assertEqual((review["status"], review["iteration"]), ("MANUAL_REQUIRED", 1))
        self.assertIn("Ошибка Гаранта", review["errors"])
        self.assertEqual(llm.await_count, 2)

    def test_successful_correction_stops_cycle_and_concurrent_review_cannot_overwrite_draft(self):
        appeal_id = self.client.post("/api/appeals", json={"text": "Проверка трубы"}).json()["id"]
        with patch.object(ai.gigachat, "structured", new_callable=AsyncMock, side_effect=[
            (ai.Draft(header={}, body="Неполный ответ", closing=None), {}),
            (rating(completeness=1, errors=["Пропущен вопрос"], recommendations=["Ответьте на вопрос"]), {}),
            (DraftRevision(full_text="Полный ответ", message="Вопрос закрыт"), {}),
            (rating(), {}),
        ]) as model, patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None):
            first = self.client.post(f"/api/appeals/{appeal_id}/generate-draft").json()
        self.assertEqual(model.await_count, 4)
        self.assertEqual((first["full_text"], first["quality_review"]["status"], first["quality_review"]["iteration"]),
                         ("Полный ответ", "PASSED", 2))

        draft_id = first["draft_id"]

        async def concurrent_update(schema, system, payload, *, max_tokens=None):
            if schema is DraftRevision:
                return DraftRevision(full_text="Устаревшая правка", message="Исправлено"), {}
            s.execute("UPDATE drafts SET edited_text=? WHERE id=?", ("Другая вкладка сохранила правку", draft_id))
            return rating(), {}

        with patch.object(ai.gigachat, "structured", side_effect=concurrent_update), \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None):
            rejected = self.client.put(f"/api/drafts/{draft_id}", json={
                "actor": "Юрист", "text": "Устаревшая правка", "base_text": "Полный ответ",
            })
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(s.one("SELECT edited_text FROM drafts WHERE id=?", (draft_id,))["edited_text"],
                         "Другая вкладка сохранила правку")
        self.assertEqual(s.one("SELECT COUNT(*) AS n FROM draft_versions WHERE draft_id=?", (draft_id,))["n"], 2)

    def test_word_templates_are_indexed_retrieved_and_sent_in_full(self):
        from app.services import template_index

        document = Document()
        document.sections[0].header.paragraphs[0].text = "Шапка образца"
        document.add_paragraph("Заголовок Word", style="Title")
        document.add_paragraph("Первый абзац")
        document.add_table(rows=1, cols=1).cell(0, 0).text = "Содержимое таблицы"
        document.add_paragraph("Последний абзац")
        buffer = BytesIO()
        document.save(buffer)
        content = buffer.getvalue()

        with patch.object(template_index, "embed", new_callable=AsyncMock, return_value=[0.1, 0.2]) as embed, \
             patch.object(template_index, "upsert_point", new_callable=AsyncMock) as upsert:
            failed = self.client.post("/api/templates", files={"file": ("bad.docx", b"invalid", DOCX_MEDIA_TYPE)})
            self.assertEqual(failed.status_code, 400)
            uploaded = self.client.post("/api/templates", files={"file": ("Образец.docx", content, DOCX_MEDIA_TYPE)})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        self.assertTrue(uploaded.json()["indexed"])
        self.assertEqual(uploaded.json()["name"], "Заголовок Word")
        template_id = uploaded.json()["id"]
        path = f"/api/templates/{template_id}"
        self.assertEqual(self.client.get(f"{path}/file").content, content)
        renamed = self.client.put(path, json={"name": "Новый заголовок"})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        row = self.client.get("/api/templates").json()[0]
        body = "Заголовок Word\nПервый абзац\nСодержимое таблицы\nПоследний абзац\nШапка образца"
        self.assertEqual(row["body"], body)
        self.assertFalse(row["indexed"])
        self.assertEqual(self.client.get("/api/index/status").json()["templates"]["pending"], 1)
        embed.assert_awaited_once_with(f"Заголовок Word\n\n{body}")
        upsert.assert_awaited_once_with("response_templates", template_id, [0.1, 0.2])
        with patch.object(template_index, "embed", new_callable=AsyncMock, return_value=[0.1, 0.2]) as embed, \
             patch.object(template_index, "upsert_point", new_callable=AsyncMock):
            self.assertTrue(self.client.post(f"{path}/index").json()["indexed"])
        embed.assert_awaited_once_with(f"Новый заголовок\n\n{body}")

        example = json.loads(Path("examples/legal-claim-demo.json").read_text(encoding="utf-8"))
        example["appeal"]["template_code"] = "OLD-CODE"
        self.assertEqual(self.client.post("/api/import/appeals", json=[example["appeal"]]).json()["created"], 1)
        appeal_id = self.client.get("/api/appeals").json()[0]["id"]
        templates = [{"id": template_id, "name": "Новый заголовок", "body": body}]

        async def fake_structured(schema, system, payload, *, max_tokens=None):
            self.assertEqual(payload["templates"], templates)
            if schema is ReviewerResponse:
                return rating(), {}
            return ai.Draft(header={}, body="Сформированный ответ", closing=None), {}

        with patch.object(template_index, "embed", new_callable=AsyncMock, return_value=[0.1, 0.2]), \
             patch.object(template_index, "search_points", new_callable=AsyncMock,
                          return_value=[{"id": template_id}]) as search, \
             patch.object(ai.gigachat, "structured", side_effect=fake_structured) as model, \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None):
            draft = self.client.post(f"/api/appeals/{appeal_id}/generate-draft")
        self.assertEqual(draft.status_code, 200, draft.text)
        search.assert_awaited_once_with("response_templates", [0.1, 0.2], 2, [template_id])
        self.assertEqual([call.args[0] for call in model.await_args_list], [ai.Draft, ReviewerResponse])
        self.assertNotIn("variants", draft.json())
        self.assertEqual(draft.json()["templates"], templates)
        self.assertEqual(draft.json()["full_text"], "Сформированный ответ")

        with patch.object(template_index, "delete_template_point", new_callable=AsyncMock) as delete:
            self.assertEqual(self.client.delete(path).status_code, 200)
        delete.assert_awaited_once_with(template_id)
        self.assertEqual(self.client.get(f"{path}/file").status_code, 404)
        self.assertEqual(self.client.get(f"/api/appeals/{appeal_id}/draft").json()["ai_payload"]["templates"], templates)

    def test_template_upload_survives_indexing_failure_and_can_be_retried(self):
        from app.services import template_index

        buffer = BytesIO()
        document = Document()
        document.add_paragraph("Полный текст образца")
        document.save(buffer)
        with patch.object(template_index, "embed", side_effect=RuntimeError("index offline")):
            uploaded = self.client.post("/api/templates",
                files={"file": ("example.docx", buffer.getvalue(), DOCX_MEDIA_TYPE)})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        self.assertEqual(uploaded.json()["name"], "example")
        self.assertEqual(uploaded.json()["index_error"], "index offline")
        self.assertFalse(uploaded.json()["indexed"])
        self.assertEqual(self.client.get("/api/index/status").json()["templates"]["pending"], 1)
        with patch.object(template_index, "embed", new_callable=AsyncMock, return_value=[0.1]), \
             patch.object(template_index, "upsert_point", new_callable=AsyncMock):
            report = self.client.post("/api/index/upsert").json()["templates"]
        self.assertEqual(report, {"total": 1, "indexed": 1, "errors": []})

    def test_word_template_pages_and_upload_without_indexing(self):
        from app.services import template_index

        buffer = BytesIO()
        document = Document()
        document.add_paragraph("Текст образца")
        document.save(buffer)
        ids = []
        with patch.object(template_index, "embed", new_callable=AsyncMock) as embed:
            for index in range(6):
                uploaded = self.client.post("/api/templates", data={"index_now": "false"},
                    files={"file": (f"example-{index}.docx", buffer.getvalue(), DOCX_MEDIA_TYPE)})
                self.assertEqual(uploaded.status_code, 201, uploaded.text)
                self.assertFalse(uploaded.json()["indexed"])
                self.assertIsNone(uploaded.json()["index_error"])
                ids.append(uploaded.json()["id"])
            embed.assert_not_awaited()

        first = self.client.get("/api/templates?page=1").json()
        second = self.client.get("/api/templates?page=2").json()
        self.assertEqual((first["total"], first["pages"], first["page"]), (6, 2, 1))
        self.assertEqual([item["id"] for item in first["items"]], list(reversed(ids[1:])))
        self.assertEqual([item["id"] for item in second["items"]], ids[:1])

        with patch.object(template_index, "delete_template_point", new_callable=AsyncMock):
            self.assertEqual(self.client.delete(f"/api/templates/{ids[0]}").status_code, 200)
        reloaded = self.client.get("/api/templates?page=2").json()
        self.assertEqual((reloaded["total"], reloaded["pages"], reloaded["page"]), (5, 1, 1))

    def test_import_process_review_and_versions(self):
        rows = [
            {"external_id": "A-1", "text": "Протекает труба", "applicant": {"name": "Иванов"},
             "context": {"building_info": {"address": "Дом 1"}}},
            {"external_id": "BAD", "text": ""},
        ]
        report = self.client.post("/api/import/appeals", json=rows).json()
        self.assertEqual((report["created"], len(report["errors"])), (1, 1))
        self.assertEqual(self.client.post("/api/import/appeals", json=[rows[0]]).json()["skipped"], 1)
        appeal_id = self.client.get("/api/appeals").json()[0]["id"]

        async def fake_embed(text, query=False):
            return [0.1, 0.2]

        async def fake_retrieve(vector):
            return []

        async def fake_complete(schema, system, payload, *, max_tokens=None):
            if schema is ReviewerResponse:
                return rating(), {}
            if schema is DraftRevision:
                return DraftRevision(full_text=payload["current_text"], message="Правки учтены"), {}
            return ai.Draft(header={}, subject="Ответ", body="Проект ответа", closing=None,
                            used_context_keys=["building_info"]), {"total_tokens": 20}

        with patch("app.ai.embed", fake_embed), patch("app.ai.retrieve", fake_retrieve), \
             patch.object(ai.gigachat, "structured", fake_complete), \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None):
            self.assertEqual(self.client.post(f"/api/appeals/{appeal_id}/retrieve").status_code, 200)
            self.assertEqual(self.client.get(f"/api/appeals/{appeal_id}").json()["status"], "NEW")
            response = self.client.post(f"/api/appeals/{appeal_id}/process")
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual(data["status"], "READY_FOR_REVIEW")
            self.assertEqual(data["context"][0]["data"]["address"], "Дом 1")
            draft_id = data["draft"]["id"]
            self.assertEqual(self.client.put(f"/api/drafts/{draft_id}", json={
                "actor": "Юрист", "text": "Проверенный ответ"}).status_code, 200)
            self.assertEqual(self.client.post(f"/api/drafts/{draft_id}/approve", json={
                "actor": "Юрист"}).json()["status"], "APPROVED")
            self.assertEqual(self.client.get(f"/api/appeals/{appeal_id}").json()["draft"]["edited_text"],
                             "Проверенный ответ")
            self.assertEqual(self.client.post(f"/api/drafts/{draft_id}/approve", json={
                "actor": "Юрист"}).status_code, 409)
            word = self.client.get(f"/api/drafts/{draft_id}/export-docx")
            self.assertEqual(word.status_code, 200)
            self.assertTrue(word.content.startswith(b"PK"))
            resolved = self.client.post(f"/api/appeals/{appeal_id}/mark-resolved", json={
                "actor": "Юрист", "index_now": False}).json()
            self.assertFalse(resolved["indexed"])
            self.assertEqual(resolved["status"], "RESOLVED")
            self.assertEqual(self.client.get(f"/api/appeals/{appeal_id}").json()["status"], "RESOLVED")
            self.assertEqual(self.client.get("/api/appeals").json()[0]["status"], "RESOLVED")
            repeated = self.client.post(f"/api/appeals/{appeal_id}/mark-resolved", json={
                "actor": "Юрист", "index_now": False}).json()
            self.assertEqual(repeated["case_id"], resolved["case_id"])
            self.assertEqual(s.one("SELECT COUNT(*) AS n FROM cases")["n"], 1)
            self.assertEqual(self.client.get("/api/index/status").json()["total"], 1)

    def test_resolution_persists_when_indexing_fails(self):
        self.assertEqual(self.client.post("/api/import/appeals", json=[{
            "external_id": "INDEX-FAIL", "text": "Проверка индексации",
        }]).json()["created"], 1)
        appeal_id = self.client.get("/api/appeals").json()[0]["id"]
        s.execute("INSERT INTO drafts (id,appeal_id,ai_payload,edited_text,status,reviewed_at,created_at) "
                  "VALUES (?,?,?,?,?,?,?)",
                  (s.uid(), appeal_id, "{}", "Одобренный ответ", "APPROVED", s.now(), s.now()))
        with patch("app.api.appeals.index_case", side_effect=RuntimeError("index unavailable")):
            response = self.client.post(f"/api/appeals/{appeal_id}/mark-resolved", json={
                "actor": "Юрист", "index_now": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "RESOLVED")
        self.assertFalse(response.json()["indexed"])
        self.assertIn("index unavailable", response.json()["index_error"])
        self.assertEqual(self.client.get(f"/api/appeals/{appeal_id}").json()["status"], "RESOLVED")

    def test_resolved_import_and_word_attachment(self):
        result = self.client.post("/api/import/resolved-cases", json=[
            {"external_id": "R-1", "appeal_text": "Протечка", "decision_text": "Провели осмотр"},
            {"external_id": "R-2"},
        ]).json()
        self.assertEqual(result["created"], 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(self.client.get("/api/index/status").json()["total"], 1)
        document = Document()
        document.add_paragraph("Уважаемый заявитель! Ваше обращение рассмотрено.")
        buffer = BytesIO()
        document.save(buffer)
        attached = self.client.post("/api/cases/decision-file?external_id=R-1",
            files={"file": ("answer.docx", buffer.getvalue(),
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
        self.assertEqual(attached.status_code, 200, attached.text)
        case = s.one("SELECT * FROM cases WHERE external_id=?", ("R-1",))
        self.assertIn("Уважаемый заявитель", case["decision_text"])
        downloaded = self.client.get(f"/api/cases/{case['id']}/decision-file")
        self.assertEqual(downloaded.status_code, 200)
        self.assertTrue(downloaded.content.startswith(b"PK"))
        self.client.post("/api/import/resolved-cases", json=[
            {"external_id": "R-1", "appeal_text": "Протечка", "decision_text": "Устаревший JSON"}])
        self.assertIn("Уважаемый заявитель", s.one(
            "SELECT decision_text FROM cases WHERE external_id=?", ("R-1",))["decision_text"])
        Path(case["decision_file_uri"]).unlink()

    def test_roles_restrict_mutations(self):
        object.__setattr__(settings, "admin_api_key", "admin-test")
        object.__setattr__(settings, "lawyer_api_key", "lawyer-test")
        object.__setattr__(settings, "operator_api_key", "operator-test")
        operator = {"X-API-Key": "operator-test"}
        lawyer = {"X-API-Key": "lawyer-test"}
        admin = {"X-API-Key": "admin-test"}
        self.assertEqual(self.client.get("/api/appeals", headers=operator).status_code, 200)
        document = Document()
        document.add_paragraph("Образец")
        buffer = BytesIO()
        document.save(buffer)
        files = {"file": ("example.docx", buffer.getvalue(), DOCX_MEDIA_TYPE)}
        for headers in (operator, lawyer):
            self.assertEqual(self.client.post("/api/templates", headers=headers, files=files).status_code, 403)
        self.assertEqual(self.client.post("/api/templates", headers=admin, files=files,
                                          data={"index_now": "false"}).status_code, 201)
        self.assertEqual(self.client.get("/api/audit", headers=operator).status_code, 403)
        self.assertEqual(self.client.get("/api/me", headers=lawyer).json()["role"], "LAWYER")
        self.assertEqual(self.client.put("/api/settings/gigachat", headers=operator,
            json={"auth_key": "test-authorization-key"}).status_code, 403)
        self.assertEqual(self.client.put("/api/settings/embedding", headers=operator,
            json={"api_key": "test-embedding-secret"}).status_code, 403)
        response = self.client.put("/api/settings/gigachat", headers=admin,
            json={"auth_key": "test-authorization-key"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(gigachat_key(), "test-authorization-key")
        self.assertNotIn("test-authorization-key", self.client.get(
            "/api/settings/gigachat", headers=admin).text)

    def test_browser_operator_can_work_without_access_to_admin_pages(self):
        headers = {"X-Requested-With": "DreamTeam"}
        with TestClient(app, base_url="https://testserver") as browser:
            login = "/api/auth/login"
            credentials = {"username": settings.operator_username, "password": settings.admin_password}
            self.assertEqual(browser.post(login, headers=headers, json={**credentials, "password": "wrong"}).status_code, 401)
            self.assertEqual(browser.post(login, headers=headers, json=credentials).json(), {"role": "OPERATOR"})
            self.assertEqual(browser.get("/api/me").json(), {"role": "OPERATOR"})

            self.assertEqual(browser.post("/api/appeals", json={"text": "Обращение"}).status_code, 403)
            created = browser.post("/api/appeals", headers=headers, json={"text": "Обращение"})
            self.assertEqual(created.status_code, 201)
            appeal_url = f"/api/appeals/{created.json()['id']}"
            self.assertEqual(browser.get(appeal_url).json()["audit"], [])
            self.assertEqual(browser.post(f"{appeal_url}/mark-resolved", headers=headers, json={"actor": "operator"}).status_code, 403)
            self.assertEqual(browser.post("/api/drafts/example/approve", headers=headers, json={"actor": "operator"}).status_code, 403)
            self.assertEqual(browser.get("/api/audit").status_code, 403)
            self.assertEqual(browser.get("/api/settings/garant").status_code, 403)
            self.assertEqual(browser.put("/api/settings/garant", headers=headers, json={"enabled": False}).status_code, 403)

            self.assertEqual(browser.post("/api/auth/logout", headers=headers).status_code, 200)
            self.assertEqual(browser.get("/api/me").status_code, 401)
            admin = browser.post(login, headers=headers, json={**credentials, "username": settings.admin_username})
            self.assertEqual(admin.json(), {"role": "ADMIN"})
            self.assertEqual(browser.get("/api/audit").status_code, 200)
            self.assertEqual(browser.get("/api/settings/garant").status_code, 200)
            self.assertEqual(browser.get(appeal_url).json()["audit"][0]["action"], "appeal_created")

    def test_example_new_appeals_is_importable(self):
        examples = json.loads(Path("examples/new-appeals.json").read_text(encoding="utf-8"))
        self.assertEqual(len(examples), 2)
        self.assertEqual(self.client.post("/api/import/appeals", json=examples).json()["created"], 2)
        self.assertIn("DreamTeam", Path("frontend/app/layout.tsx").read_text(encoding="utf-8"))


class DraftProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage_is_available_before_generation_finishes(self):
        ready = asyncio.Event()

        async def work(progress):
            progress("generating", 1)
            await ready.wait()
            return {"full_text": "Ответ"}

        request = Request({"type": "http", "headers": [(b"accept", b"application/x-ndjson")]})
        response = await draft_response(request, work)
        events = response.body_iterator
        try:
            self.assertEqual(json.loads(await asyncio.wait_for(anext(events), timeout=2)), {
                "type": "progress", "stage": "generating", "iteration": 1, "max_iterations": 2,
            })
            ready.set()
            self.assertEqual(json.loads(await asyncio.wait_for(anext(events), timeout=2)), {
                "type": "result", "data": {"full_text": "Ответ"},
            })
        finally:
            await events.aclose()


if __name__ == "__main__":
    unittest.main()

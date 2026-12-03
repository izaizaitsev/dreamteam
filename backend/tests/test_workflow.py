"""End-to-end workflow with local AI adapters replaced by deterministic fakes."""
import unittest
import json
import ssl
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch
import httpx
from docx import Document

from fastapi.testclient import TestClient
from app import ai
from app.main import app
from app.core.settings import settings
from app.integrations.credentials import gigachat_key
from app.services.template_documents import DOCX_MEDIA_TYPE
from app.repositories import database as s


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

        async def fail_search(_appeal_id):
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
                          return_value=(ai.Draft(header={}, body="Ответ", closing=None), {})) as model, \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None):
            generated = self.client.post(f"{path}/generate-draft", json={"instruction": f" {instruction} "})
        self.assertEqual(generated.status_code, 200, generated.text)
        model_payload = model.await_args.args[2]
        self.assertEqual(model_payload["user_instruction"], instruction)
        self.assertEqual(model_payload["appeal"]["text"], "Описание обращения")
        saved = self.client.get(path).json()
        self.assertEqual(saved["text"], "Описание обращения")
        self.assertEqual(saved["draft"]["edited_text"], "Ответ")
        self.assertEqual(saved["draft"]["ai_payload"]["generation_instruction"], instruction)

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

        async def fake_structured(schema, system, payload):
            self.assertEqual(payload["templates"], templates)
            return ai.Draft(header={}, body="Сформированный ответ", closing=None), {}

        with patch.object(template_index, "embed", new_callable=AsyncMock, return_value=[0.1, 0.2]), \
             patch.object(template_index, "search_points", new_callable=AsyncMock,
                          return_value=[{"id": template_id}]) as search, \
             patch.object(ai.gigachat, "structured", side_effect=fake_structured) as model, \
             patch("app.services.legal_research.collect", new_callable=AsyncMock, return_value=None):
            draft = self.client.post(f"/api/appeals/{appeal_id}/generate-draft")
        self.assertEqual(draft.status_code, 200, draft.text)
        search.assert_awaited_once_with("response_templates", [0.1, 0.2], 2, [template_id])
        model.assert_awaited_once()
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

        async def fake_complete(schema, system, payload):
            return ai.Draft(header={}, subject="Ответ", body="Проект ответа", closing=None,
                            used_context_keys=["building_info"]), {"total_tokens": 20}

        with patch("app.ai.embed", fake_embed), patch("app.ai.retrieve", fake_retrieve), \
             patch.object(ai.gigachat, "structured", fake_complete):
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


if __name__ == "__main__":
    unittest.main()

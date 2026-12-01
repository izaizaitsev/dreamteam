"use client";

import { useCallback, useEffect, useState } from "react";
import { download, post, put, request } from "@/lib/api";
import type { TemplateRow } from "@/lib/types";
import { Badge, EmptyState, Icon } from "./ui";

type UploadResult = { filename: string; message: string };
type UploadReport = { total: number; results: UploadResult[] };
type TemplatePage = { items: TemplateRow[]; total: number; page: number; pages: number };

export function TemplatesView({ onNotice }: { onNotice: (text: string, error?: boolean) => void }) {
  const [library, setLibrary] = useState<TemplatePage>({ items: [], total: 0, page: 1, pages: 1 });
  const [busy, setBusy] = useState(true);
  const [editing, setEditing] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [selectedCount, setSelectedCount] = useState(0);
  const [indexNow, setIndexNow] = useState(true);
  const [uploadReport, setUploadReport] = useState<UploadReport | null>(null);
  const load = useCallback(async (page: number, signal?: AbortSignal) => {
    setLibrary(await request<TemplatePage>(`/api/templates?page=${page}`, { signal }));
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void load(1, signal)
      .catch(error => { if (!signal.aborted) onNotice(error.message, true); })
      .finally(() => { if (!signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [load, onNotice]);

  async function run(action?: () => Promise<void>, page = library.page) {
    setBusy(true);
    try {
      await action?.();
      await load(page);
    } catch (error) {
      onNotice((error as Error).message, true);
      if (action) await load(page).catch(() => undefined);
    } finally {
      setBusy(false);
    }
  }

  function upload(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    const files = fields.getAll("file") as File[];
    const customName = String(fields.get("name") ?? "").trim();
    void run(async () => {
      setUploadReport({ total: files.length, results: [] });
      for (const file of files) {
        const body = new FormData();
        body.append("file", file);
        body.append("index_now", String(indexNow));
        if (files.length === 1 && customName) body.append("name", customName);
        let result: UploadResult;
        try {
          const uploaded = await request<{ indexed: boolean; index_error: string | null }>(
            "/api/templates", { method: "POST", body });
          result = {
            filename: file.name,
            message: uploaded.index_error
              ? `Файл сохранён. Ошибка индексации — ${uploaded.index_error}`
              : uploaded.indexed ? "В индексе" : "Файл сохранён, ожидает индексации",
          };
        } catch (error) {
          result = { filename: file.name, message: `Ошибка загрузки — ${(error as Error).message}` };
        }
        setUploadReport(report => report && { ...report, results: [...report.results, result] });
      }
      form.reset();
      setSelectedCount(0);
    }, 1);
  }

  function navigate(page: number) {
    setEditing(null);
    void run(undefined, page);
  }

  return <>
    <div className="page-heading"><div><h1>Шаблоны</h1><p>Образцы ответов для семантического поиска и подготовки черновиков.</p></div></div>
    <div className="workspace-grid">
      <section className="panel form-panel">
        <h2>Загрузить шаблоны</h2>
        <form className="form-stack" onSubmit={upload}>
          <div className="field-group">
            <label htmlFor="template-file">Word-документы (.docx, до 10 МБ каждый)</label>
            <input id="template-file" name="file" type="file" accept=".docx" multiple required disabled={busy}
              onChange={event => setSelectedCount(event.target.files?.length ?? 0)}/>
          </div>
          {selectedCount === 1 && <div className="field-group">
            <label htmlFor="template-name">Название (необязательно)</label>
            <input id="template-name" name="name" maxLength={255} disabled={busy}/>
          </div>}
          <label className="checkbox-line">
            <input type="checkbox" checked={indexNow} disabled={busy} onChange={event => setIndexNow(event.target.checked)}/>
            Сразу индексировать
          </label>
          <button className="button button-primary" disabled={busy || selectedCount === 0}><Icon name="upload"/>Загрузить</button>
        </form>
        {uploadReport && <>
          <p role="status">Обработано {uploadReport.results.length} из {uploadReport.total}</p>
          <ul>{uploadReport.results.map((result, index) => <li key={index}>
            <strong>{result.filename}</strong> — {result.message}
          </li>)}</ul>
        </>}
      </section>
      <section className="panel library-panel">
        <div className="panel-heading"><h2>Загруженные шаблоны</h2><span className="count-label">{library.total}</span></div>
        {library.items.map(row => {
          const path = `/api/templates/${encodeURIComponent(row.id)}`;
          return <div className="template-card" key={row.id}>
            <div><strong>{row.name}</strong><Badge tone={row.indexed ? "green" : "amber"}>{row.indexed ? "В индексе" : "Ожидает индексации"}</Badge></div>
            <p>{row.filename}</p>
            <details className="disclosure"><summary>Посмотреть текст</summary><pre>{row.body}</pre></details>
            <div>
              <button className="text-button" disabled={busy} onClick={() => void download(`${path}/file`, row.filename).catch(error => onNotice(error.message, true))}>Скачать Word</button>
              {!row.indexed && <button className="text-button" disabled={busy} onClick={() => void run(async () => {
                await post(`${path}/index`);
                onNotice("Шаблон добавлен в индекс");
              })}>Индексировать</button>}
              <button className="text-button" disabled={busy} onClick={() => { setEditing(row.id); setName(row.name); }}>Переименовать</button>
              <button className="text-button" disabled={busy} onClick={() => {
                if (window.confirm(`Удалить шаблон «${row.name}»?`)) void run(async () => {
                  await request(path, { method: "DELETE" });
                  if (editing === row.id) setEditing(null);
                  onNotice("Шаблон удалён");
                });
              }}>Удалить</button>
            </div>
            {editing === row.id && <form className="form-stack" onSubmit={event => {
              event.preventDefault();
              void run(async () => {
                await put(path, { name });
                setEditing(null);
                onNotice(row.indexed && name.trim() !== row.name
                  ? "Название сохранено. Проиндексируйте шаблон повторно."
                  : "Название сохранено");
              });
            }}>
              <label htmlFor="rename-template">Новое название</label>
              <input id="rename-template" value={name} onChange={event => setName(event.target.value)} required maxLength={255}/>
              <button className="button button-primary" disabled={busy || !name.trim()}>Сохранить</button>
              <button className="button button-secondary" type="button" disabled={busy} onClick={() => setEditing(null)}>Отмена</button>
            </form>}
          </div>;
        })}
        {!busy && !library.total && <EmptyState icon="layers" title="Шаблонов пока нет" text="Загрузите первый образец ответа в формате Word."/>}
        {library.pages > 1 && <nav className="panel-heading" aria-label="Страницы шаблонов">
          <button className="button button-secondary" disabled={busy || library.page === 1} onClick={() => navigate(library.page - 1)}>Назад</button>
          <span aria-live="polite">Страница {library.page} из {library.pages}</span>
          <button className="button button-secondary" disabled={busy || library.page === library.pages} onClick={() => navigate(library.page + 1)}>Далее</button>
        </nav>}
      </section>
    </div>
  </>;
}

"use client";

import { useCallback, useEffect, useState } from "react";
import { download, post, put, request } from "@/lib/api";
import type { TemplateRow } from "@/lib/types";
import { Badge, EmptyState, Icon } from "./ui";

export function TemplatesView({ onNotice }: { onNotice: (text: string, error?: boolean) => void }) {
  const [rows, setRows] = useState<TemplateRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [name, setName] = useState("");
  const load = useCallback(async () => setRows(await request<TemplateRow[]>("/api/templates")), []);
  useEffect(() => { void load().catch(error => onNotice(error.message, true)); }, [load, onNotice]);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
      await load();
    } catch (error) {
      onNotice((error as Error).message, true);
      await load().catch(() => undefined);
    } finally {
      setBusy(false);
    }
  }

  function upload(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const body = new FormData(form);
    const filename = (body.get("file") as File).name;
    if (!String(body.get("name")).trim()) body.set("name", filename.replace(/\.docx$/i, ""));
    body.set("index_now", String(body.has("index_now")));
    void run(async () => {
      const result = await request<{ index_error: string | null }>("/api/templates", { method: "POST", body });
      form.reset();
      if (result.index_error) onNotice(`Шаблон сохранён. Ошибка индексации — ${result.index_error}`, true);
      else onNotice("Шаблон загружен");
    });
  }

  return <>
    <div className="page-heading"><div><h1>Шаблоны</h1><p>Образцы ответов для семантического поиска и подготовки черновиков.</p></div></div>
    <div className="workspace-grid">
      <section className="panel form-panel">
        <h2>Загрузить шаблон</h2>
        <form className="form-stack" onSubmit={upload}>
          <div className="field-group">
            <label htmlFor="template-file">Word-документ (.docx, до 10 МБ)</label>
            <input id="template-file" name="file" type="file" accept=".docx" required/>
          </div>
          <div className="field-group">
            <label htmlFor="template-name">Название (необязательно)</label>
            <input id="template-name" name="name" maxLength={255}/>
          </div>
          <label className="checkbox-line"><input type="checkbox" name="index_now" defaultChecked/>Сразу индексировать</label>
          <button className="button button-primary" disabled={busy}><Icon name="upload"/>Загрузить</button>
        </form>
      </section>
      <section className="panel library-panel">
        <div className="panel-heading"><h2>Загруженные шаблоны</h2><span className="count-label">{rows.length}</span></div>
        {rows.map(row => {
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
                onNotice("Название сохранено");
              });
            }}>
              <label htmlFor="rename-template">Новое название</label>
              <input id="rename-template" value={name} onChange={event => setName(event.target.value)} required maxLength={255}/>
              <button className="button button-primary" disabled={busy || !name.trim()}>Сохранить</button>
              <button className="button button-secondary" type="button" disabled={busy} onClick={() => setEditing(null)}>Отмена</button>
            </form>}
          </div>;
        })}
        {!rows.length && <EmptyState icon="layers" title="Шаблонов пока нет" text="Загрузите первый образец ответа в формате Word."/>}
      </section>
    </div>
  </>;
}

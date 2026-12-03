"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { download, draftRequest, post, request } from "@/lib/api";
import type { AppealDetail, AppealRow, Draft, DraftPayload, DraftProgress as Progress } from "@/lib/types";
import { Badge, EmptyState, formatDate, Icon, statusTone } from "./ui";
import DraftChat from "./DraftChat";
import { DraftProgress } from "./DraftProgress";
import { DraftQuality } from "./DraftQuality";

type Props = { selected: string | null; onSelect: (id: string | null) => void; canReview: boolean; onNotice: (text: string, error?: boolean) => void };

export function Appeals(props: Props) {
  return props.selected ? <AppealCard {...props} id={props.selected}/> : <AppealList {...props}/>;
}

function AppealList({ onSelect, onNotice }: Props) {
  const [rows, setRows] = useState<AppealRow[]>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [showCreate, setShowCreate] = useState(false);
  const [creating, setCreating] = useState(false);
  const load = useCallback(async (query = "") => {
    setLoading(true);
    try { setRows(await request<AppealRow[]>(`/api/appeals${query ? `?q=${encodeURIComponent(query)}` : ""}`)); }
    catch (error) { onNotice((error as Error).message, true); }
    finally { setLoading(false); }
  }, [onNotice]);
  useEffect(() => { void load(); }, [load]);

  async function createAppeal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = String(form.get("text") ?? "").trim();
    if (!text) {
      onNotice("Введите текст обращения", true);
      return;
    }
    setCreating(true);
    try {
      const appeal = await post<{ id: string }>("/api/appeals", {
        text,
        title: String(form.get("title") ?? "").trim() || null,
        applicant_name: String(form.get("applicant_name") ?? "").trim() || null,
      });
      onNotice("Обращение создано");
      onSelect(appeal.id);
    } catch (error) {
      onNotice((error as Error).message, true);
    } finally {
      setCreating(false);
    }
  }
  const pending = rows.filter(row => row.status === "NEW").length;
  const review = rows.filter(row => ["READY_FOR_REVIEW", "CONTEXT_REQUIRED", "APPROVED"].includes(row.status)).length;

  return <>
    <div className="page-heading">
      <div><div className="eyebrow">ОБРАБОТКА ОБРАЩЕНИЙ</div><h1>Очередь обращений</h1></div>
      <div className="appeal-list-actions">
        <button className="button button-quiet" onClick={() => void load(search)}><Icon name="refresh"/>Обновить</button>
        {!showCreate && <button className="button button-primary" onClick={() => setShowCreate(true)}><Icon name="plus"/>Создать обращение</button>}
      </div>
    </div>
    {showCreate && <section className="panel form-panel appeal-create-panel">
      <h2>Новое обращение</h2>
      <form className="form-stack" onSubmit={event => void createAppeal(event)}>
        <div className="field-group">
          <label htmlFor="manual-appeal-title">Тема (необязательно)</label>
          <input id="manual-appeal-title" name="title" disabled={creating}/>
        </div>
        <div className="field-group">
          <label htmlFor="manual-appeal-applicant">Заявитель (необязательно)</label>
          <input id="manual-appeal-applicant" name="applicant_name" disabled={creating}/>
        </div>
        <div className="field-group">
          <label htmlFor="manual-appeal-text">Текст обращения</label>
          <textarea id="manual-appeal-text" name="text" rows={6} required disabled={creating}/>
        </div>
        <div className="appeal-list-actions">
          <button className="button button-primary" type="submit" disabled={creating}>{creating ? "Создаём…" : "Создать"}</button>
          <button className="button button-secondary" type="button" disabled={creating} onClick={() => setShowCreate(false)}>Отмена</button>
        </div>
      </form>
    </section>}
    <div className="metric-grid"><div className="metric-card"><span className="metric-icon metric-blue"><Icon name="inbox"/></span><div><span>Всего обращений</span><strong>{rows.length}</strong><small>в текущей выборке</small></div></div><div className="metric-card"><span className="metric-icon metric-amber"><Icon name="clock"/></span><div><span>Новые</span><strong>{pending}</strong><small>ожидают обработки</small></div></div><div className="metric-card"><span className="metric-icon metric-green"><Icon name="shield"/></span><div><span>На проверке</span><strong>{review}</strong><small>требуют внимания</small></div></div></div>
    <section className="panel list-panel"><div className="panel-heading"><div><h2>Все обращения</h2></div><span className="count-label">{rows.length} записей</span></div><form className="toolbar" onSubmit={event => { event.preventDefault(); void load(search); }}><div className="search-field"><Icon name="search" size={18}/><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Найти по номеру, теме или тексту" aria-label="Поиск обращений"/></div><button className="button button-secondary" type="submit">Найти</button></form>
      <div className="table-wrap"><table className="data-table"><thead><tr><th>ОБРАЩЕНИЕ</th><th>ИСТОЧНИК</th><th>ЗАЯВИТЕЛЬ</th><th>СРОК</th><th>СТАТУС</th><th></th></tr></thead><tbody>{rows.map(row => <tr key={row.id} onClick={() => onSelect(row.id)} tabIndex={0} onKeyDown={event => { if (event.key === "Enter") onSelect(row.id); }}><td><div className="table-primary">{row.external_id}</div><div className="table-secondary truncate">{row.title || row.text.slice(0, 100)}</div></td><td>{row.source || "—"}</td><td>{row.applicant_name || "—"}</td><td>{formatDate(row.due_at)}</td><td><Badge tone={statusTone(row.status)}>{row.status}</Badge></td><td><Icon name="chevron" size={16}/></td></tr>)}</tbody></table></div>
      {!loading && rows.length === 0 && <EmptyState title="Обращений пока нет" text="Создайте обращение вручную или загрузите JSON в разделе «Импорт данных»."/>}
      {loading && <div className="loading-line">Загружаем обращения…</div>}
    </section>
  </>;
}

function draftPayload(draft?: Draft | null): DraftPayload | null {
  if (!draft) return null;
  return typeof draft.ai_payload === "string" ? JSON.parse(draft.ai_payload) : draft.ai_payload;
}

function AppealCard({ id, onSelect, canReview, onNotice }: Props & { id: string }) {
  const [item, setItem] = useState<AppealDetail | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [actor, setActor] = useState("");
  const [editedText, setEditedText] = useState("");
  const [instruction, setInstruction] = useState("");
  const [decisionUri, setDecisionUri] = useState("");
  const [indexResolved, setIndexResolved] = useState(false);
  const load = useCallback(async (initial = false) => {
    const data = await request<AppealDetail>(`/api/appeals/${id}`);
    setItem(data);
    setEditedText(data.draft?.edited_text || "");
    setDecisionUri(data.draft?.document_uri || "");
    if (initial) setInstruction(draftPayload(data.draft)?.generation_instruction ?? "");
  }, [id]);
  useEffect(() => {
    setActor(sessionStorage.getItem("actor") || "");
    load(true).catch(error => onNotice(error.message, true));
  }, [load, onNotice]);
  async function run(label: string, task: () => Promise<unknown>, refresh = true) {
    setBusy(label);
    setProgress(null);
    try { await task(); if (refresh) await load(); onNotice(`${label}: готово`); }
    catch (error) { onNotice((error as Error).message, true); }
    finally { setBusy(null); setProgress(null); }
  }
  function reviewer() {
    const value = actor.trim();
    if (!value) throw new Error("Введите имя проверяющего");
    sessionStorage.setItem("actor", value);
    return value;
  }
  async function markResolved() {
    setBusy("Сохранение кейса");
    try {
      const result = await post<{ status: string; index_error?: string }>(
        `/api/appeals/${id}/mark-resolved`,
        { actor: reviewer(), decision_file_uri: decisionUri || null, index_now: indexResolved },
      );
      if (result.status !== "RESOLVED") throw new Error("Сервер не подтвердил статус решённого обращения");
      await load();
      onNotice(result.index_error
        ? `Обращение решено, но индексация не выполнена: ${result.index_error}`
        : "Обращение отмечено решённым", !!result.index_error);
    } catch (error) { onNotice((error as Error).message, true); }
    finally { setBusy(null); }
  }
  if (!item) return <div className="loading-page">Загружаем карточку обращения…</div>;
  const draft = item.draft;
  const payload = draftPayload(draft);
  const canEdit = draft?.status === "PENDING";
  const canRun = item.status !== "RESOLVED";
  const dirty = !!draft && editedText !== draft.edited_text;
  const checkingDraft = busy === "Проверка правок" || busy === "Исправление черновика" || busy === "Создание черновика";

  return <>
    <button className="back-link" onClick={() => onSelect(null)}><Icon name="arrow" size={17}/>К очереди обращений</button>
    <div className="page-heading detail-heading">
      <div>
        <div className="eyebrow">КАРТОЧКА ОБРАЩЕНИЯ · {item.external_id}</div>
        <h1>{item.title || item.external_id}</h1>
        <div className="heading-meta">
          <Badge tone={statusTone(item.status)}>{item.status}</Badge>
          <span>{item.source}</span>
          <span>Получено: {formatDate(item.received_at)}</span>
        </div>
      </div>
    </div>
    {item.error && <div className="alert alert-red">{item.error}</div>}
    <div className="appeal-detail">
      <div className={canRun ? "appeal-compose-grid" : undefined}>
        <section className="panel">
          <div className="panel-heading">
            <h2>Исходное обращение</h2><span className="panel-icon"><Icon name="file"/></span>
          </div>
          <div className="metadata-grid">
            <div><span>Заявитель</span><strong>{item.applicant_name || "—"}</strong></div>
            <div><span>Дом</span><strong>{item.building_id || "—"}</strong></div>
            <div><span>Срок ответа</span><strong>{formatDate(item.due_at)}</strong></div>
          </div>
          <div className="document-text">{item.text}</div>
        </section>
        {canRun && <section className="panel form-panel">
          <div className="panel-heading">
            <h2>Подготовка ответа</h2><span className="panel-icon"><Icon name="spark"/></span>
          </div>
          <form className="form-stack" onSubmit={event => {
            event.preventDefault();
            void run("Создание черновика", () => draftRequest(
              `/api/appeals/${id}/generate-draft`, "POST", { instruction }, setProgress));
          }}>
            <div className="field-group">
              <label htmlFor="generation-instruction">Инструкция к ответу (необязательно)</label>
              <textarea id="generation-instruction" rows={5} maxLength={4000} disabled={!!busy}
                value={instruction} onChange={event => setInstruction(event.target.value)}
                placeholder="Например, ответь в трёх абзацах и отдельно объясни порядок обращения в диспетчерскую"/>
            </div>
            <button className="button button-primary" type="submit" disabled={!!busy}>
              <Icon name="spark"/>{busy === "Создание черновика" ? "Генерация и проверка…" : "Создать черновик"}
            </button>
            {busy === "Создание черновика" && <DraftProgress progress={progress}/>}
          </form>
        </section>}
      </div>
      <section className="panel">
        <div className="panel-heading">
          <h2>Черновик ответа</h2>
          {draft && <Badge tone={statusTone(draft.status)}>{draft.status}</Badge>}
        </div>
        {draft && payload ? <>
          {payload.instruction_warning && <div className="alert alert-amber">{payload.instruction_warning}</div>}
          {payload.template_code && <div className="template-note">
            <Icon name="layers" size={16}/>Заполнен шаблон {payload.template_code} · версия {payload.template_version}
          </div>}
          <DraftChat key={draft.id} draftId={draft.id} text={editedText} savedText={draft.edited_text}
            reviewRunId={payload.review_run_id} messages={draft.chat || []} editable={canEdit && canRun}
            busy={!!busy} progress={busy === "Создание черновика" ? null : progress}
            onTextChange={setEditedText} onProgress={setProgress}
            onBusy={value => { setProgress(null); setBusy(value ? "Исправление черновика" : null); }}
            onUpdated={result => {
              setEditedText(result.edited_text);
              setItem({ ...item, status: "READY_FOR_REVIEW", error: null,
                draft: { ...draft, edited_text: result.edited_text, chat: result.chat, ai_payload: result.ai_payload } });
            }} onNotice={onNotice}
            actions={canEdit && <>
              {canReview && dirty && <p className="muted">Сохраните изменения и проверьте результат перед согласованием.</p>}
              <div className="review-controls">
                <input value={actor} onChange={event => setActor(event.target.value)}
                  placeholder="Имя проверяющего" aria-label="Имя проверяющего"/>
                <button className="button button-secondary" disabled={!!busy || !dirty || !editedText.trim()}
                  onClick={() => void run("Проверка правок", () => draftRequest(`/api/drafts/${draft.id}`, "PUT", {
                    actor: reviewer(), text: editedText, base_text: draft.edited_text,
                    base_review_run_id: payload.review_run_id,
                  }, setProgress))}>Сохранить и проверить</button>
                {canReview && <>
                  <button className="button button-primary" disabled={!!busy || dirty}
                    onClick={() => void run("Одобрение", () => post(`/api/drafts/${draft.id}/approve`, {
                      actor: reviewer(), base_text: draft.edited_text, base_review_run_id: payload.review_run_id,
                    }))}>Одобрить</button>
                  <button className="button button-danger" disabled={!!busy || dirty}
                    onClick={() => void run("Отклонение", () => post(`/api/drafts/${draft.id}/reject`, {
                      actor: reviewer(), base_text: draft.edited_text, base_review_run_id: payload.review_run_id,
                    }))}>Отклонить</button>
                </>}
              </div>
            </>}/>
          {!checkingDraft && <DraftQuality review={payload.quality_review} dirty={dirty}
            hideGarant={payload.garant_report === null}/>}
          {draft.status === "APPROVED" && <div className="resolved-box">
            <div><strong>{canRun ? "Ответ одобрен" : "Обращение решено"}</strong>
              <p>{!canRun ? "Ответ сохранён в базе решённых кейсов." :
                canReview ? "Экспортируйте Word-файл и сохраните обращение как решённый кейс." :
                  "Готовый ответ доступен для скачивания."}</p>
            </div>
            <button className="button button-secondary" disabled={!!busy}
              onClick={() => void run("Экспорт Word", () => download(
                `/api/drafts/${draft.id}/export-docx`, `response-${draft.id}.docx`))}>
              <Icon name="download"/>Скачать Word
            </button>
            {canReview && canRun && <div className="resolved-controls">
              <input value={actor} onChange={event => setActor(event.target.value)}
                placeholder="Имя проверяющего" aria-label="Имя проверяющего"/>
              <input value={decisionUri} onChange={event => setDecisionUri(event.target.value)}
                placeholder="Путь к итоговому документу (необязательно)"/>
              <label className="checkbox-line">
                <input type="checkbox" checked={indexResolved}
                  onChange={event => setIndexResolved(event.target.checked)}/>Сразу индексировать
              </label>
              <button className="button button-primary" disabled={!!busy} onClick={() => void markResolved()}>
                Отметить решённым
              </button>
            </div>}
          </div>}
        </> : <EmptyState icon="file" title="Черновика пока нет"/>}
      </section>
    </div>
  </>;
}

"use client";

import { useCallback, useEffect, useState } from "react";
import { download, post, put, request } from "@/lib/api";
import { contextData, contextSource, contextStatus, fieldLabel } from "@/lib/appeal-labels";
import type { AppealDetail, AppealRow, DraftPayload, Role } from "@/lib/types";
import { Badge, EmptyState, formatDate, Icon, statusTone } from "./ui";
import DraftChat from "./DraftChat";
import GarantText from "./GarantText";

type Props = { selected: string | null; onSelect: (id: string | null) => void; role: Role; onNotice: (text: string, error?: boolean) => void };

export function Appeals(props: Props) {
  return props.selected ? <AppealCard {...props} id={props.selected}/> : <AppealList {...props}/>;
}

function AppealList({ onSelect, onNotice }: Props) {
  const [rows, setRows] = useState<AppealRow[]>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const load = useCallback(async (query = "") => {
    setLoading(true);
    try { setRows(await request<AppealRow[]>(`/api/appeals${query ? `?q=${encodeURIComponent(query)}` : ""}`)); }
    catch (error) { onNotice((error as Error).message, true); }
    finally { setLoading(false); }
  }, [onNotice]);
  useEffect(() => { void load(); }, [load]);
  const pending = rows.filter(row => row.status === "NEW").length;
  const review = rows.filter(row => ["READY_FOR_REVIEW", "CONTEXT_REQUIRED", "APPROVED"].includes(row.status)).length;

  return <>
    <div className="page-heading"><div><div className="eyebrow">ОБРАБОТКА ОБРАЩЕНИЙ</div><h1>Очередь обращений</h1><p>Проверяйте новые обращения и ведите их до окончательного решения.</p></div><button className="button button-quiet" onClick={() => void load(search)}><Icon name="refresh"/>Обновить</button></div>
    <div className="metric-grid"><div className="metric-card"><span className="metric-icon metric-blue"><Icon name="inbox"/></span><div><span>Всего обращений</span><strong>{rows.length}</strong><small>в текущей выборке</small></div></div><div className="metric-card"><span className="metric-icon metric-amber"><Icon name="clock"/></span><div><span>Новые</span><strong>{pending}</strong><small>ожидают обработки</small></div></div><div className="metric-card"><span className="metric-icon metric-green"><Icon name="shield"/></span><div><span>На проверке</span><strong>{review}</strong><small>требуют внимания</small></div></div></div>
    <section className="panel list-panel"><div className="panel-heading"><div><h2>Все обращения</h2><p>История и текущий статус входящих запросов</p></div><span className="count-label">{rows.length} записей</span></div><form className="toolbar" onSubmit={event => { event.preventDefault(); void load(search); }}><div className="search-field"><Icon name="search" size={18}/><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Найти по номеру, теме или тексту" aria-label="Поиск обращений"/></div><button className="button button-secondary" type="submit">Найти</button></form>
      <div className="table-wrap"><table className="data-table"><thead><tr><th>ОБРАЩЕНИЕ</th><th>ИСТОЧНИК</th><th>ЗАЯВИТЕЛЬ</th><th>СРОК</th><th>СТАТУС</th><th></th></tr></thead><tbody>{rows.map(row => <tr key={row.id} onClick={() => onSelect(row.id)} tabIndex={0} onKeyDown={event => { if (event.key === "Enter") onSelect(row.id); }}><td><div className="table-primary">{row.external_id}</div><div className="table-secondary truncate">{row.title || row.text.slice(0, 100)}</div></td><td>{row.source || "—"}</td><td>{row.applicant_name || "—"}</td><td>{formatDate(row.due_at)}</td><td><Badge tone={statusTone(row.status)}>{row.status}</Badge></td><td><Icon name="chevron" size={16}/></td></tr>)}</tbody></table></div>
      {!loading && rows.length === 0 && <EmptyState title="Обращений пока нет" text="Загрузите JSON-файл в разделе «Импорт данных»."/>}
      {loading && <div className="loading-line">Загружаем обращения…</div>}
    </section>
  </>;
}

function CollectedContext({ entries }: { entries: AppealDetail["context"] }) {
  const available = entries.filter(entry => entry.status === "available" && entry.data != null);
  if (!available.length) return null;
  return <details className="disclosure">
    <summary>Данные для черновика ({available.length})</summary>
    {available.map((entry, i) => <div className="context-item" key={`${entry.key}-${i}`}>
      <div><strong>{fieldLabel(entry.key)}</strong><Badge tone={entry.status === "available" ? "green" : "amber"}>{contextStatus(entry.status)}</Badge></div>
      <small>{contextSource(entry.source)}</small><pre>{contextData(entry.data)}</pre>

    </div>)}
  </details>;
}

function AppealCard({ id, onSelect, role, onNotice }: Props & { id: string }) {
  const [item, setItem] = useState<AppealDetail | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [actor, setActor] = useState("");
  const [editedText, setEditedText] = useState("");
  const [decisionUri, setDecisionUri] = useState("");
  const [indexResolved, setIndexResolved] = useState(false);
  const load = useCallback(async () => {
    const data = await request<AppealDetail>(`/api/appeals/${id}`);
    setItem(data);
    setEditedText(data.draft?.edited_text || "");
    setDecisionUri(data.draft?.document_uri || "");
  }, [id]);
  useEffect(() => {
    setActor(sessionStorage.getItem("actor") || "");
    load().catch(error => onNotice(error.message, true));
  }, [load, onNotice]);
  async function run(label: string, task: () => Promise<unknown>, refresh = true) {
    setBusy(label);
    try { await task(); if (refresh) await load(); onNotice(`${label}: готово`); }
    catch (error) { onNotice((error as Error).message, true); }
    finally { setBusy(null); }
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
  const payload: DraftPayload | null = draft ? (typeof draft.ai_payload === "string" ? JSON.parse(draft.ai_payload) : draft.ai_payload) : null;
  const canEdit = draft?.status === "PENDING" && role !== "OPERATOR";
  const canRun = role !== "OPERATOR" && item.status !== "RESOLVED";
  const stageButtons: { title: string; path: string }[] = [
    { title: "Поиск похожих", path: "retrieve" },
    { title: "Создать черновик", path: "generate-draft" },
  ];

  return <>
    <button className="back-link" onClick={() => onSelect(null)}><Icon name="arrow" size={17}/>К очереди обращений</button>
    <div className="page-heading detail-heading"><div><div className="eyebrow">КАРТОЧКА ОБРАЩЕНИЯ · {item.external_id}</div><h1>{item.title || item.external_id}</h1><div className="heading-meta"><Badge tone={statusTone(item.status)}>{item.status}</Badge><span>{item.source}</span><span>Получено: {formatDate(item.received_at)}</span></div></div>{canRun && <button className="button button-primary" disabled={!!busy} onClick={() => void run("AI-анализ", () => post(`/api/appeals/${id}/process`))}><Icon name="spark"/>{busy === "AI-анализ" ? "Выполняется…" : "Запустить AI-анализ"}</button>}</div>
    {canRun && <div className="stage-bar"><span>ОТДЕЛЬНЫЕ ЭТАПЫ</span>{stageButtons.map(stage => <button key={stage.path} disabled={!!busy} onClick={() => void run(stage.title, () => post(`/api/appeals/${id}/${stage.path}`))}>{stage.title}<Icon name="chevron" size={14}/></button>)}</div>}
    {item.error && <div className="alert alert-red">{item.error}</div>}
    <div className="detail-grid"><div className="detail-main">
      <section className="panel"><div className="panel-heading"><div><div className="section-kicker">01 / ИСХОДНЫЕ ДАННЫЕ</div><h2>Обращение</h2></div><span className="panel-icon"><Icon name="file"/></span></div><div className="metadata-grid"><div><span>Заявитель</span><strong>{item.applicant_name || "—"}</strong></div><div><span>Дом</span><strong>{item.building_id || "—"}</strong></div><div><span>Срок ответа</span><strong>{formatDate(item.due_at)}</strong></div></div><div className="subheading">Текст обращения</div><div className="document-text">{item.text}</div></section>
      <section className="panel"><div className="panel-heading"><div><div className="section-kicker">02 / ПРОВЕРКА</div><h2>Черновик ответа</h2></div>{draft && <Badge tone={statusTone(draft.status)}>{draft.status}</Badge>}</div><CollectedContext entries={item.context}/>{draft && payload ? <>{payload.template_code && <div className="template-note"><Icon name="layers" size={16}/>Заполнен шаблон {payload.template_code} · версия {payload.template_version}</div>}{payload.garant_report && <details className="disclosure" open><summary>Проверка Гаранта · {formatDate(payload.garant_report.checked_at)}</summary><p>{payload.garant_report.notice}</p>{payload.garant_report.warnings.map((warning, i) => <div className="alert alert-amber" key={i}>{warning}</div>)}{payload.garant_report.sources.map(source => <p key={source.topic}><a href={source.url} target="_blank" rel="noreferrer">{source.name}</a> · {source.status || "Статус не установлен"}</p>)}</details>}{payload.variants?.map(variant => <details className="disclosure" key={variant.number}><summary>Вариант {variant.number}</summary><GarantText text={variant.full_text} references={variant.garant_references} report={payload.garant_report}/>{canEdit && <button className="button button-secondary" disabled={!!busy} onClick={() => { if (editedText === draft.edited_text || window.confirm("Заменить текст редактора выбранным вариантом? Сохраните нужные правки перед заменой.")) setEditedText(variant.full_text); }}>Использовать вариант {variant.number}</button>}</details>)}{payload.garant_report && <details className="disclosure" open><summary>Ответ с выделением источников Гаранта</summary><GarantText text={editedText} references={[...(payload.garant_references || []), ...(payload.variants || []).flatMap(variant => variant.garant_references || [])]} report={payload.garant_report}/></details>}<label className="field-label" htmlFor="draft-text">Текст ответа</label><textarea id="draft-text" className="draft-editor" readOnly={!canEdit || !!busy} value={editedText} onChange={event => setEditedText(event.target.value)}/>{canEdit && <><div className="review-controls"><input value={actor} onChange={event => setActor(event.target.value)} placeholder="Имя проверяющего" aria-label="Имя проверяющего"/><button className="button button-secondary" disabled={!!busy} onClick={() => void run("Сохранение", () => put(`/api/drafts/${draft.id}`, { actor: reviewer(), text: editedText }))}>Сохранить</button><button className="button button-primary" disabled={!!busy} onClick={() => void run("Одобрение", () => post(`/api/drafts/${draft.id}/approve`, { actor: reviewer(), text: editedText }))}>Одобрить</button><button className="button button-danger" disabled={!!busy} onClick={() => void run("Отклонение", () => post(`/api/drafts/${draft.id}/reject`, { actor: reviewer(), text: editedText }))}>Отклонить</button></div></>}{draft.status === "APPROVED" && canRun && <div className="resolved-box"><div><strong>Ответ одобрен</strong><p>Экспортируйте Word-файл и сохраните обращение как решённый кейс.</p></div><button className="button button-secondary" disabled={!!busy} onClick={() => void run("Экспорт Word", () => download(`/api/drafts/${draft.id}/export-docx`, `response-${draft.id}.docx`))}><Icon name="download"/>Скачать Word</button><div className="resolved-controls"><input value={actor} onChange={event => setActor(event.target.value)} placeholder="Имя проверяющего" aria-label="Имя проверяющего"/><input value={decisionUri} onChange={event => setDecisionUri(event.target.value)} placeholder="Путь к итоговому документу (необязательно)"/><label className="checkbox-line"><input type="checkbox" checked={indexResolved} onChange={event => setIndexResolved(event.target.checked)}/>Сразу индексировать</label><button className="button button-primary" disabled={!!busy} onClick={() => void markResolved()}>Отметить решённым</button></div></div>}{item.status === "RESOLVED" && <div className="resolved-box"><strong>Обращение решено</strong><p>Ответ сохранён в базе решённых кейсов.</p>{draft.status === "APPROVED" && role !== "OPERATOR" && <button className="button button-secondary" disabled={!!busy} onClick={() => void run("Экспорт Word", () => download(`/api/drafts/${draft.id}/export-docx`, `response-${draft.id}.docx`))}><Icon name="download"/>Скачать Word</button>}</div>}<DraftChat key={draft.id} draftId={draft.id} text={editedText} savedText={draft.edited_text} messages={draft.chat || []} editable={canEdit && canRun} busy={!!busy} onBusy={value => setBusy(value ? "Исправление черновика" : null)} onUpdated={(text, chat) => { void load().catch(error => onNotice(error.message, true)); setEditedText(text); setItem(current => current && current.draft ? { ...current, draft: { ...current.draft, edited_text: text, chat } } : current); }} onNotice={onNotice}/>{!!payload.templates?.length && <details className="disclosure">
        <summary>Шаблоны, переданные модели ({payload.templates.length})</summary>
        {payload.templates.map(template => <details className="disclosure" key={template.id}>
          <summary>{template.name}</summary><div className="document-text">{template.body}</div>
        </details>)}
      </details>}<details className="disclosure"><summary>Исходный текст AI</summary><div className="document-text">{payload.full_text}</div></details></> : <EmptyState icon="file" title="Черновика пока нет" text="Нажмите «Создать черновик»: данные будут собраны автоматически."/>}</section>
    </div><div className="detail-side">
      <section className="panel side-panel"><div className="panel-heading"><div><div className="section-kicker">ПРАКТИКА</div><h2>Похожие обращения</h2></div><span className="count-label">{item.similar_cases.length}</span></div>{item.similar_cases.length ? item.similar_cases.map((caseItem, i) => <div className="case-item" key={`${caseItem.id}-${i}`}><div className="case-item-top"><strong>{caseItem.external_id}</strong><div className="case-item-meta"><small>{caseItem.received_at ? formatDate(caseItem.received_at) : "Дата не указана"}</small>{caseItem.retrieval_score != null && <small>{Number(caseItem.retrieval_score).toFixed(2)}</small>}</div></div><p>{caseItem.appeal_text}</p><details className="disclosure"><summary>Посмотреть решение</summary><div className="document-text">{caseItem.decision_text || "Текст решения не приложен"}</div>{caseItem.decision_file_uri && <p className="muted">{caseItem.decision_file_uri}</p>}</details>{caseItem.decision_file_uri && <button className="text-button" onClick={() => void run("Скачивание Word", () => download(`/api/cases/${encodeURIComponent(caseItem.id)}/decision-file`, `resolved-${caseItem.id}.docx`), false)}><Icon name="download" size={15}/>Скачать Word</button>}</div>) : <p className="muted">Индекс пока пуст или поиск не запускался.</p>}</section>
    </div></div>
  </>;
}

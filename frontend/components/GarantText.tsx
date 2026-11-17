import type { DraftPayload, GarantReference } from "@/lib/types";

export default function GarantText({ text, references = [], report }: {
  text: string; references?: GarantReference[]; report?: DraftPayload["garant_report"];
}) {
  const spans: { start: number; end: number; reference: GarantReference; source: NonNullable<DraftPayload["garant_report"]>["sources"][number] }[] = [];
  for (const reference of references) {
    const source = report?.sources.find(item => item.topic === reference.topic && item.text.includes(reference.source_quote));
    const start = text.indexOf(reference.text);
    if (!source || !reference.text || !reference.source_quote || start < 0 || text.indexOf(reference.text, start + 1) >= 0) continue;
    const end = start + reference.text.length;
    if (spans.some(span => start < span.end && end > span.start)) continue;
    spans.push({ start, end, reference, source });
  }
  spans.sort((a, b) => a.start - b.start);
  const parts = [];
  let cursor = 0;
  spans.forEach((span, index) => {
    parts.push(text.slice(cursor, span.start));
    parts.push(<mark className="garant-highlight" key={index} title={`Источник Гаранта: ${span.source.name}`}>{text.slice(span.start, span.end)}<sup> [{index + 1}]</sup></mark>);
    cursor = span.end;
  });
  parts.push(text.slice(cursor));
  return <>
    <div className="document-text">{parts}</div>
    {report && <p className="muted">{spans.length ? "Выделено: основано на источниках Гаранта. Применимость нормы проверяет юрист." : "Для этого текста нет достоверно сопоставленной разметки Гаранта. Это не означает отсутствие правовых положений."}</p>}
    {spans.length > 0 && <details className="disclosure"><summary>Источники выделенных фрагментов ({spans.length})</summary>{spans.map((span, index) => <div key={index} className="context-item"><strong>[{index + 1}] {span.source.name}</strong><p>{span.source.status}</p><blockquote>{span.reference.source_quote}</blockquote><a href={span.source.url} target="_blank" rel="noreferrer">Открыть в Гаранте</a></div>)}</details>}
  </>;
}

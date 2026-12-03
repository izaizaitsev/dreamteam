import type { DraftQualityReview } from "@/lib/types";
import { Badge } from "./ui";

const criteria = {
  legal_correctness: "Правовая корректность",
  legal_citations: "Ссылки на нормы",
  factual_accuracy: "Фактическая точность",
  completeness: "Полнота",
  structure_style: "Структура и стиль",
  risk_safety: "Риск-безопасность",
} satisfies Record<keyof NonNullable<DraftQualityReview["scores"]>, string>;

const garantMention = /(^|[^\p{L}])(?:гарант(?:а|у|ом|е)?|garant)(?=$|[^\p{L}])/iu;

export function DraftQuality({ review, dirty, hideGarant }: {
  review?: DraftQualityReview;
  dirty: boolean;
  hideGarant: boolean;
}) {
  const status = dirty ? "Проверка после сохранения" :
    !review ? "Проверка не проводилась" :
    review.status === "PASSED" ? "Проверка пройдена" :
    review.status === "MANUAL_REQUIRED" ? "Требуется ручная доработка" : "Требуются исправления";
  const currentReview = dirty ? undefined : review;
  const scores = currentReview?.scores;
  const visible = (notes: string[] = []) => hideGarant ? notes.filter(note => !garantMention.test(note)) : notes;
  const errors = visible(currentReview?.errors);
  const recommendations = visible(currentReview?.recommendations);

  return <section className="draft-quality" aria-label="Проверка качества ответа">
    <div className="panel-heading">
      <h3>Проверка Reviewer</h3>
      <span role="status"><Badge tone={currentReview?.status === "PASSED" ? "green" : "amber"}>{status}</Badge></span>
    </div>
    {currentReview && <>
      <p>Итерация {currentReview.iteration}{currentReview.max_iterations && ` из ${currentReview.max_iterations}`}
        {" · "}Общая оценка {currentReview.total ?? "—"} / 12</p>
      <dl className="draft-quality-scores">
        {(Object.keys(criteria) as Array<keyof typeof criteria>).map(key =>
          <div key={key}><dt>{criteria[key]}</dt><dd>{scores?.[key] ?? "—"} / 2</dd></div>)}
      </dl>
      {errors.length > 0 && <div>
        <h4>Замечания</h4>
        <ul>{errors.map((error, index) => <li key={index}>{error}</li>)}</ul>
      </div>}
      {recommendations.length > 0 && <div>
        <h4>Рекомендации</h4>
        <ul>{recommendations.map((note, index) => <li key={index}>{note}</li>)}</ul>
      </div>}
    </>}
  </section>;
}

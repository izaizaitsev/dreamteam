import type { DraftProgress as Progress } from "@/lib/types";

const labels: Record<Progress["stage"], string> = {
  retrieval: "Ищем похожие обращения",
  context: "Собираем контекст и шаблоны",
  generating: "Generator готовит ответ",
  correcting: "Generator вносит исправления",
  sources: "Проверяем правовые источники",
  reviewing: "Reviewer оценивает ответ",
  saving: "Сохраняем результат",
};

export function DraftProgress({ progress }: { progress: Progress | null }) {
  return <div className="draft-progress" role="status">
    <span className="draft-progress-dot" aria-hidden="true"/>
    <span>{progress ? labels[progress.stage] : "Начинаем подготовку ответа"}</span>
    {progress?.iteration && <small>Итерация {progress.iteration}
      {progress.max_iterations && ` из ${progress.max_iterations}`}</small>}
  </div>;
}

"use client";

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { draftRequest } from "@/lib/api";
import type { DraftChatMessage, DraftPayload, DraftProgress as Progress } from "@/lib/types";
import { DraftProgress } from "./DraftProgress";
import { formatDate } from "./ui";

type Props = {
  draftId: string;
  text: string;
  savedText: string;
  reviewRunId?: string;
  messages: DraftChatMessage[];
  editable: boolean;
  busy: boolean;
  progress: Progress | null;
  actions?: ReactNode;
  onTextChange: (text: string) => void;
  onBusy: (busy: boolean) => void;
  onProgress: (progress: Progress) => void;
  onUpdated: (result: { edited_text: string; chat: DraftChatMessage[]; ai_payload: DraftPayload }) => void;
  onNotice: (text: string, error?: boolean) => void;
};

export default function DraftChat(props: Props) {
  const [instruction, setInstruction] = useState("");
  const [pendingInstruction, setPendingInstruction] = useState("");
  const [error, setError] = useState("");
  const history = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (history.current) history.current.scrollTop = history.current.scrollHeight;
  }, [props.messages.length, pendingInstruction]);

  async function send(event: FormEvent) {
    event.preventDefault();
    const message = instruction.trim();
    if (props.busy || !message || !props.text.trim()) return;
    setPendingInstruction(message);
    props.onBusy(true);
    setError("");
    try {
      const result = await draftRequest<Parameters<Props["onUpdated"]>[0]>(
        `/api/drafts/${props.draftId}/chat`, "POST", {
          instruction: message, text: props.text, base_text: props.savedText, base_review_run_id: props.reviewRunId,
        }, props.onProgress,
      );
      props.onUpdated(result);
      setInstruction("");
      props.onNotice("Черновик обновлён");
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setPendingInstruction("");
      props.onBusy(false);
    }
  }

  return <section className="draft-chat" aria-label="Текст ответа и уточнения">
    {(props.messages.length > 0 || pendingInstruction) &&
      <div ref={history} className="draft-chat-history" role="log" aria-label="История уточнений"
        aria-live="polite" aria-relevant="additions">
        {props.messages.map(message => <div className={`draft-chat-message draft-chat-${message.role}`} key={message.id}>
          <div className="draft-chat-meta"><strong>{message.role === "user" ? "Вы" : "AI-помощник"}</strong>
            <small>{formatDate(message.created_at)}</small>
          </div>
          <p>{message.content}</p>
          {message.role === "assistant" && <details className="disclosure">
            <summary>Текст этой версии</summary><div className="document-text">{message.snapshot_text}</div>
          </details>}
        </div>)}
        {pendingInstruction && <div className="draft-chat-message draft-chat-user">
          <div className="draft-chat-meta"><strong>Вы</strong></div>
          <p>{pendingInstruction}</p>
        </div>}
      </div>}
    <div className="draft-chat-document">
      <label className="field-label" htmlFor="draft-text">Текст ответа</label>
      <textarea id="draft-text" className="draft-editor" readOnly={!props.editable || props.busy}
        value={props.text} onChange={event => props.onTextChange(event.target.value)}/>
      {props.actions}
      {props.busy && props.progress && !pendingInstruction && <DraftProgress progress={props.progress}/>}
    </div>
    {props.editable && <form className="draft-chat-composer" onSubmit={event => void send(event)}>
      {pendingInstruction && <DraftProgress progress={props.progress}/>}
      {error && <div className="alert alert-red" role="alert">{error}</div>}
      <label className="field-label" htmlFor="draft-instruction">Уточнить черновик</label>
      <div className="draft-chat-input">
        <textarea id="draft-instruction" required maxLength={8000} rows={2} disabled={props.busy}
          value={instruction} onChange={event => setInstruction(event.target.value)}
          placeholder="Например: уточни порядок обращения в диспетчерскую"/>
        <button className="button button-primary" disabled={props.busy || !instruction.trim() || !props.text.trim()}>
          Отправить
        </button>
      </div>
    </form>}
  </section>;
}

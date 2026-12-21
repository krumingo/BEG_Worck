// RC90 WP-10 — ONE upload component for every screen (daily report, delivery, receipt,
// project, extra work …). It sends the file to /media/upload with the record it belongs to;
// the server keeps one file per SHA-256 (the same photo again → the same file_id, shown as
// „Вече е качена“) and links it to the record. Props are documented in MEDIA_UPLOADER_PROPS.
import { useRef, useState } from "react";
import { Camera, Paperclip, Loader2, Check, Copy, AlertTriangle, Smartphone } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { errorCode, errorText, fileProblem, FILE_TYPES, MAX_SIZE_MB, PHOTO_TYPES, uploadFile } from "./mediaApi";
import MediaThumb from "./MediaThumb";

export const MEDIA_UPLOADER_PROPS = Object.freeze({
  contextType: "вид на записа: project | dailyReport | delivery | materialRequest | extraWork | ocrIntake | supplierInvoice | missingSMR | attendance | machine | workReport | profile",
  contextId: "id на записа (заедно с contextType; без тях файлът е само на качилия)",
  category: "категория по FLOW-029 (general, before, during, after, hidden_work, act, delivery, tools, defect, extra_work, investor, portfolio, documents, receipt, other)",
  tags: "масив от тагове (код, име или алиас от списъка на фирмата)",
  accept: "\"photo\" (по подразбиране) или \"file\" (снимка или PDF)",
  multiple: "няколко файла наведнъж (по подразбиране false)",
  capture: "камера на телефона (по подразбиране true за снимка)",
  maxSizeMb: "лимит в MB (по подразбиране 10, като сървъра)",
  label: "текст на бутона",
  compact: "малък бутон (true) или голям квадрат за телефон (false)",
  disabled: "изключен бутон",
  showList: "показва качените под бутона (по подразбиране true)",
  upload: "(file, {contextType, contextId, category, tags}) => Promise — друг път за качване (бон: /receipts/photo; снимка от обекта: опашката без връзка). Без него: /media/upload. Отговор {queued: true} = записано на телефона",
  onUploaded: "(results) => … — масив от отговорите на сървъра {id, file_id, url, duplicate, …}",
  onError: "(message, file) => …",
  testId: "data-testid на бутона (по подразбиране media-uploader)",
});

export default function MediaUploader({
  contextType, contextId, category, tags, accept = "photo", multiple = false, capture,
  maxSizeMb = MAX_SIZE_MB, label, compact = true, disabled = false, showList = true,
  upload = uploadFile, onUploaded, onError, className = "", testId = "media-uploader",
}) {
  const { t } = useTranslation();
  const input = useRef(null);
  const [busy, setBusy] = useState(false);
  const [rows, setRows] = useState([]);           // {name, state: ok|dup|queued|error, message, result}
  const types = accept === "file" ? FILE_TYPES : PHOTO_TYPES;
  const useCamera = capture === undefined ? accept === "photo" : capture;
  const text = label || (accept === "file" ? t("wp10.upload.file", "Прикачи файл") : t("wp10.upload.photo", "Снимка"));
  const Icon = accept === "file" ? Paperclip : Camera;

  const onFiles = async (e) => {
    const files = Array.from((e.target && e.target.files) || []);
    if (e.target) e.target.value = "";
    if (!files.length) return;
    setBusy(true);
    const done = [];
    const shown = [];
    for (const file of files) {
      const problem = fileProblem(file, { accept, maxSizeMb });
      if (problem) {
        shown.push({ name: file.name, state: "error", message: problem });
        if (onError) onError(problem, file);
        continue;
      }
      try {
        const result = await upload(file, { contextType, contextId, category, tags });
        done.push(result);
        if (result.queued) {
          shown.push({ name: file.name, state: "queued", message: t("wp10.upload.queued", "Записана на телефона — ще се качи при връзка") });
        } else {
          shown.push({ name: file.name, state: result.duplicate ? "dup" : "ok", result,
            message: result.duplicate ? t("wp10.upload.duplicate", "Вече е качена — използвана е същата") : "" });
        }
      } catch (err) {
        const message = errorCode(err) === "MEDIA_DUPLICATE_ARCHIVED"
          ? t("wp10.upload.archivedDuplicate", "Същата снимка е архивирана — Собственикът може да я върне")
          : errorText(err, t("wp10.upload.failed", "Файлът не е качен"));
        shown.push({ name: file.name, state: "error", message });
        if (onError) onError(message, file);
      }
    }
    setRows((prev) => [...shown, ...prev].slice(0, 20));
    setBusy(false);
    if (done.length && onUploaded) onUploaded(done);
  };

  return (
    <div className={`space-y-2 ${className}`} data-testid={`${testId}-root`}>
      <input ref={input} type="file" className="hidden" accept={types.join(",")} multiple={multiple}
        {...(useCamera ? { capture: "environment" } : {})} onChange={onFiles} data-testid={`${testId}-input`} />
      <Button type="button" variant="outline" disabled={disabled || busy}
        onClick={() => input.current && input.current.click()} data-testid={testId}
        className={compact ? "gap-2" : "h-16 rounded-2xl flex-col text-xs"}>
        {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Icon className={compact ? "h-4 w-4" : "h-5 w-5 mb-1"} />}
        {text}
      </Button>
      {showList && rows.length > 0 && (
        <ul className="space-y-1" data-testid={`${testId}-list`}>
          {rows.map((r, i) => (
            <li key={`${r.name}-${i}`} className="flex items-center gap-2 text-xs" data-testid={`${testId}-row-${r.state}`}>
              {r.result && r.result.url ? <MediaThumb item={{ ...r.result, mime_type: r.result.mime_type }} className="h-10 w-10" /> : null}
              {r.state === "ok" && <Check className="h-4 w-4 text-emerald-500" />}
              {r.state === "dup" && <Copy className="h-4 w-4 text-amber-500" />}
              {r.state === "queued" && <Smartphone className="h-4 w-4 text-amber-500" />}
              {r.state === "error" && <AlertTriangle className="h-4 w-4 text-red-500" />}
              <span className="truncate">{r.name}</span>
              {r.message && <span className={r.state === "error" ? "text-red-500" : "text-muted-foreground"} role={r.state === "error" ? "alert" : undefined}>{r.message}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

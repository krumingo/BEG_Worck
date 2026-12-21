# RC90 fix-10 — снимки и файлове (WP-10): BOT6-03, BOT6-02, BOT6-07

Клон `rc90/fix-10` върху `rc90/int` 32b73cdf9. Канон: Р200 В8, R20, Р83, FLOW-016, FLOW-029.
Описание на грешките: `docs/qa/rc90/BOT-6.md`. Няма нова колекция, няма миграция, няма нов маршрут.

## BOT6-03 — снимка на бон или фактура (поправено)

Виждат я **качилият я** и **Owner / Admin / Accountant** (`MEDIA_FINANCE_ROLES`). Другите — не, дори файлът
да е вързан и с обекта, с отчет или с доставка. Правилото е на едно място: `registry.with_money`
(кой файл е бон) + `media_acl.check_media_access` (кой го чете).

| Врата | За колегите на обекта |
|---|---|
| `GET /media/gallery` | няма го, и в броячите го няма |
| `GET /media/{id}`, `GET /media/file/{име}` | 403 |
| `GET /media` (с обект, с бон, без нищо) | няма го |
| `GET /media/avatar/{име}` — без вход | 404 за бон, фактура и всеки PDF |
| `PATCH`, `bulk-tag`, `unlink` от SiteManager | 403 — иначе щеше да го отвори, като смени категорията |

Обикновените снимки от обекта се виждат от екипа както досега.

### Старите снимки, без миграция
За бон се приема файл, за който е вярно поне едно:
1. `ocr_invoice_intake.media_id` го сочи — всеки бон през `/ocr-invoice/*` и `/receipts*`;
2. `pending_expenses.media_id` го сочи — старият `/technician/photo-invoice`;
3. `scan_docs.media_id` го сочи;
4. категорията е `receipt` („Бележка / фактура“);
5. `context_type` е `ocr_invoice` — старото качване на бон;
6. има активна връзка `ocrIntake` или `supplierInvoice`.

**Не се познават** (остават видими за екипа):
- бон, снимян като обикновена снимка на обекта, без запис за бон и без категория;
- снимка, която после е сменена с друга в бона, ако няма категория и е вързана с обекта;
- `scan_docs` само с `file_url`, без `media_id`.

Поправя се на ръка: качилият я или Admin/Owner избира категория „Бележка / фактура“ в „Снимки“.
Ако същият файл се качи втори път с категория `receipt`, категорията на първия не се сменя.

## BOT6-02 — снимката е файл на бона (поправено при четене)

Бонът знае снимката си в `media_id`. Регистърът чете това като връзка `ocrIntake` (`derived: true` в отговора), затова
`GET /media?context_type=ocrIntake&context_id=<бон>` я връща — и за старите бонове. В базата не се пише нищо.
Следствие: снимката на бон е „в употреба“ (Р83) и я архивира само Owner; Admin и качилият получават 409 `MEDIA_IN_USE`.

### За WP-07 (`rc90/fix-07`) — не съм пипал файловете му
1. **`routes/ocr_invoice.py::from_media` не проверява чия е снимката.** Техник, който знае чужд `media_id`, прави бон от нея и
   получава прочетения текст. Преди `create_ocr_intake`:
   ```python
   from app.deps.media_acl import enforce_media_access
   from app.services.media import registry as reg
   if reg.is_archived(media):
       raise reg.refuse(409, "MEDIA_ARCHIVED", "Файлът е архивиран")
   await enforce_media_access(user, media, action="download")
   ```
2. Записана връзка с AuditEvent, след `create_ocr_intake` (по желание — четенето работи и без нея):
   ```python
   await reg.link_file(user, data.media_id, "ocrIntake", intake["id"], check_access=False)
   ```
   Същото важи, когато `media_id` на бона се сменя или идва в `POST /receipts`.
3. `routes/receipts.py`: `/receipts/site-checks` и `GET /receipts/{id}` дават `media_url` и на техника за чужд бон. Адресът вече
   връща 403, затова за чужд бон без финансова роля полето трябва да е `None`.
4. BOT6-04 (`/ocr-invoice/upload` без SHA-256) остава отворена — файлът е на WP-07.

### За WP-03 (`routes/technician.py`, „Guidance photos“ в картата на обекта)
Списъкът с последните 6 снимки чете `media_files` направо и дава на екипа името и адреса на бона. Самият файл вече не се отваря.
```python
from app.deps.media_acl import readable_media
rows = await tenant.media_files.find(
    {"context_type": "project", "context_id": project_id, "status": {"$ne": "archived"}},
    {"_id": 0}).sort("created_at", -1).to_list(50)
photos = [{k: r.get(k) for k in ("id", "url", "filename")} for r in (await readable_media(user, rows))[:6]]
```

## BOT6-07 — общият компонент (моята част)

`MediaUploader` вече приема `upload(file, {contextType, contextId, category, tags})` — друг път за качване. Отговор `{queued: true}`
се показва като „Записана на телефона — ще се качи при връзка“. Проверките за вид и размер важат и тук.
Тестът на бота остава `xfail`: шестте екрана са на други пакети.

| Екран | Какво да извика |
|---|---|
| Бон, WP-08 (`portal/receipts/`, `OCRInvoicePage.js`) | `<MediaUploader accept="file" upload={sendReceipt} onUploaded={([r]) => openReceipt(r)} />`; `sendReceipt` праща `file` и `project_id` към `/receipts/photo`, а старият екран — към `/ocr-invoice/upload` |
| Снимка на обекта, WP-02 (`SitePhotoButton.js`, порталът) | `<MediaUploader contextType="project" contextId={projectId} compact={false} upload={sendOrKeep} />` — виж долу |
| Доставка, WP-06 (`portal/delivery/`) | `<MediaUploader contextType="delivery" contextId={id} category="delivery" onUploaded={reload} />` |
| Заявка, WP-06 (`portal/requests/`) | `<MediaUploader contextType="materialRequest" contextId={id} onUploaded={reload} />` |
| Дневен отчет, WP-02 | `<MediaUploader contextType="dailyReport" contextId={id} category="during" onUploaded={reload} />` |
| `MissingSMRPage.js` | `uploadFile(file, {contextType: "missingSMR", contextId: selected.id})`, после `/missing-smr/{id}/attachments` |
| `MaterialWastePanel.js` | `uploadFile(evidence, {contextType: "project", contextId: projectId, category: "defect"})` — качва при „Запази“, затова функцията, не бутонът |
| `EmployeeDetailPage.js` | `uploadFile(new File([blob], "avatar.jpg", {type: "image/jpeg"}), {contextType: "profile", contextId: userId})` |
| `EmployeesPage.js` | същото с `newUserId`. Сега праща `context_type: "avatar"`, сървърът отказва с 400 и снимката на новия служител мълчаливо се губи |

```js
import { MediaUploader, uploadFile } from "@/components/media";
const sendOrKeep = async (file, ctx) => {
  const r = await sendOrQueue({
    opType: "media.upload", projectId, file,
    payload: { sha256: await sha256Hex(file), size: file.size, mime: file.type, filename: file.name,
      context_type: "project", context_id: projectId },
    send: () => uploadFile(file, ctx),
  });
  return r.queued ? r : r.response;
};
```

## Подписаният PDF на офертата (`rc90/fix-12`, 2d6ece550)

Качва се без връзка и с обикновена категория: новото правило не го засяга и екипът получава 403, няма го в галерията и списъците.
Затворен е и публичният адрес за аватари. Клоновете се сливат без конфликт; тестът ми минава и върху слятото дърво.
Ако някой върже същия PDF с обекта, екипът ще го вижда — това е от преди и не е променено.

## Остава

> Допълнено с `RC90_FIX10B_NOTES.md`: екраните от BOT6-07, снимката за купувача и публичният адрес за снимки на служители.

- `GET /media/avatar/{име}` е още без вход за обикновените снимки (FG-540).
- Счетоводител извън екипа на обекта вижда обикновените снимки в галерията, но файлът му дава 403 — от преди.
- Бутонът „Качи към обекта“ в галерията не пита за категория: бон, качен оттам, е обикновена снимка, докато не му се смени категорията.
- Ако офисът снима бон на техник, техникът вижда сумите си в бона, но не и снимката: по заданието я виждат само качилият я и финансите.

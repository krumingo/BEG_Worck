# RC90 WP-11 — инструменти и коли

Канон: FLOW-011 (предаване и приемане), FLOW-012 §9.4 (складът приема чрез складаря), Р182 / R20 (без цени за полето), Р193 (коли), Р197 (инструмент от бон).
Код: `backend/app/services/assets/` (`custody.py`, `vehicles.py`, `intake.py`, `indexes.py`) и `backend/app/routes/assets_*.py`.
Тестове: `backend/tests/test_wp11_01_custody.py`, `backend/tests/test_wp11_02_vehicles.py`, `frontend/src/pages/__tests__/AssetsCustody.wp11.test.js`.

## Отговорник (FLOW-011)

```
„Предай“ → given (Чака приемане) → „Прието“ от получателя → accepted; предишният запис → released
                                 → „Отказвам“ / „Има проблем“ + причина → declined
                                 → „Оттегли“ от предаващия или офиса → cancelled
„Върни в склад“ → given → складар / Owner / Admin приема → returned (никой не отговаря, статус „наличен“)
```

- Отговорникът се сменя само в `custody._complete` (при „Прието“). Дотогава мястото, статусът и отговорникът на актива не се пипат.
- „Вземам го“ (сканиране) е собственото „Прието“ на получателя. „Вземи“ с чуждо `to_id` става предаване, което чака (SKLAD-09).
- Оставен на обект и „на ремонт“ сменят само мястото или статуса. Връщане от ремонт в склад минава като всяко връщане.
- Обект приема само чрез свой техник / ръководител. Обект без такъв човек → 422.
- Гост: име, телефон, фирма и срок са задължителни. Гостът няма вход, затова предаващият или офисът записва как е потвърдил (бележка или снимка). Телефонът се вижда от офиса и от предаващия и не влиза в audit.
- Редакцията на актив не сменя мястото на вещ с отговорник (409) и не изтрива място (422). Смяна на място на свободен актив оставя движение `correct` (SKLAD-10).
- Актив, стоящ „при човек“ отпреди WP-11 без запис: този човек е отговорникът. Няма миграция — записът се създава при първото движение.
- Един отговорник: транзакция, която първо пише в самия актив (`custody_rev`), и уникалните индекси долу.

| Метод | Път | Бележка |
|---|---|---|
| POST | `/api/assets/custody/give` | `unit_id` + едно от `custodian_user_id` / `project_id` / `warehouse_id` / `guest{name,phone,company}`; `due_back_at`, `note` |
| POST | `/api/assets/custody/{id}/accept` | само получателят; за гост `{note}` или `{file_ids}` |
| POST | `/api/assets/custody/{id}/decline` | **нов договор:** `{reason, kind: refused / problem}`, причината е задължителна |
| POST | `/api/assets/custody/{id}/cancel` | предаващият или офисът |
| POST | `/api/assets/custody/{id}/release` | **нов договор:** `{warehouse_id}` — връщане; държателят не може сам да свали отговорността си |
| GET | `/api/assets/custody/my`, `/my-pending`, `/targets`, `/alerts`, `/unit/{id}`, `/unit/{id}/history` | `my` = `items`, `incoming`, `outgoing` |
| GET | `/api/assets/units?holder_user_id=` | за какво отговаря човекът, независимо къде е вещта |

## Коли (Р193)

Колата е ред в `asset_units` с `kind = "vehicle"` и артикул от вграден тип `vehicle` „Превозно средство“.
Километрите се смятат от показанията; по-малко число от предишното се пази с белег `out_of_order` и не връща брояча.
Грешно показание се маха от офиса с причина и остава в историята.

| Източник | Как |
|---|---|
| бон (гориво, кола) | `odometer_km` + `vehicle_id` в бона → при „Изпрати“; поправен бон поправя показанието, отказан го маха |
| бон „масло“ | `doc_kind=vehicle`, `doc_subkind=oil` + км → броячът за масло започва наново |
| курс | `POST /api/assets/vehicles/{id}/km` `{km, trip_id, moment: start / end}` |
| на ръка | същият адрес без `trip_id` — държателят или офисът; `/oil-change` за сменено масло |

Масло: `unknown` (няма данни), `ok`, `due_soon` (остават под 1000 км), `overdue` (0 или по-малко).
Точно 1000 км е още `ok`: Р193 казва „под 1000 км“, а планът за WP-16 пише „≤ 1000“ — взето е Р193.

Разходи (`GET /api/assets/vehicles/{id}/stats?month=`): само от одобрени документи, по вид, л/100 км, € на км. Виждат ги Owner / Admin / Accountant и човекът, при когото е колата (теренна роля — само своите бонове, виж „Колата“ долу); работник — никога. Правото се проверява в самия адрес (както „моите“ бонове във WP-07), затова не е в `FINANCE_READS`.
Работникът не вижда списъка с коли.

## „Колата“ на телефона — `/portal/car` (FIX-11)

Екран `frontend/src/pages/portal/CarPage.js`; картата е същата `VehicleCard` като в „Коли“ и „Моите инструменти“.

| Кой | Какво вижда |
|---|---|
| Техник, Шофьор | колата, за която отговаря: километри, масло, връщане до, гаранция, показания, своите бонове |
| Управител (Owner, Admin, SiteManager) | същото + списък „Коли“ на фирмата; всяка се отваря на място |
| Работник | няма достъп (Р193(1)); екранът не пита сървъра за нищо |

- Чакаща кола излиза най-отгоре с „Прието“ / „Отказвам“; предаване от картата — на човек или в склад.
- „Бон за колата“ отваря `/portal/receipts/new` (WP-08). Тук няма качване; своята кола е избрана сама от екрана на бона, видът (гориво, ремонт, масло) се избира там.
- **Масло без километри → 422** с текст „При смяна на масло впишете километрите…“: на ръка и при „Изпрати“ (или поправка от офиса) на бон `vehicle` / `oil`. При останалите бонове километрите са по желание.
- **Суми (Р182):** Работник, Техник, Шофьор, Складар и Viewer получават в `/stats` само боновете, на които те са купувач (`scope = "own"`), и без € на км. Дотук държателят виждаше и чуждите бонове за колата. Километрите, литрите и л/100 км са за цялата кола.
- SiteManager вижда всички коли, но разходите само на своята: `MONEY_ROLES` остава Owner / Admin / Accountant.
- Поправка: километрите за месеца вече не се броят от началното „последно масло“, което разваляше първия месец на всяка нова кола.
- Срокове: има само „връща се до“ и гаранция. За ГТП, застраховка и винетка няма поле; канонът не ги описва и не са добавени.
- Нови в отговорите: `unit_kind` в предаванията; `purchase_date` и `warranty_months` в картата на колата; `scope` в `/stats`. Няма ново поле в базата, нова колекция или индекс.
- Тестове: `backend/tests/test_wp11_03_portal_car.py`, `frontend/src/pages/portal/__tests__/CarPage.wp11.test.js`.

Чужд файл: тестът `driver/__tests__/wp06.screens.test.js` (WP-06) очакваше „Колата“ да е неготова; вече проверява, че картата отваря `/portal/car`.

За WP-02: плочката към `/portal/car` (техник, шофьор, управител) и име на екрана за „‹ Назад“ в `lib/portal/registry.js`.

## Как WP-07 и WP-11 работят заедно (Р197)

Един път, не два:

1. WP-07 пази реда като фирмено имущество: `line_kind` tool / machine, разпределение `company_asset`, `holder_user_id`. Не е разход по обекта. Това не е променено.
2. При одобрение на бона `receipts._sync_assets` вика `assets/intake.drafts_from_invoices`: по една чернова на брой в `asset_intake_pending` (`source = "receipt"`).
3. Админ одобрява черновата → актив + QR, с връзка към бона и фактурата.
4. Човекът от реда получава предаване и отговаря чак след своето „Прието“.

`source_key` = ред + пореден номер, уникален: повторено одобрение не прави втори инструмент. „Вземи от боновете“ (`POST /api/assets/intake/sync-receipts`) прави чернови за бонове, одобрени преди този пакет.
Цената в черновата е без ДДС, в евро. Ако черновата не се създаде, бонът остава одобрен и в лога има `ALARM RC90 WP-11`; „Вземи от боновете“ я наваксва.
Одобрението заема записа (`approving`), преди да създаде каквото и да е: двама одобряващи → един актив (SKLAD-14).
Смяна на човека в реда след създадена чернова не я променя.

## За WP-16

- `app.services.assets.vehicles.oil_due(tenant)` — колите с `due_soon` / `overdue`; за една кола `oil_state(vehicle)`.
- `app.services.assets.custody.overdue_returns(tenant)` — вещи, които не са върнати на срока си.
- `app.services.assets.custody.alerts(tenant, pending_before=)` — предавания без „Прието“.

Известието не се праща от този пакет.

## Нови полета (няма нова колекция, няма миграция)

| Колекция | Полета |
|---|---|
| `asset_custody` | `recipient_type`, `project_id`, `warehouse_id`, `external_name`, `external_phone`, `external_company`, `due_back_at`, `from_user_id`, `accepted_by_user_id`, `acceptance_note`, `acceptance_file_ids`, `refusal_kind`, `refusal_reason`, `refusal_file_ids`, `declined_by_user_id`, `cancelled_by_user_id`, `released_by_custody_id`; статуси `cancelled`, `returned` |
| `asset_units` | `kind`, `plate`, `km`, `km_date`, `km_readings[]`, `km_rev`, `oil{last_km,last_date,interval_km}`, `custody_rev`, `source_receipt_id`, `source_invoice_id`, `source_line_id`, `supplier_name`, `document_no` |
| `asset_movements` | `accepted_by`, `custody_id`, `to_name_cached`; действие `correct` |
| `asset_intake_pending` | `source`, `source_key`, `source_line_id`, `source_invoice_id`, `source_receipt_id`, `holder_user_id`, `supplier_name`, `document_no`, `media_id`, `claimed_at`, `claimed_by`; статус `approving` |
| `ocr_invoice_intake` (бон) | `odometer_km` |
| `deliveries` (курс) | `vehicle_unit_id`, `km_start`, `km_end` |

## Индекси (при старт)

| Име | Колекция | Ключ |
|---|---|---|
| `wp11_custody_one_accepted` | `asset_custody` | уникален (`org_id`, `unit_id`) при `status = accepted` |
| `wp11_custody_one_pending` | `asset_custody` | уникален (`org_id`, `unit_id`, `status`) при `status = given` |
| `wp11_vehicle_plate` | `asset_units` | уникален (`org_id`, `plate`) при текстов номер |
| `wp11_intake_source_key` | `asset_intake_pending` | уникален (`org_id`, `source_key`) при текстов ключ |

Ако в стари данни има вещ с двама отговорници, индексът не се създава, в лога излиза `ALARM RC90 WP-11` и стартът продължава. Нищо не се трие. Преди deploy трябва да се провери за такива редове.

## Промени извън файловете на пакета

`backend/app/services/receipts.py` (WP-07): полето `odometer_km`, `check_receipt` преди „Изпрати“ и `_sync_assets` след изпращане, поправка, отказ и одобрение. Нищо друго в потока на бона не е сменено.

## Връщане назад

Revert на commit-а. Новите полета и индекси не пречат на стария код; индексите `wp11_*` могат да се махнат по име. Чакащо „Предай“ към склад, обект или гост старият код няма да покаже.

# RC90 — котви в общите файлове (WP-00)

Основа: `docs/ops/MASTER_PLAN_90.md` B1.3. Клон `rc90/int` = `rc90/base` + котвите.

## Правило
- Всеки пакет пише **само между своите редове** `=== RC90 WP-NN [ЕТИКЕТ] BEGIN ===` и `… END ===`.
- Редовете BEGIN/END, празният ред между два блока и чуждите блокове не се пипат.
- Проверява го `backend/tests/test_w0_rc90_anchors.py` (гейт w0): липсващ, двоен, вложен или слепен блок → червено.
- Нова колекция — само с Р-номер от Крум (`docs/ops/COLLECTIONS_ALLOWLIST.txt`, тест `test_w0_rc90_collections_allowlist.py`).

## Пакети с блокове
- Бекенд: WP-01, 03, 04, 05, 07, 09, 10, 11, 12, 13, 14, 15, 16.
- Фронтенд: WP-01, 02, 03, 04, 05, 06, 08, 10, 11, 12, 13, 14, 15, 16.

## Файлове и места
| Файл | Етикет | Място | Какво се пише там |
|---|---|---|---|
| `backend/server.py` | `ROUTERS` | след `project_schedule_router` | `from app.routes.x import router as x_router` + `api_router.include_router(x_router)` |
| `backend/server.py` | `STARTUP` | в `startup()`, преди фоновия цикъл за напомняния | индекси/миграции при старт (с 4 интервала отстъп) |
| `backend/app/tenancy/ownership.py` | — | края на `ORG_KEYED` | `**_family(FAMILY_X, "колекция"),` |
| `backend/app/models/__init__.py` | — | края на файла | `from app.models.x import (...)` |
| `ops/ci/gates.py` | — | края на `TASKS` | regex за имена на тестове; `test_wpNN_NN_*.py` вече влиза в `tasks` без промяна |
| `backend/app/permissions/finance_read.py` | `FINANCE_READS` | края на `FINANCE_READS` | `_E("GET", "/api/...", ...)` |
| `backend/app/permissions/finance_read.py` | `NOT_MONEY` | края на `NOT_MONEY` | `("GET", "/api/..."): "причина",` |
| `backend/app/permissions/money_write.py` | — | края на файла | нови помощни функции/константи |
| `frontend/src/App.js` | `IMPORTS` | след последния `import` | `import XPage from "@/pages/XPage";` |
| `frontend/src/App.js` | `ROUTES` | след маршрута `/settings` | `<Route path=... />` |
| `frontend/src/lib/analytics.js` | — | края на `ROUTE_TEMPLATES` | `"/нов/път",` |
| `frontend/src/components/DashboardLayout.js` | `IMPORTS` | след последния `import` | иконите на пакета (`import { X } from "lucide-react";`) |
| `frontend/src/components/DashboardLayout.js` | `NAV` | края на `NAV_GROUPS` | нова група или самостоятелен пункт от менюто |
| `frontend/src/components/DashboardLayout.js` | `TABS` (само WP-01) | преди `ADMIN_TABS` | табовете по роля |
| `frontend/src/pages/ProjectDetailPage.js` (WP-12) | `IMPORTS` (WP-13, WP-15) | след импортите на WP-12 | компонентите на новите табове |
| `frontend/src/pages/ProjectDetailPage.js` (WP-12) | `TABS` (WP-13, WP-15) | края на `TabsList` | `<TabsTrigger value="..." />` |
| `frontend/src/pages/ProjectDetailPage.js` (WP-12) | `OVERVIEW` (само WP-13) | в таб „Общ преглед“, под картата на обекта | карти на таблото на обекта |
| `frontend/src/pages/ProjectDetailPage.js` (WP-12) | `PANELS` (WP-13, WP-15) | след таб „Активи“, преди `</Tabs>` | `<TabsContent value="...">` |

## Надписи (i18n)
- `bg.json`, `en.json`, `lib/screenAccess.json` остават на WP-00.
- Всеки пакет пише своите надписи в `frontend/src/i18n/parts/wp-NN.bg.json` и `wp-NN.en.json` (вложени ключове, напр. `{"nav": {"approvals": "Одобрения"}}`).
- `frontend/src/i18n/parts.js` ги слива върху основните файлове (по име на файла; частта печели при еднакъв ключ). Липсващ или празен файл не променя нищо.
- Тест `frontend/src/i18n/__tests__/parts.test.js`: всяка част е JSON обект, bg и en имат еднакви ключове.

## Генерирани доказателства
`docs/evidence/PM-01/*`, `docs/evidence/SEC-02/results.json`, `docs/architecture/W0-03E-A2B_INVENTORY.md` се генерират наново само от WP-00 след всяко сливане. Пакетите не ги комитват.

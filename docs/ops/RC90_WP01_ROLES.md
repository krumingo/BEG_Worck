# RC90 WP-01 — Роли, права, тестова фирма

Канон: FLOW-002 (роли, права), FLOW-037 (портал по роля), FLOW-048 (бригада, бригадир), FLOW-050 (лимити, тестова фирма), Р182 (теренните роли не виждат пари), Р189 (без чекиране), Р96 (работникът отчита за себе си). План: `docs/ops/MASTER_PLAN_90.md`, блок WP-01.

## 1. Ролите

`backend/app/constants.py` и `backend/app/core/config.py` (едно и също):

```
Admin, Owner, SiteManager, Technician, Worker, Accountant, Warehousekeeper, Driver, Viewer
```

- `Worker` (Работник) е нова фирмена роля. В каталога (`permissions/catalog.py`) сочи към каноничната роля `worker` (тя вече съществуваше: `asset_intake.submit`, `master_data.pending.propose`). Огледалото за фронтенда `frontend/src/lib/masterDataAccess.json` е обновено.
- `FIELD_ROLES = ("Worker", "Technician", "Driver")` — теренните роли. Те **никога** не виждат пари (Р182): превключвателят `workers_see_pay` не важи за тях.
- Шофьорът (`Driver`) на телефона: доставки със „създай“ и „история“, отчети (само преглед) — `core/mobile_constants.py`.
- Работникът на телефона: отчети, машини, снимки, профил. Без чекиране (Р189).

## 2. Пари и часове (Р182)

| Път | Теренна роля | Друга роля |
|---|---|---|
| `GET /api/settings/workers-see-pay` | `enabled: false` винаги; `company_enabled` показва настройката на фирмата | както досега |
| `GET /api/my-pay-summary` | 403 `FIELD_ROLE_NO_PAY` | както досега (зависи от превключвателя) |
| `GET /api/my-hours-summary?date_from&date_to` | собствените часове, без нито една сума | същото |

`/my-hours-summary`: по подразбиране текущият месец; двете дати заедно или нито една, `YYYY-MM-DD`, до 93 дни. Връща `total_hours` (одобрени + чакащи + чернови), отделно `approved/pending/draft/rejected_hours`, `days_worked` и редове по дни (обект, вид СМР, часове, статус). Само редовете на самия потребител.

Фронтенд: `/tech/my-money` за теренна роля показва „Часове“ (`MyHoursView`); `/my-payslips` показва бележка и бутон към „Часове“. `lib/financeAccess.js` → `isFieldRole`.

## 3. Табовете по роля (регистър за WP-02 / WP-06 / WP-08)

Един регистър: `frontend/src/lib/roleTabs.js`. `DashboardLayout.js` (блок `RC90 WP-01 TABS`) вика `roleTabsFor(role, getTabsForRole(role))`. Роля, която никой слой не пипа, остава байт по байт със стария набор. `screenAccess` филтрира всеки таб и след това — регистърът не дава достъп.

Всеки пакет пише **само** в своя блок `// === RC90 WP-NN ROLE_TABS BEGIN/END ===`:

```js
// === RC90 WP-02 ROLE_TABS BEGIN ===
const WP02 = {
  Technician: { add: [{ to: "/portal/hours", icon: Clock, labelKey: "nav.portalHours" }] },
  Worker:     { replace: [ /* … */ ] },
};
// === RC90 WP-02 ROLE_TABS END ===
```

Правило: `{ replace?: Tab[], remove?: string[], add?: Tab[] }` (в този ред). Таб: `{ to, icon, labelKey, end? }`; `to` е път от `App.js` (`/profile` отваря профила), `labelKey` — ключ в собствения `i18n/parts/wp-NN.*.json`, `end: true` — активен само на точния път. Най-много 5 таба. Тестът `src/lib/__tests__/roleTabs.test.js` пази блоковете и формата.

Днес Работникът има: Днес `/my-day` · Отчет `/tech` · Часове `/tech/my-money` · Инструменти `/tech/tools` · Профил. WP-02 ги пренасочва към `pages/portal/` в своя блок.

## 4. Тестова фирма без лимит на хората

Нови полета в съществуващата колекция `subscriptions`:

- `limits_override` — обект; ключ `users` / `projects` / `monthly_invoices`; `null` = без лимит, цяло число ≥ 0 = нов лимит; друга стойност се пренебрегва.
- `test_firm` — `true` за тестовата фирма (показва се в `GET /api/billing/subscription`).

`deps/modules.py:effective_limits(sub)` е единственото място, което смята лимитите (`enforce_limit`, `/billing/check-limit`, `/billing/usage`, `/billing/subscription`).

Маркиране (идемпотентно, един запис `test_firm_marked` в одита):

```
python scripts/create_company.py --test-firm-org-id <org_id>
python scripts/create_company.py --name "…" --admin-email … --admin-password … --test-firm
```

Прави: абонамент `enterprise`, `active`, `test_firm: true`, `limits_override: {"users": null}`, период 365 дни; включва всички модули. Обикновена фирма остава с лимит 3 души на безплатния план.

## 5. Права

- `GET /api/users/{user_id}/permissions` (само Admin/Owner): фирмена роля, режим на Permission Service, всички `tenant_role_assignments` на човека (активните първо, с обхват и кой ги е дал/одобрил/отнел), членствата в екипи на обекти. Чужда фирма → 404.
- Екран: „Потребители“ → меню на реда → „Права“ (`components/UserPermissionsDialog.js`, само четене).

## 6. Бригадир (FLOW-048)

`deps/auth.py`: `can_assign_team_role(user, role_in_project)` и `require_team_role_assignable(...)` — само Owner/Admin могат да сложат `SiteManager` в екип на обект (403 `TEAM_LEADER_APPOINT_OWNER_ONLY`). Извикването е един ред в `routes/projects.py:add_team_member` (файл на WP-12):

Точният патч към `rc90/int` 494ea04fe (прилага се с `git apply`; добавя се при сливането след WP-12):

```diff
--- a/backend/app/routes/projects.py
+++ b/backend/app/routes/projects.py
@@ -20,7 +20,7 @@ from app.services.paid_labor import paid_labor_for_projects_v3
 from app.services.payment_state import active_allocations
 from app.deps.auth import (
     get_current_user, require_admin,
-    can_access_project, can_read_project, can_manage_project, get_user_project_ids,
+    can_access_project, can_read_project, can_manage_project, get_user_project_ids, require_team_role_assignable,
 )
 from app.deps.modules import enforce_limit
 from app.permissions.money_write import (check_money_write, require_finance_read, strip_money_for_non_finance)
@@ -771,6 +771,7 @@ async def add_team_member(project_id: str, data: TeamMemberAdd, user: dict = Dep
         raise HTTPException(status_code=403, detail="Insufficient permissions")
     if data.role_in_project not in PROJECT_TEAM_ROLES:
         raise HTTPException(status_code=400, detail=f"Invalid role. Must be: {', '.join(PROJECT_TEAM_ROLES)}")
+    require_team_role_assignable(user, data.role_in_project)  # FLOW-048: only Owner/Admin appoint a SiteManager
     target_user = await tenant.users.find_one({"id": data.user_id, "org_id": user["org_id"]})
     if not target_user:
         raise HTTPException(status_code=404, detail="User not found in organization")
```

## 6а. Доставки на терена (флаг `RC90_FIELD_WAREHOUSE_RIGHTS`)

Канон-четецът, 20.12, за WP-05 (2): теренните роли действат със своите права, не с тези на одобрилия (CLAUDE §14, §16). Решение на оркестратора, 20.12, по Р186 и Р128 (WP-01b): техникът сам докарва, техникът приема на обекта, а приемането от доставчик е приемане на обекта. Списъкът, който чака WP-05, е `WP01_REQUIRED_GRANTS` в `services/deliveries/constants.py` (клон `rc90/wp-05`).

| Роля | Права при включен флаг | Обхват |
|---|---|---|
| Шофьор (`driver`) | `warehouse.dispatch_to_project` („Натоварено — тръгвам“) | без `accept_delivery` и без приемане от доставчик (Р186); че е шофьорът на курса, проверява WP-05 |
| Техник (`LEGACY_TECHNICIAN`) | `warehouse.accept_delivery`, `warehouse.receive_from_supplier_to_project`, `warehouse.dispatch_to_project` | само обект, на който е в екипа с валидни дати (Р28) |
| Техн. ръководител (`site_manager`) | `warehouse.receive_from_supplier_to_project` | само свой обект, като всяко негово складово действие |

Шофьорът и техникът получават и `warehouse.write_command` (грубата проверка на адреса `/warehouse/canonical/movements`); проверката вътре в услугата отказва всяка друга команда. „Само на своя обект“ идва от съществуващото правило за роли, вързани с обект (`legacy_gate.ensure_project_relation`). То важи в off, shadow и enforce: за приемане и доставка от доставчик гледа обекта на получаване, а за `dispatch_to_project` гледа `project_id`.

Флагът е изключен по подразбиране. Тогава каталогът е точно какъвто беше (инвариантът на W0-02 и матрицата по Р28 се пазят), а шофьорът и техникът получават 403 за новите действия. Включва се с `RC90_FIELD_WAREHOUSE_RIGHTS=1` в `.env` на теста. Решението дали да стане постоянно (и да се обновят тестовете на W0-02 и c26a/b/e) е при сливането.

**Екранът (BOT5-08).** `GET /auth/me` връща `field_warehouse_rights: true/false`. Огледалото `frontend/src/lib/warehouseCanonicalAccess.json` има отделен блок `field_warehouse_grants` (копие на `FIELD_WAREHOUSE_GRANTS`); основният `role_actions` е непроменен. Помощниците в `warehouseCanonicalAccess.js` приемат ролята или `warehouseSubject(user)`; при изключен флаг това е пак самата роля. Подава се от `CanonicalWarehouseRoute`, `DashboardLayout` и `CanonicalWarehousePage`. Шофьорът няма права за четене и не отваря каноничния склад — неговите екрани са на WP-05/WP-06.

Тестове: `tests/test_wp01_02_field_warehouse_rights.py` (каталог + складовата матрица с флаг изключен/включен × off/shadow/enforce), `tests/test_wp01_03_field_warehouse_mirror.py` (огледалото, `/auth/me`, 403), `frontend/src/lib/__tests__/warehouseCanonicalAccess.wp01.test.js`.

## 7. `PERMISSION_SERVICE_MODE=shadow` на :8091 и отчет за отказите

Прави се от оркестратора (пакетът не пипа :8091):

1. `python scripts/w0_02_bootstrap_permissions.py` (проба), после `--apply` и `--verify` (създава `tenant_role_assignments` от фирмените роли).
2. В `.env` на теста: `PERMISSION_SERVICE_MODE=shadow`; рестарт на бекенда.
3. Ботът минава сценариите на всички 8 роли.
4. Отчет:

```
docker logs begwork-test-backend 2>&1 | python scripts/rc90_wp01_shadow_report.py - -o shadow-report.md
```

Отчетът брои категориите и групира всеки `OLD_ALLOW_NEW_DENY` / `OLD_DENY_NEW_ALLOW` / `SHADOW_EVALUATION_FAILED` по действие, роля, път и причина. „Готово за `enforce`“ е „да“ само при нула `OLD_ALLOW_NEW_DENY` и нула `OLD_DENY_NEW_ALLOW`; редовете `SHADOW_EVALUATION_FAILED` се гледат отделно (неуспешна проверка, не решение).

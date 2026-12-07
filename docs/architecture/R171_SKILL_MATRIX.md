# Р171 — Умения на работника с ниво в % (Skill Matrix)

> Решение: Р171 (Крум, 07.12.2026). Канон: FLOW-048 §5 („Skill Matrix се одобрява и променя ръчно от Крум … история … не променя автоматично Skill Matrix. AI може само да предложи“).
> Следващ потребител: модул „График“ (Р170, Е1) — по-късните етапи избират хора по тип работа.

## Модел (source of truth)

| Колекция | Какво пази | Правило |
|---|---|---|
| `skill_work_types` | каталог „Типове работа“ на tenant-а: `code`, `name`, `keywords` (regex части), `sort`, `active` | 24-те типа на Р171 се записват при първия запис на tenant-а (идемпотентно, уникален индекс `(org_id, code)`); дотогава се показват виртуално (`default:<code>`). Без hard delete — само `active: false`. |
| `worker_skills` | ПОТВЪРДЕНОТО ниво 0–100 % на един работник за един тип | един запис на (tenant, работник, тип), уникален индекс; премахване = `active: false`; връщане = `reactivate`. |
| `worker_skill_history` | append-only история: кой · кога · старо → ново · причина | всяка промяна (create / update / remove / reactivate) — със задължителна причина. |

Работникът е `users.id` — същото id, което ползва картата на служителя (`/employees/:userId`).
Всеки запис: `Idempotency-Key` (иначе 428), една MongoDB транзакция, ред в историята + каноничен AuditEvent (`source_flow = FLOW-048`, `worker_skill.*`, `skills.work_type*`).

## Предложение (само подсказка, не пише)

Източник: ОДОБРЕНИТЕ (`APPROVED`) редове на работника в `employee_daily_reports` през общия `report_normalizer` (нов формат `smr_type`, стар формат `day_entries[].work_description`), последните 24 месеца. Текстът на дейността се класифицира по ключовите думи на активните типове (без значение от главни/малки букви, първият съвпаднал тип печели); неразпознатото е „Друго“ и не става умение.

```
предложение % = min(100, round(часове / 400 × 100))
ако последният отчет от типа е по-стар от 12 месеца: × 2/3 (закръглено)
закръгляне: половината нагоре
```

Константите са на едно място: `backend/app/services/worker_skills.py` (`SKILL_FULL_HOURS`, `SKILL_LOOKBACK_MONTHS`, `SKILL_STALE_AFTER_MONTHS`, `SKILL_STALE_FACTOR`).

## Права

| Действие | Кой |
|---|---|
| четене на умения, предложение, история | който чете картата на служителя: Owner / Admin / Accountant / SiteManager и самият работник (`require_m4` + `people_view`) |
| четене на каталога | всеки потребител на tenant-а с модул M4 |
| промяна на умения и каталога | само Owner / Admin |

Друг tenant → 404 (работник/тип не се намира).

## API

- `GET  /api/skills/work-types` · `POST /api/skills/work-types` · `PATCH /api/skills/work-types/{id}`
- `GET  /api/workers/{id}/skills` · `/skills/suggestions` · `/skills/history`
- `PUT  /api/workers/{id}/skills/{type_id}` — `{level, reason, note?}`
- `POST /api/workers/{id}/skills/{type_id}/remove` — `{reason}`

## Връщане назад

Чисто добавяне: нови файлове, 3 нови колекции, 3 реда регистрация на рутера в `server.py`, 4 реда в `ownership.py`. Revert на merge commit-а маха екрана и маршрутите; колекциите остават неизползвани (не пречат, не се трият — правило 9). Нищо съществуващо не се мигрира.

## Отворен въпрос

Каталогът тук е отделен от `schedule_work_types` на Е1 „График“ (PR #105, не е слят) и от старите `work_types` (дневни записи). Обединяването им е решение на Крум, преди Графикът да започне да избира хора по умение.

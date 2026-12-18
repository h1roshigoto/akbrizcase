# R04 · Проверка зависимостей 18.12.2026

[Карточка R04](MASTER-PLAN.md#r04) · [#98](https://github.com/h1roshigoto/akbrizcase/issues/98) · Данил

Проверены исходники `be34584a39b39f7598bdd396fe2eba0a1e5f3791` и кандидат с заменой Vite.
Проверка не даёт допуска к эксплуатации. Основные открытые вопросы — обновления
системных библиотек и ClamAV, состояние индексов долговременных БД и повторный
аудит фактических образов поставки.

## Что изменилось

[Vite 8.3.5](https://github.com/advisories/GHSA-p4f5-76q4-ffq7) затронут при сетевой
публикации dev-сервера. В проекте `npm run dev` привязан к loopback,
в образ Nginx копируется статический dist. Обновили точный pin до 8.3.7.
В [lockfile](../frontend/package-lock.json) npm 11.9.0 также сменил Rolldown
1.2.15 → 1.2.19 и его платформенные зависимости, PostCSS 8.5.31 → 8.5.35,
source-map-js и типы OXC. Добавились семь optional-пакетов для WASM.
Trivy с devDependencies обнаружил одно Critical на 145 пакетах до исправления
и ноль уведомлений на 152 пакетах после него. SHA-256 нового lockfile с LF
`f6ac9193b28ab76e6c0e7202df8d3e55e753b8980f26b950d6f8f8e22294c50a`.

## Границы снимка

Linux amd64, локальная сборка с доступным кешем Docker. Ниже SHA-256 индексов
образов из Docker inspect. Они идентифицируют именно эти сборки. При изменении
базовых слоёв, кеша или attestations результат может отличаться.

| Образ | SHA-256 |
| --- | --- |
| backend application | `15d61f51e9f8f75d085570d0573db66189c1f03041aa1f46643346639063d09d` |
| backend backup | `58b753948baf67db5d6b47a0ff0d62f16faf66619a0cc5f9436ad564b50b029d` |
| frontend до | `db47be41293ac75993fa53946f18c073b1dff8c3734a246bd7eaeb856cdb6a6c` |
| frontend после | `7e977d350a72320d23061daf5254c0b36e6326469f983fb4d4cd79112518d3cb` |
| postgres 16.16-bookworm | `cd0e9518bda5f2ea667ff84d22795d089720c883f288e215d97ce57437e8ef37` |

Trivy 0.76.2, база от 17.12.2026 19:10 UTC. Каждая строка считает отдельно
пары пакет–уведомление. Последние два столбца показывают число разных ID
высокой и критической важности вместе и число пар этих уровней с указанной
исправленной версией. Повторяющиеся ID из разных строк не суммировать.

| Область | Пакетов | Всего пар | High | Critical | ID H+C | Пар H+C с версией |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| application Debian 12.15 | 130 | 592 | 130 | 6 | 61 | 30 |
| backup Debian 12.15 | 131 | 592 | 130 | 6 | 61 | 30 |
| frontend Alpine 3.24.4 до и после, каждый | 71 | 45 | 16 | 0 | 10 | 16 |
| postgres Debian 12.15 | 155 | 650 | 111 | 3 | 44 | 22 |
| postgres, Go в gosu | 4 | 66 | 30 | 1 | 31 | 31 |
| application Python | 35 | 9 | 0 | 0 | 0 | 0 |
| backup Python | 50 | 9 | 0 | 0 | 0 | 0 |
| Rust в uv, каждый backend | 512 | 5 | 0 | 0 | 0 | 0 |

В обоих Python-образах проверены CPython 3.12.14, pypdf 7.2.0, Pillow 13.0.0,
SQLAdmin 0.21.0 и ClamAV 1.4.6. Из активного окружения видны 34 и 49
дистрибутивов соответственно. Сканер дополнительно видит системный pip.
Backup содержит pg_dump и pg_restore 16.16, libpq5 15.20. Проверка версий
скопированных бинарников обязательна отдельно от базы пакетов Debian.

## Очерёдность исправлений

1. **Обработка файлов.** Для [ClamAV в Bookworm](https://security-tracker.debian.org/tracker/CVE-2026-76411)
   видны High CVE-2026-76411, 76415, 76416 и 76516. Внешние данные попадают
   в сканер до нормализации. Конкретный вызов каждого декодера не доказан.
   В цепочке динамических зависимостей clamscan есть
   [libxml2](https://security-tracker.debian.org/tracker/CVE-2026-6653),
   libcrypto и zlib. Лимиты процесса ограничивают ущерб, риск отказа остаётся.
   Для этих четырёх High ClamAV и Critical libxml2 в Debian снимок не даёт
   исправленной версии. Нужны проверка обновлений поставщика, совместимости
   CVD и повтор R05. Смена источника пакетов требует отдельного решения.
2. **Сеть и общие библиотеки.** Для Nginx 1.30.8 проверить новую базу с
   libssl3/libcrypto3 ≥3.5.10-r0, libxml2 ≥2.13.9-r5 и busybox ≥1.37.0-r33.
   TLS входит в тракт HTTPS, BusyBox используется для healthcheck.
   Для backend проверить обновления OpenSSL, glibc, zlib, zstd и PCRE2,
   для PostgreSQL — обновлённый официальный образ и повтор восстановления.
   Наличие библиотеки не доказывает вызов уязвимой функции.
3. **Условные Critical.** [MiniZip](https://security-tracker.debian.org/tracker/CVE-2023-45853)
   из исходников zlib в Bookworm не собирается. В инвентаре нет libminizip1.
   Для [SQLite](https://security-tracker.debian.org/tracker/CVE-2025-7458)
   не выявлен путь обработки клиентского SQL, хранилище приложения — PostgreSQL.
   Для perl-base найдено три Critical (CVE-2026-13221, 42496, 8376),
   исправление указано в 5.36.0-7+deb12u4. Обработка клиентских архивов
   и регулярных выражений через Perl не установлена. Для gosu найден
   CVE-2025-68121 в Go 1.24.6. Его роль — смена пользователя при старте БД,
   использование TLS-сессий этим бинарником не подтверждено.
4. **Остаток.** В обоих Python-образах шесть уведомлений pip, одно
   opentelemetry-api и два SQLAdmin (CVE-2026-46645 и CVE-2026-54529).
   В собранном приложении 11 представлений SQLAdmin, ноль ModelView.
   Перед подключением ModelView проверить обновление и права доступа.
   Отдельно разобрать остальные High системных инструментов, PAM, Kerberos,
   LDAP, curl и библиотек ОС. Выводов о безопасности по отсутствию вызова
   в этом опыте нет. Полной классификации всех ID и повторной проверки
   на целевой площадке пока нет.

## PostgreSQL и REINDEX

В проекте был переход с 16.13 на 16.16. Запрос ниже только читает агрегаты
схемы app и не проверяет целостность. На новом синтетическом PG16 после
миграций до `0012_dn08_llm_budget` найдены два GIN gin_trgm_ops и один
GIN tsvector_ops. GiST, bpchar и ltree в выборке отсутствуют.

```sql
SELECT am.amname, op.opcname, k.atttypmod, count(DISTINCT x.indexrelid)
FROM pg_catalog.pg_index x
JOIN pg_catalog.pg_class t ON t.oid = x.indrelid
JOIN pg_catalog.pg_class i ON i.oid = x.indexrelid
JOIN pg_catalog.pg_am am ON am.oid = i.relam
CROSS JOIN LATERAL unnest(x.indclass) WITH ORDINALITY AS c(id, pos)
JOIN pg_catalog.pg_opclass op ON op.oid = c.id
JOIN pg_catalog.pg_attribute k ON k.attrelid = i.oid AND k.attnum = c.pos
WHERE t.relnamespace = 'app'::regnamespace
  AND (am.amname IN ('gin', 'gist') OR op.opcname LIKE '%bpchar%'
       OR op.opcname LIKE '%ltree%' OR k.atttypid = 'bpchar'::regtype)
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
```

- По [16.16](https://www.postgresql.org/docs/16/release-16-16.html) существующие
  B-tree на bpchar без длины и GiST gist_trgm_ops требуют отдельной проверки
  и переиндексации при применимости. CHAR(n) и GIN gin_trgm_ops под эти
  два условия не попадают. Для GIN проверить историю VACUUM и признаки
  пропущенных либо неверных результатов, для TOAST — ошибки missing chunk.
  При подозрении на эти сбои требуется отдельное решение о восстановлении.
- При переходе с версии до [16.15](https://www.postgresql.org/docs/16/release-16-15.html)
  проверить также GiST float4/float8 с возможными NaN и B-tree ltree с
  экстремально длинными путями. См. также [16.14](https://www.postgresql.org/docs/16/release-16-14.html).
- Рабочая БД не проверялась. Нужны разрешённая проверка её фактической
  версии, истории и индексов во всех используемых схемах, проверенный
  backup и согласованное окно для любых операций. REINDEX не выполнялся.

## Повтор проверки

Собрать из корня `docker build --target application backend`,
`docker build --target backup backend` и `docker build frontend` с отдельными
локальными тегами. Включить PostgreSQL из Compose. Для каждого записать
`docker image inspect`, сохранить образ через `docker image save` и проверить
архив с одной предварительно обновлённой базой Trivy. Сырые отчёты оставить
локально. Ниже пример для одного архива и чистого каталога frontend.

```sh
trivy image --input image.tar --scanners vuln --offline-scan --skip-db-update \
  --skip-java-db-update --list-all-pkgs --format json > image-report.json
trivy fs --scanners vuln --offline-scan --skip-db-update --skip-java-db-update \
  --include-dev-deps --list-all-pkgs --format json frontend > npm-report.json
```

Для отчётов группировать Results по Type, считать Packages, Vulnerabilities,
Severity, уникальные VulnerabilityID и непустые FixedVersion. Новая база
может дать другие результаты. Проверять также штатные npm ci, test и build,
файловую изоляцию через `make files-smoke` и раздельные наборы PG16.
Не объединять lifecycle и images в одной БД — сохранённые версии документов
ссылаются на сотрудников, что мешает очистке фикстур изображений.

На обоих запусках изолированного `pdf-text` с обычными лимитами 1 и 100
пустых страниц PdfWriter (612×792) дали ожидаемое число пустых строк.
101 страница и повреждённый PDF отвергнуты. Время вызова 517–836 мс,
максимум ru_maxrss дочерних процессов за серию 134 600 КиБ. Это контроль
граничных условий на текущей сборке. Изменений PDF-worker в патче нет.

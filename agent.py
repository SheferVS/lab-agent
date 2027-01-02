"""Агент рабочей станции восстановления данных.

Ставится на машину лаборатории, где лежат образы и восстановленные файлы.
Слушает нестандартный порт по TLS и отдаёт бэкенду дерево папок и файлы —
чтобы клиент в веб-просмотрщике видел свои данные, физически лежащие здесь.

Только стандартная библиотека: на лабораторной машине не должно быть возни с
виртуальными окружениями и pip. Python 3.10+ (аннотации `Path | None`).

    python agent.py --config agent.ini

Защита (три независимых слоя, см. README.md):
  1. bearer-токен — без него любой запрос 401;
  2. TLS с самоподписанным сертификатом, бэкенд пиннит его отпечаток;
  3. allowlist IP — принимаем только с адреса нашего сервера.

Наружу отдаётся ТОЛЬКО то, что лежит внутри разрешённых корней (`data_roots`).
Любой путь нормализуется и проверяется на принадлежность корню, поэтому `..`,
симлинки и абсолютные пути мимо корней не работают.

Задания (`/jobs…`, ТЗ TZ_lab_station_logical_recovery_2026-11-17.md §5, §5а) — только если в
конфиге задан `jobs_dir`. Без него ручки отвечают 404 и агент ведёт себя как раньше.
Агент заданий НЕ исполняет и ничего не запускает: пишущие ручки только кладут файлы в
`jobs_dir/<job_id>/`, исполнитель — отдельный процесс станции.
  job.json       — задание (POST /jobs); повтор того же job_id — no-op;
  answers.jsonl  — ответы на вопросы станции (дубль по question_id — no-op);
  notes.jsonl    — сообщения сотрудника сессии (§5а; дубль по note_id — no-op);
  selection.roa  — отметки клиента (атомарная замена);
  cancel         — отмена;
  events.jsonl   — пишет ТОЛЬКО исполнитель, агент читает (GET /jobs/<id>?since=);
  state.json     — {"state": …}, пишет исполнитель;
  прочее         — промежуточные файлы исполнителя: GET /jobs/<id>/file?name=&offset=
                   (только из папки задания, `data_roots` расширять не нужно).

1.2 (ТЗ §10б п.2 — копия задания у нас): GET /jobs — список заданий, GET /jobs/<id>/files — опись
папки, `offset` у /file — докачка с места, GET /station — пульс исполнителя, тома, хвосты журналов.
Всё только чтение.

1.4 (задача 2480, выдача данных — datapool.py): GET /disks — индекс всех локальных дисков (папки заказов,
паспорт task.info, образы; строится в фоне, `?refresh=1` — пересобрать); POST /delivery/copy {src} — копия
папки из индекса на шару `delivery_root` со сверкой; GET /delivery/copies[/<id>] — ход и итог. Запись — только
в `delivery_root\\<имя папки>`, источник не трогается, ничего не удаляется.

1.5 (задача 4131, ТЗ TZ_lab_estimate_and_disks_2026-11-25.md §3): размер каждой папки индекса (`bytes_total`,
`files_total`, `sized_at` в /disks — считает отдельный поток, по одной папке, с паузами) и корзина:
POST /folders/trash {path, order_ref, from} — перенос в `<том>:\\_КОРЗИНА\\<дата>_<имя>`, POST /folders/restore
{id} — вернуть, POST /folders/purge {id} — удалить насовсем, POST /folders/delete {path, …} — «удалить сразу»
без корзины, GET /folders/trash — что лежит в корзине. Это единственные ручки агента, которые удаляют данные;
запреты (только папка из индекса, не корень тома, не системный том, не ссылка, не папка в работе, не занятый
файл) — в datapool.Trash.check, и обойти их снаружи нельзя.

1.7 (задача 4688, решение Виктора 02.12.2026 ~01:15–01:25 «обновляет только сервер, сама себя не трогает,
держит прошлую версию Recovery Lab для отката») — версии Recovery Lab на станции, rlab.py:
POST /rlab/release?ref=&sha256=&activate=1 — архив версии от сервера (репозиторий закрытый, станция сама
его не скачает); POST /rlab/activate {ref} — сделать текущей; POST /rlab/rollback — вернуться на прошлую;
GET /rlab — что стоит, что лежит рядом, журнал выкаток; в /health появилось `rlab`. Построитель листинга
берётся из текущей версии, а `listing_tool` из agent.ini остаётся запасным путём. Код САМОЙ станции агент
только складывает (POST /station/release) — применяет его station_update.py: то, что обновляет, само себя
не обновляет.

1.9 (задача 4820) — руки станции: POST /hands/<действие> и GET /hands/<id>. Агент живёт в служебной сессии
Windows и окнам PC-3000 послать ничего не может, поэтому действия комплекса выполняет помощник Recovery Lab
(`modules/pc3000/hands.py`) в сессии пользователя с наивысшими правами, а агент только кладёт подписанную
заявку в `hands_dir\\in` и забирает ответ из `hands_dir\\out`. В /health появился блок `hands` — по нему видно,
есть ли «руки» на станции. Вместе с этим на станцию вернулась проверка разрешений сервера у /exec (#4570):
её код был в агенте 1.8 (`SaaS SC\\tools\\lab_agent`), а в этот репозиторий при переносе не попал — боевая
LAB-2 на 1.7.1 выполняла команды без разрешения (проба 02.12.2026 ~17:50: /health без `exec_approval`).

1.10.2 (задача 4879) — «станция занята» только по живой работе. Раньше переключение версии держала любая
папка дела с отметкой `running`, и зависшие отметки (LAB-VLAD: K46691 с 20.11, K46749 с 30.11 при живом
исполнителе с `jobs_running: []`) держали каждую выкатку навсегда. Теперь занятость (station_load) — идущий
листинг, дело из `jobs_running` живого исполнителя (свежий пульс или жив его процесс) и отметка, по которой
исполнитель писал не дольше `busy_stale_min` (2 ч) назад; остальное — `stale` в GET /rlab, переключение не держит.

1.10.4 (задача 5306; ветка 15.12, в стволе — с 1.19, сводка 7666) — сколько памяти занимает сам агент: блок `memory`
в `/health` и `/station` (`rss_mb`, `private_mb`, `peak_mb`, `pid`, `uptime_sec`). Повод — индекс дисков раздувал
агента до 8,7 ГБ (1.10.3 это лечит); по блоку сторож станции в Recovery Lab видит утечку раньше, чем она уронит агента.

1.11 (задача 6442; ветка 13.12, в стволе — с 1.19, сводка 7666): выгрузка папки на шару выдачи — штатная и
быстрая. Копирует несколько файлов сразу (`delivery_threads` в agent.ini, по умолчанию 8), кусками во временный `<имя>.lab_part`; в записи копии — файлы, байты,
скорость (`bps`), прогноз (`eta_sec`) и номер строки журнала сервера (`ref`). `POST /delivery/copy {src, ref}` — как
раньше, плюс `ref`; `POST /delivery/copies/<id>/cancel` — отмена (данные клиента не удаляются, убираются только свои
временные файлы). Шару выдачи и учётку присылает сервер — `POST /delivery/setup {root, user, password}`, как корни
(1.7): хранится в `delivery.json` рядом с agent.ini и главнее `delivery_*` из agent.ini; ответ пароля не содержит, в
`/health` — `delivery_setup: {source, root, user, key_fp}` (отпечаток учётки для сверки сервером) и `delivery_probe`
(может ли агент писать в шару из своей сессии). Кнопки «разрешить» этому пути не нужны: он пишет только в шару
выдачи и ничего не запускает, как и прежняя копия.

1.14 (задача 4873; номер 1.10 у ветки занял 4872, слита задачей 6593) — «что открыто» и подъём после
перезагрузки: `GET /opened` и блок `opened` в /health.
Повод: 03.12 LAB-VLAD выпала из сети в 08:18 и вернулась в 13:48, и что на ней было открыто, не знал никто.
Снимок раз в минуту делает помощник Recovery Lab из сессии пользователя (`modules/pc3000/opened.py`) — агент
окон не видит вообще (он в сессии 0: `kernels: []` при открытых окнах) и поэтому только читает его файлы:
`opened_now.json` (что открыто сейчас), `opened-YYYYMMDD.jsonl` (история), `restore_plan.json` (что станция
предлагает поднять по разрешению Виктора) и `restore_state.json` (что поднялось после входа и что нет).
Поднимает PC-3000 не агент, а заявка рук `POST /hands/restore.pc3000 {plan}` — то есть только после нажатия
«Разрешить один раз». Пишущих ручек у `/opened` нет: это чтение.

1.15 (задача 5044; писалась как 1.12 поверх 1.11, перенесена на 1.14) — монитор PC-3000 больше не слепой в служебной сессии. 04.12.2026 ~22:43 `GET /pc3000` на
LAB-VLAD и LAB-2 отдал `kernels: []` при открытом Data Extractor (G:\\46841): агент работает в сессии 0 (`/health`:
who.session = 0), а `EnumWindows` видит только окна своего рабочего стола. Окна снимает помощник Recovery Lab в
сессии пользователя — тот же снимок `opened_now.json`, что отдаёт `/opened` (один обход окон, один файл, один
ритм; отдельного файла у монитора нет). `pc3000mon` читает его, когда своих окон нет и снимок свежий (<= 150 с при
минутном ритме). В ответ `/pc3000` добавлены `source` (agent | helper | none), `blind` (служебная
сессия и свежего снимка нет: пустой `kernels` значит «не вижу», а не «ничего не открыто»),
`helper` и `ports` — по паре «комплекс + порт»: задача, заказ, паспорт, пишет ли. Если снимка нет, но агент
видит процессы ядер (SYSTEM видит `PCKernelPortable3.exe -A:N` и из сессии 0), `/pc3000` отдаёт `procs[]`: какие ядра на
каких портах, без задач. Через `kernels()` это же получают `/disks` (поле `pc3000` у открытой задачи) и запрет
листинга по открытой задаче, которые в сессии 0 тоже ничего не видели.

1.16 (задача 6028, Виктор 09.12.2026 ~16:46: «Открыть папки PC-3000»; ветка 17.12, в стволе — с 1.19, сводка 7666) —
задачи PC-3000 на системном томе серверу на чтение. Задачи, заведённые руками, PC-3000 кладёт в
…\\ACE Lab\\PC-3000*\\Bin\\<задача>, а C: в `data_roots` нет: 09.12 на LAB-2 `/disks` видел 535 таких папок (в т.ч. PC-3000\\Bin\\46762), а `/tree` и `/file` отвечали 400.
Теперь `safe_path` (только `/tree` и `/file`) пускает внутрь папки задачи в Bin, найденном так же, как его находит
индекс (`datapool.pc3000_task_roots`); задача — по признакам индекса (`datapool.is_pc3000_task_dir`). Сам Bin
(программа, настройки, ключи), `!Profiles`, `Repository` и прочее служебное, остальной C: — закрыты. Запись, корзина
и удаление не меняются. `/health` → `pc3000_read` — какие Bin открыты; `pc3000_read = off` в agent.ini — закрыть.

1.17 (задача 6943; 1.16 — ветка 6028) — итог команды сервера не теряется. 17.12.2026 заявка №129 (выгрузка К46768,
24 мин) кончилась на станции, а сервер час ждал ответ на том же соединении и записал «могла успеть выполниться»;
за всё время ни одна команда дольше ~200 с ответа не вернула. Причину показала №140 (15 мин): агент в 12:30:21
записал итог и ответ 200, сервер до 12:30:48 не получил ни байта — ответ, который станция шлёт первой после долгой
тишины, теряется на роутере офиса (агент видит сервер с его адреса), а входящий запрос после 27 мин тишины
проходит (проба 17.12). Keepalive агента держит соединение живым; итог по номеру — запасной путь. Теперь итог каждой `/exec` лежит файлом `exec_results/<номер разрешения>.json` и отдаётся `GET /exec/<номер>`;
`POST /exec {…, "async": true}` отвечает сразу (202), команда идёт до EXEC_ASYNC_MAX_TIMEOUT, а не до часа; на
каждом соединении — TCP keepalive. `/health` говорит об этом полями `exec_result`, `exec_async`,
`exec_max_timeout`, `tcp_keepalive`. Разрешение, подпись и одноразовый номер — те же, что у `/exec` с 1.8.

1.18 (задача 7070; ветка 18.12, в стволе — с 1.19, сводка 7666) — «занята» для выкатки только нашей работой.
Правило Виктора 17.12.2026 ~17:58: работа чужого софта (PC-3000, Data Extractor, Hard Disk Sentinel, R-Studio/DMDE) станцию занятой не делает, их окна никто не
закрывает; занята — когда работает наш Recovery Lab, и то не всегда: обновление, нужное самому делу, — закрыть,
обновить, открыть заново. Теперь `station_load`: дела сессии станции (`op=claude` — смотрит, как читает
PC-3000/DE) — списком `watching`, переключение не держат; помощник рук посреди заявки (`сейчас` в его отметке) —
держит; `for_jobs` у `/rlab/activate` и `/rlab/release?activate=1` — дела, ради которых обновляемся: не держат,
агент кладёт им `restart_release`, исполнитель делает их заново из новой версии (кроме образа носителя и записи
клиенту). После включения агент ждёт прохода сторожа станции из новой версии (`_watch_pass.json`) до 10 мин; сторож
шёл до выкатки и не прошёл после — откат на прошлую, строка `check` в журнале версий, итог в GET /rlab →
`after_activate`.

1.19 (задача 7666, 19.12.2026) — сводка принятых, но не влитых веток агента поверх ствола 1.17.1 (7642, консольные
запуски без окна): выгрузка на шару 1.11 (6442), второй проход обновлятора докладывает новые файлы (4803), память
агента 1.10.4 (5306), задачи PC-3000 в Bin на чтение 1.16 (6028), «занята» только нашей работой 1.18 (7070). Ветки
шли каждая своим номером от разных стволов, поэтому номера 1.10.4–1.18 в этой истории — номера веток, а на станции
всё это впервые стоит вместе с 1.19. Подключение к шаре выдачи (`net use` из 6442) — тоже без окна, как все
консольные запуски с 1.17.1. Подписанный релиз кода станции (4903, «1.12») НЕ сведён — решение №1181 (19.12): он
закрывает станции обновления, пока на каждой нет файла ключа, а у сервера — публикатора подписи (#3824); сводится
отдельно после них. Остаток 5044 («1.12») уже в стволе как 1.15.

1.19.1 (задача 6896, 21.12.2026) — вход Claude станции в `/health`: блок `hands` отдаёт `claude_auth` — итог сторожа
входа Recovery Lab (`station/claude_auth.py`) из отметки помощника рук (`вход-claude` в state.json): ок / истёк /
лимит / нет / не проверен, когда проверено и что сделать человеку. 16.12 вход станции истёк, и узнали об этом только
по упавшему заданию сессии. Старый помощник поля не пишет — `None`. Токена в блоке нет.

1.20 (задача 7262, 20.12.2026) — долгая команда сервера не обрывается перезапуском самого агента. С 1.17 команда идёт
в потоке агента до 12 ч, сервер опрашивает итог по номеру (ворота — #7103). Но обновлятор ставил новую версию агента и
перезапускал его сразу, а «занята» (`station_load`) идущих команд не видела — переключение версии Recovery Lab тоже
их не ждало: многочасовая выгрузка (№129, К46768 — 24 мин; №140, №141 — тот же день) кончалась бы итогом `lost`, и
снова нужна новая заявка и новое «да» Виктора. Теперь агент помнит идущие `/exec` (`exec_running`): они держат
«занята» и видны в `/health` (`exec_running`, `restart_hold` — что оборвёт перезапуск агента: команды сервера и
нажатие рук), обновлятор при непустом `restart_hold` откладывает установку (не дольше UPDATE_HOLD_MAX_SEC), а
`GET /exec/<номер>` у идущей команды отдаёт, сколько она идёт и до какого времени её предел.

1.20.1 (задача 8674, 26.12.2026) — уборка версий Recovery Lab (`rlab.Releases.prune`, зовётся при каждом включении)
больше не портит занятую версию. 24.12 на LAB-VLAD (#7987) она `rmtree`-ом стёрла паспорт и файлы 5f83ebe632f5 и
оборвалась на занятом: папка-обломок, откат на неё — «не прошла проверку» (409), в журнале станции ни строки. Теперь
уборка спрашивает процессы станции (Win32_Process: путь exe и командная строка) и не трогает версию, из папки которой
живёт процесс (копия выдачи К46855 шла из `releases/<sha>` не текущей и не прошлой — задания станции её не видят);
опрос не ответил — не удаляет ничего. Удаляет переименованием в `.trash-<ref>` одним ходом, потом корзину: занятую
папку Windows переименовать не даёт, и версия остаётся целой. Каждая неудача — `prune ok=false` в журнале станции.
Повторный приём той же метки поверх занятой версии её тоже больше не стирает: целую оставляет, обломок — отказ.

1.21 (задача 10419, вместе с 7863; 29.12.2026) — команда кончилась, а процесс, который она запустила, работает.
28.12 заявка №1071 (К46975) запустила две очереди чтения через `Start-Process -RedirectStandardOutput` и через 75 с
вышла, а «идёт команда» висела 24 мин: `communicate()` ждал не программу, а закрытие её вывода, который унаследовал
потомок, и после предела — уже без всякого предела. Исполнителя по таким заявкам не будили, готовое писалось
неудачей. Без перенаправления заявка закрывалась сразу, зато процесс не видел никто: 19.12 выкатка перезапустила
исполнитель LAB-2 посреди прохода по диску К46647. Теперь: ждём саму программу, вывод читают потоки, итог — с
настоящим кодом и полем `left` («запущенный процесс остался работать», номера); живые потомки заявки — отдельным
списком `/health → exec_left`, держат «занята» и `restart_hold`, пока читают или пишут, и перестают, как кончились.
Потомков даёт задание Windows (Job Object), в которое программа кладётся до первой своей команды; агент их не
снимает. Список переживает перезапуск агента (`exec_left.json`).
Там же — две гонки журнала итогов: опрос сервера, попавший на запись итога, получал «не читается» или срывал саму
запись, а вопрос сразу после «принято» — 404; оба ответа сервер читает как неудачу заявки.

1.23 (задача 11466, 31.12.2026) — молчащий клиент больше не запирает приём соединений. 30.12 LAB-VLAD 9 минут не
отвечала серверу (каждый новый запрос — таймаут соединения), хотя работала и отдавала уже начатый файл; похоже на
26.12 (9333). В TLS был обёрнут слушающий сокет, поэтому рукопожатие шло внутри accept() — в единственном цикле
приёма и без предела времени: кто открыл соединение и замолчал, держал всех. Теперь рукопожатие — в потоке клиента
(`AgentServer`), с пределом, после разбора запроса предел снят; очередь ожидания — LISTEN_BACKLOG. Несостоявшиеся
рукопожатия — строкой в журнал и блоком `/health → connections`. По адресу до рукопожатия не отсекаем: роутер офиса
подставляет свой адрес всем, а по ответу 403 сервер узнаёт, что у станции устарел `allow_ips`.
Там же — корень без тома (LAB-2, `M:\\`: буква есть, тома нет, WinError 87) ронял /health в 500 и уронил бы запуск
агента: теперь это «корня нет» с причиной (`root_state`).

1.24 (задача 9340, вместе с 9333; 31.12.2026) — у /health и /rlab нет предела времени. 26.12 и 31.12 LAB-VLAD, 31.12
LAB-2 (карта в USB-ридере, `M:\\` отвечает «timeout»): /station отвечал за секунды, а /health молчал минуты — и обновлятор
спрашивает его до и после установки (5 с на попытку; не ответил за 60 с — откатывает версию). Любая из проверок
ответа (resolve и exists по корням данных, замок папок PC-3000, шара выдачи, занятость, git) могла держать весь ответ.
Теперь каждая — в своём потоке (`run_bounded`), все разом, общий срок /health — HEALTH_DEADLINE (меньше 5 с обновлятора).
Не успела — поле ответа `late: ["не успел: <что>"]` и строка в журнал с названием проверки и сроком; когда висевшая
проверка всё-таки кончилась — вторая строка «шла N с». Проверка, что ещё висит, второй поток не заводит (иначе на
тормозящем диске копились бы потоки). «Не знаем» не читается как «свободно»: `restart_hold` при срыве — «не успел: …»
(обновлятор откладывает установку), `/rlab → busy` — так же; для ответа без решений (hands, opened, delivery…) отдаётся
последнее удачное значение. Корни: resolve с кэшем на ROOTS_RESOLVE_TTL и пределом, поэтому /tree, /file и запуск агента
(список «корни не найдены» до открытия порта) больше не ждут висящий корень.

1.25 (задача 10265, К46948; 31.12.2026) — `GET /opened` отдаёт `терминалы`: COM-адаптеры станции, свободен или занят, чьей
программой порта, отметка шлейфа. Опись собирает помощник Recovery Lab (`modules/pc3000/comports.py`), агент только передаёт
явный список полей. Делалась как 1.24, номер занял ствол (9340).

1.26 (задача 10072; 31.12.2026) — `GET /opened` отдаёт `диски-хранения`: какие тома наших дисков хранения PC-3000 SAS пропали и
какие есть не так (только чтение, другая буква) — буква, модель, порт, состояние, заказы, подтверждено ли второй описью.
Сверку делает исполнитель Recovery Lab (`modules/pc3000/storagedisks.py`), агент передаёт явный список полей без времени и
серийников. Делалась как 1.25, номер мог занять ствол (10265).

1.27 (задача 10305, К46948; 01.01.2027) — обновляется ли экран станции, в `/health`: блок `hands` отдаёт `screen` — идут ли
часы панели задач, сколько они без перемен и с какого времени. Следит помощник рук (`modules/pc3000/screenclock.py`), агент
только передаёт. Экран стоит — у кнопок PC-3000 нет подсказок, и руки узнают кнопку только запасным путём.

1.28 (задача 10624, 29.12.2026; номер 1.22 к выкатке занял ствол) — опись `/tree` не прячет файлы клиента из корзины. К46975: в H:\\46975_data\\udal_rest
опись показала 1 006 файлов, в отчёте выгрузки их 2 115, и приёмка завела «кто убрал файлы». Не убирал никто: обход
выбрасывал любую папку на «$», а выгрузка удалённого лежит в «_удалённые\\$RECYCLE.BIN\\$R…». Теперь «$…»
пропускается только в корне тома, и пропущенное названо: `skipped_dirs` и `unreadable`. Длинные пути Windows — #5912.
"""

import argparse
import configparser
import hashlib
import hmac
import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import ssl
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Встраиваемый Python на станции (python312._pth) не кладёт папку скрипта в sys.path — без этой строки
# `import screen` падает ModuleNotFoundError (LAB-VLAD 18.11 ~04:35; runner.py лечится так же).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

log = logging.getLogger("lab_agent")

CONFIG: dict = {}
# Файлы отдаём кусками — образы и видео не должны попадать в память целиком.
CHUNK = 1024 * 1024

JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_JSON_BODY = 1024 * 1024              # задание, ответ, сообщение
MAX_SELECTION_BODY = 64 * 1024 * 1024    # .roa на сотни тысяч файлов
MAX_EVENTS_PER_REPLY = 1000
MAX_TEXT = 20_000
SQLITE_MAGIC = b"SQLite format 3\x00"
MAX_JOB_FILES = 20_000
VOLUME_TIMEOUT = 5.0
LOG_TAIL_BYTES = 256 * 1024
MAX_LOG_LINES = 500
_APPEND_LOCK = threading.Lock()

VERSION = "1.28"  # 1.28 — опись /tree не прячет папки «$…» внутри данных (10624); 1.27 — обновляется ли экран станции, в /health (10305); 1.26 — диски хранения PC-3000 SAS в «что открыто»: какие тома пропали и что с программой SAS (10072); 1.25 — COM-терминалы станции в «что открыто»: адаптер, свободен или занят, чьей программой порта (10265, К46948); 1.24 — предел времени у /health, /rlab и корней данных (9340, 9333); 1.23 — рукопожатие TLS в потоке клиента, корень без тома не роняет агента (11466); 1.21 — итог команды по концу программы, её живые потомки — отдельно (10419, 7863); 1.20.1 — уборка версий не портит занятую (8674); 1.20 — идущая команда сервера держит перезапуск и «занята» (7262); 1.19.1 — вход Claude станции в /health (6896); 1.19 = 1.17.1 + сводка 7666: память 1.10.4 (5306), выгрузка на шару 1.11 (6442), updater healed (4803), задачи PC-3000 в Bin 1.16 (6028), «занята» только нашей работой 1.18 (7070); 4903 — ждёт #3824; 1.17.1 — без окна (7642), 1.17 — 6943

DELIVERY_SETUP_FILE = "delivery.json"       # шара и учётка выдачи от сервера (1.11, #6442)

# ── Запуск команд с нашего сервера (1.6, #4279; разрешение — 1.8/#4570, вернулось в 1.9) ──
# Виктор 26.11 ~16:28 на вопрос, что разрешить агенту станции LAB-2: «Любая команда». На Windows 8.1 Claude не
# встаёт, поэтому думает Claude на сервере, а станция исполняет. Включается ТОЛЬКО строкой `exec = on` в agent.ini
# станции: обновлятор везёт этот код на все станции, а без строки ручки нет (404) — LAB-VLAD её не получает молча.
# Защита та же, что у всех ручек: allow_ips + токен + пиннинг сертификата. Каждая команда — строкой в журнал.
#
# #4570. Виктор 01.12 ~16:20: «осторожнее с командной строкой… чтобы в случае чего нам все не угробилось».
# Токена и списка IP недостаточно: их имеет любой код на сервере, в том числе сессия, которая решила «прибраться».
# Поэтому команда исполняется только с РАЗРЕШЕНИЕМ: одноразовый номер (nonce), отпечаток текста команды и подпись.
# Нет разрешения, подпись не сошлась, текст подменили, номер уже использован или срок вышел → 403, команда не
# запускается. Ключ подписи — из токена станции, поэтому новый секрет на станцию ставить не нужно.
# Эти проверки были в агенте 1.8 (`SaaS SC\tools\lab_agent\agent.py`), но в этот репозиторий при переносе кода
# станции не попали, и боевая LAB-2 на 1.7.1 выполняла команды сервера без разрешения вовсе. Сервер при этом
# разрешение выписывал и слал всегда (`dashboard/lab_exec_gate._exec_on_station`) — ломать его нечем.
EXEC_MAX_OUT = 2_000_000          # байт stdout/stderr в ответе; дальше — обрезано, truncated = true
EXEC_MAX_TIMEOUT = 3600           # сек; по истечении дерево процессов убивается (taskkill /T /F)
EXEC_DEFAULT_TIMEOUT = 120

EXEC_USED_FILE = "exec_used.json"
EXEC_APPROVAL_TTL = 300           # сек: разрешение выписывается в момент нажатия и идёт на станцию сразу
# Сколько использованных номеров помним. Старые можно забывать безопасно: срок разрешения — 300 с, и забытый
# номер к тому времени не годен уже по времени выписки.
EXEC_USED_KEEP = 2000
EXEC_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
EXEC_SIGNED_FIELDS = ("nonce", "fingerprint", "issued_at", "by", "request_id")
_EXEC_USED_LOCK = threading.Lock()

# ── Итог команды по номеру разрешения и долгие команды без часового обрыва (1.17, #6943) ──
# 17.12.2026 заявка №129 (extract.py К46768, 24 мин) кончилась на станции в 10:49, а сервер ждал ответ на том же
# соединении до 11:25 и записал «failed — команда могла успеть выполниться»: ответ не дошёл. За всё время ни
# одна команда дольше ~200 с ответа не вернула (№88 — 50 мин, №129 — 24 мин), все короткие пришли. №140 (15 мин)
# показала, где теряется: агент отправил ответ 200 в 12:30:21, сервер не получил ни байта до 12:30:48 — ответ,
# который станция шлёт первой после долгой тишины, пропадает на роутере офиса (входящий запрос после 27 мин тишины
# в пробе проходит: роутер забывает соединение, а ответ станции ему уже не сопоставить). Виктор 17.12 11:38: «…чтобы она не обрывалась на часовом лимите. Такие технические
# сбои решайте сами». Поэтому:
#   • итог каждой команды ложится файлом `exec_results/<номер>.json` рядом с agent.ini, а `GET /exec/<номер>`
#     отдаёт его — итог берётся по факту станции, а не по таймеру сервера, даже если ответ потерялся;
#   • `POST /exec {…, "async": true}` отвечает сразу (202, номер), команда идёт в своём потоке — соединение не
#     висит, и предел у такой команды — EXEC_ASYNC_MAX_TIMEOUT, а не час;
#   • на каждом принятом соединении — TCP keepalive раз в минуту тишины: роутер видит соединение живым и не
#     забывает его, а если оно всё же оборвётся — обе стороны узнают за минуту, а не через час.
EXEC_RESULTS_DIR = "exec_results"
EXEC_RESULTS_KEEP_SEC = 14 * 86400        # сколько хранить итоги команд (журнал агента — 30 дней, это — 14)
EXEC_RESULTS_KEEP = 2000                  # и не больше стольких файлов: как EXEC_USED_KEEP
EXEC_ASYNC_MAX_TIMEOUT = 12 * 3600        # сек; предел команды, на ответ которой сервер не ждёт
TCP_KEEPALIVE_IDLE_MS = 60_000            # первая проба после минуты тишины, дальше — раз в 10 с
TCP_KEEPALIVE_INTERVAL_MS = 10_000
_EXEC_RESULTS_LOCK = threading.Lock()
# 1.20 (#7262): идущие сейчас `/exec` этого процесса агента — номер → {t0, timeout, mode, request_id}. Только в памяти:
# после перезапуска агента команд у него нет (их потоки умерли вместе с ним), а файл итога скажет `lost`.
_EXEC_RUNNING: dict[str, dict] = {}
_EXEC_RUNNING_LOCK = threading.Lock()

# ── Программа кончилась, а её потомок работает (1.21, #10419 и #7863) ──
EXEC_DRAIN_SEC = 2.5                      # программа вышла: столько ждём хвост вывода, если его держит потомок
EXEC_KILL_WAIT_SEC = 15                   # снятие по пределу: столько ждём taskkill и столько же — конца программы
EXEC_LEFT_FILE = "exec_left.json"         # живые потомки заявок: перезапуск агента они переживают, память — нет
EXEC_LEFT_TICK_SEC = 60                   # как часто сторож сверяет, жив ли процесс и двигаются ли его байты
# Потомок держит станцию, пока работает. Ни байта за полчаса — забытое окно или зависшее чтение: не держит.
# Сторож с опросом байты двигает всегда, но по капле: меньше 64 МБ за 12 ч — тоже не чтение носителя.
EXEC_LEFT_IDLE_SEC = 30 * 60
EXEC_LEFT_TRICKLE_SEC = 12 * 3600
EXEC_LEFT_TRICKLE_BYTES = 64 * 1024 * 1024
_EXEC_LEFT: list[dict] = []
_EXEC_LEFT_LOCK = threading.RLock()
_EXEC_LEFT_WATCH: threading.Thread | None = None


def tcp_keepalive(sock, idle_ms: int = TCP_KEEPALIVE_IDLE_MS, interval_ms: int = TCP_KEEPALIVE_INTERVAL_MS) -> bool:
    """Включить TCP keepalive на принятом соединении. False — ОС не дала (ответ уйдёт и так, просто без проб)."""
    import socket
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):                 # Windows: включить, тишина, интервал — в мс
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, int(idle_ms), int(interval_ms)))
        elif hasattr(socket, "TCP_KEEPIDLE"):                      # не Windows — тесты и разработка
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, max(1, int(idle_ms) // 1000))
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, max(1, int(interval_ms) // 1000))
        return True
    except Exception as e:     # зовётся на каждом соединении: что бы ни случилось, запрос обслуживается дальше
        log.debug("keepalive не включён: %s", e)
        return False


def _exec_results_dir() -> Path:
    return Path(CONFIG.get("_config_path") or "agent.ini").resolve().with_name(EXEC_RESULTS_DIR)


def exec_result_path(nonce: str) -> Path | None:
    """Файл итога по номеру разрешения. None — номер не того вида (в путь его не подставляем)."""
    if not EXEC_NONCE_RE.match(str(nonce or "")):
        return None
    return _exec_results_dir() / f"{nonce}.json"


def _utc_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).isoformat(timespec="seconds")


def exec_result_write(nonce: str, rec: dict) -> None:
    """Записать итог атомарно (замена файла): читатель видит либо прежний итог, либо новый — не половину."""
    path = exec_result_path(nonce)
    if path is None:
        return
    with _EXEC_RESULTS_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        # Открытый кем-то файл Windows заменить не даёт. Свои читатели ждут на том же замке, чужому (антивирус) даём
        # закрыть: незаписанный итог сервер прочтёт как «команда идёт» и закроет заявку неудачей (10419).
        for left in range(10, -1, -1):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if not left:
                    raise
                time.sleep(0.1)


def exec_results_prune(now: float | None = None) -> int:
    """Убрать старые итоги: старше EXEC_RESULTS_KEEP_SEC и сверх EXEC_RESULTS_KEEP. → сколько убрано."""
    folder = _exec_results_dir()
    if not folder.is_dir():
        return 0
    now = now if now is not None else time.time()
    files = []
    for p in folder.glob("*.json"):
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            continue
    files.sort(reverse=True)
    gone = 0
    for i, (mtime, p) in enumerate(files):
        if i >= EXEC_RESULTS_KEEP or now - mtime > EXEC_RESULTS_KEEP_SEC:
            try:
                p.unlink()
                gone += 1
            except OSError:
                pass
    return gone


def exec_result_read(nonce: str) -> dict | None:
    """Итог по номеру или None, если файла нет. Итог «идёт» от прошлого процесса агента — «lost»: поток, который
    ждал команду, умер вместе с агентом (обновление, перезапуск), и итога уже не будет."""
    path = exec_result_path(nonce)
    if path is None:
        return None
    try:
        with _EXEC_RESULTS_LOCK:            # чтение посреди замены файла отвечало «не читается» и мешало записи
            text = path.read_text(encoding="utf-8")
        rec = json.loads(text)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        return {"nonce": nonce, "state": "unreadable", "error": f"итог не прочитан: {e}"[:300]}
    if rec.get("state") == "running" and rec.get("agent_pid") != os.getpid():
        rec = dict(rec, state="lost",
                   error="агент перезапускался, пока шла команда: её итог не записан (процесс команды мог "
                         "доработать сам — смотреть по её следам на диске)")
    return rec


def exec_begin(appr: dict, shell: str, cwd: str | None, timeout: int, mode: str) -> dict:
    """Записать команду идущей: в память и файлом «идёт». → начало записи итога. У команды без ожидания ответа
    зовётся ДО «принято»: иначе вопрос сервера сразу следом получал 404 «итога не записала» (10419)."""
    nonce = str(appr.get("nonce") or "")
    base = {"nonce": nonce, "request_id": appr.get("request_id"), "by": appr.get("by"),
            "fingerprint": appr.get("fingerprint"), "shell": shell, "cwd": cwd, "timeout": timeout, "mode": mode,
            "agent_pid": os.getpid(), "agent_version": VERSION, "started": _utc_iso(), "state": "running"}
    with _EXEC_RUNNING_LOCK:
        _EXEC_RUNNING[nonce or f"без номера {id(base)}"] = {
            "nonce": nonce, "t0": time.time(), "timeout": int(timeout), "mode": mode,
            "request_id": appr.get("request_id")}
    try:
        exec_result_write(nonce, base)
    except OSError as e:                   # журнал итогов — помощь, а не условие: команда идёт и без него
        log.warning("итог команды %s не записан на старте: %s", nonce, e)
    return base


def exec_run_recorded(appr: dict, cmd: str, shell: str, cwd: str | None, timeout: int, mode: str,
                      base: dict | None = None) -> dict:
    """Выполнить команду и записать итог в `exec_results/<номер>.json` (сначала «идёт», потом итог).
    → запись итога; поля `run_command` в ней те же, что раньше уходили в ответ /exec."""
    base = base or exec_begin(appr, shell, cwd, timeout, mode)
    nonce = base["nonce"]
    key = nonce or f"без номера {id(base)}"
    try:
        try:
            res = run_command(cmd, shell=shell, cwd=cwd, timeout=timeout, owner=base)
            rec = {**base, **res, "state": "done", "finished": _utc_iso()}
        except Exception as e:
            rec = {**base, "state": "failed", "error": f"{type(e).__name__}: {e}"[:400], "finished": _utc_iso()}
    finally:
        with _EXEC_RUNNING_LOCK:
            _EXEC_RUNNING.pop(key, None)
    try:
        exec_result_write(nonce, rec)
        exec_results_prune()
    except OSError as e:
        log.warning("итог команды %s не записан: %s", nonce, e)
    return rec


def exec_running(now: float | None = None) -> list[dict]:
    """Идущие сейчас команды сервера (1.20, #7262), старшая первой: номер, заявка, как идёт (sync/async), сколько
    секунд идёт, предел и время, к которому агент её снимет сам (`run_command` — taskkill по пределу)."""
    now = time.time() if now is None else now
    with _EXEC_RUNNING_LOCK:
        items = sorted(_EXEC_RUNNING.values(), key=lambda it: it["t0"])
    return [{"nonce": it["nonce"], "request_id": it.get("request_id"), "mode": it.get("mode"),
             "running_sec": max(0, int(now - it["t0"])), "timeout": it["timeout"],
             "deadline": _utc_iso(it["t0"] + it["timeout"])} for it in items]


def exec_load(now: float, busy: list) -> None:
    """Команда сервера посреди выполнения — наша работа (7262): одно «да» Виктора на многочасовую выгрузку не должно
    кончаться итогом `lost` из-за перезапуска агента или смены версии. Держит недолго по построению — агент снимает
    команду по её пределу сам (до EXEC_ASYNC_MAX_TIMEOUT), поэтому `stale` у неё не бывает."""
    for it in exec_running(now):
        busy.append(f"идёт команда сервера (заявка {it['request_id'] or '?'}, {it['mode']}) "
                    f"{it['running_sec'] // 60} мин из {it['timeout'] // 60}, предел до {it['deadline']}")


class _Win:
    """Процессы и задания Windows через ctypes — прототипы своей копии kernel32 (см. `runner_pid_alive`)."""

    BREAKAWAY_OK = 0x800          # кто просит отдельное задание (окна PC-3000, сессия Claude) — получает, как раньше
    CREATE_SUSPENDED = 0x4
    QUERY_LIMITED, SYNCHRONIZE, WAIT_TIMEOUT = 0x1000, 0x00100000, 0x102

    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w
        self.c = c
        self.k = k = c.WinDLL("kernel32", use_last_error=True)
        self.nt = nt = c.WinDLL("ntdll")
        size, ptr = c.c_size_t, c.c_void_p

        class Basic(c.Structure):
            _fields_ = [("ProcTime", c.c_int64), ("JobTime", c.c_int64), ("LimitFlags", w.DWORD), ("MinWs", size),
                        ("MaxWs", size), ("ActiveLimit", w.DWORD), ("Affinity", size), ("Priority", w.DWORD),
                        ("Scheduling", w.DWORD)]

        class Io(c.Structure):
            _fields_ = [(n, c.c_uint64) for n in ("ReadOps", "WriteOps", "OtherOps", "Read", "Write", "Other")]

        class Extended(c.Structure):
            _fields_ = [("Basic", Basic), ("Io", Io), ("ProcMem", size), ("JobMem", size), ("PeakProc", size),
                        ("PeakJob", size)]

        class Entry(c.Structure):
            _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("pid", w.DWORD), ("heap", size),
                        ("module", w.DWORD), ("threads", w.DWORD), ("ppid", w.DWORD), ("prio", w.LONG),
                        ("flags", w.DWORD), ("exe", w.WCHAR * 260)]

        class Ustr(c.Structure):
            _fields_ = [("Length", w.USHORT), ("Max", w.USHORT), ("Buffer", ptr)]

        self.Io, self.Extended, self.Entry, self.Ustr = Io, Extended, Entry, Ustr
        for fn, res, args in (
                (k.CreateJobObjectW, w.HANDLE, (ptr, w.LPCWSTR)),
                (k.SetInformationJobObject, w.BOOL, (w.HANDLE, c.c_int, ptr, w.DWORD)),
                (k.AssignProcessToJobObject, w.BOOL, (w.HANDLE, w.HANDLE)),
                (k.QueryInformationJobObject, w.BOOL, (w.HANDLE, c.c_int, ptr, w.DWORD, ptr)),
                (k.OpenProcess, w.HANDLE, (w.DWORD, w.BOOL, w.DWORD)),
                (k.WaitForSingleObject, w.DWORD, (w.HANDLE, w.DWORD)),
                (k.CloseHandle, w.BOOL, (w.HANDLE,)),
                (k.GetProcessTimes, w.BOOL, (w.HANDLE, ptr, ptr, ptr, ptr)),
                (k.GetProcessIoCounters, w.BOOL, (w.HANDLE, ptr)),
                (k.QueryFullProcessImageNameW, w.BOOL, (w.HANDLE, w.DWORD, w.LPWSTR, ptr)),
                (k.CreateToolhelp32Snapshot, w.HANDLE, (w.DWORD, w.DWORD)),
                (k.Process32FirstW, w.BOOL, (w.HANDLE, ptr)), (k.Process32NextW, w.BOOL, (w.HANDLE, ptr)),
                (nt.NtResumeProcess, c.c_long, (w.HANDLE,)),
                (nt.NtQueryInformationProcess, c.c_long, (w.HANDLE, c.c_int, ptr, w.ULONG, ptr))):
            fn.restype, fn.argtypes = res, args

    # ── задание ──
    def job_new(self):
        """Задание без снятия процессов при закрытии: агент кончился — потомки работают дальше."""
        job = self.k.CreateJobObjectW(None, None)
        if not job:
            raise OSError(f"CreateJobObject: {self.c.get_last_error()}")
        info = self.Extended()
        info.Basic.LimitFlags = self.BREAKAWAY_OK
        if not self.k.SetInformationJobObject(job, 9, self.c.byref(info), self.c.sizeof(info)):
            err = self.c.get_last_error()
            self.k.CloseHandle(job)
            raise OSError(f"SetInformationJobObject: {err}")
        return job

    def job_pids(self, job) -> list[int] | None:
        """Живые процессы задания (и вложенных). None — не ответило: это не «никого нет»."""
        c, room = self.c, 64
        while room <= 65536:
            class Ids(c.Structure):
                _fields_ = [("assigned", c.c_uint32), ("count", c.c_uint32), ("ids", c.c_size_t * room)]
            got = Ids()
            ok = self.k.QueryInformationJobObject(job, 3, c.byref(got), c.sizeof(got), None)
            if ok and got.assigned <= got.count:
                return [int(got.ids[i]) for i in range(got.count)]
            if not ok and c.get_last_error() != 234:         # ERROR_MORE_DATA — список длиннее, взять больше
                return None
            room *= 4
        return None

    # ── процесс ──
    def look(self, pid: int) -> dict | None:
        """Живой процесс: `born` (эпоха), `exe`, `cmd`, `io` (байты и число операций). None — такого уже нет.
        Не открылся (чужой защищённый или как раз завершается) — поля пустые: он есть, но сведений о нём нет."""
        c, k = self.c, self.k
        h = k.OpenProcess(self.SYNCHRONIZE | self.QUERY_LIMITED, False, pid)
        if not h:
            return {"born": None, "exe": "", "cmd": "", "io": None} if c.get_last_error() == 5 else None
        try:
            if k.WaitForSingleObject(h, 0) != self.WAIT_TIMEOUT:
                return None
            t = [c.c_ulonglong() for _ in range(4)]
            born = t[0].value / 1e7 - 11644473600 if k.GetProcessTimes(h, *(c.byref(x) for x in t)) else None
            buf, n = c.create_unicode_buffer(1024), c.c_uint32(1024)
            exe = buf.value if k.QueryFullProcessImageNameW(h, 0, buf, c.byref(n)) else ""
            io = self.Io()
            got = k.GetProcessIoCounters(h, c.byref(io))
            return {"born": born, "exe": exe, "cmd": self._cmdline(h),
                    "io": (io.Read + io.Write + io.Other, io.ReadOps + io.WriteOps + io.OtherOps) if got else None}
        finally:
            k.CloseHandle(h)

    def _cmdline(self, h) -> str:
        """Командная строка процесса (ProcessCommandLineInformation, Windows 8.1+). Не вышло — ''."""
        c, need = self.c, self.c.c_ulong(0)
        self.nt.NtQueryInformationProcess(h, 60, None, 0, c.byref(need))
        if not 0 < need.value < 1 << 20:
            return ""
        buf = c.create_string_buffer(need.value)
        if self.nt.NtQueryInformationProcess(h, 60, buf, need.value, c.byref(need)) != 0:
            return ""
        u = self.Ustr.from_buffer(buf)
        return c.wstring_at(u.Buffer, u.Length // 2) if u.Buffer and u.Length else ""

    def children(self) -> dict[int, list[int]]:
        """Кто чей родитель сейчас: номер родителя → номера детей."""
        c, k, out = self.c, self.k, {}
        snap = k.CreateToolhelp32Snapshot(0x2, 0)
        if not snap or snap == c.c_void_p(-1).value:
            return out
        try:
            e = self.Entry()
            e.dwSize = c.sizeof(e)
            more = k.Process32FirstW(snap, c.byref(e))
            while more:
                out.setdefault(int(e.ppid), []).append(int(e.pid))
                more = k.Process32NextW(snap, c.byref(e))
        finally:
            k.CloseHandle(snap)
        return out


_WIN: _Win | None = None


def _win() -> _Win | None:
    """Общий `_Win`; не Windows — None (тесты и разработка: потомков там не считаем)."""
    global _WIN
    if _WIN is None and os.name == "nt":
        _WIN = _Win()
    return _WIN


def _exec_program(exe: str, cmd: str) -> str:
    """Что за программа — для человека: имя exe и скрипта. Командная строка целиком наружу не идёт: в ней бывают
    ссылки и ключи."""
    name = re.split(r"[\\/]", exe or "")[-1] or "процесс"
    m = re.search(r"""([^\\/"'\s]+\.(?:py|ps1|bat|cmd))(?=["'\s]|$)""", cmd or "", re.IGNORECASE)
    return f"{name} {m.group(1)}" if m else name


def _exec_order(text: str) -> str | None:
    """Номер заказа из командной строки: `--order 46975` или папка `I:/46975_data`. Не нашёлся — None."""
    m = (re.search(r"""--order["'\s=,]+K?(\d{4,6})\b""", text or "", re.IGNORECASE)
         or re.search(r"""[\\/]K?(\d{5})(?=[_\\/"'\s]|$)""", text or "", re.IGNORECASE))
    return m.group(1) if m else None


def _exec_left_find(group: dict) -> dict[int, dict]:
    """Живые процессы заявки: номер → сведения `_Win.look`.

    Задание Windows помнит потомков, даже если их родитель вышел. Задания нет (не создалось или агент
    перезапускался) — от известных живых процессов вниз по родителям. Окно консоли (conhost) не считаем."""
    win = _win()
    if win is None:
        return {}
    known = {p: v.get("born") for p, v in group["procs"].items()}
    looked: dict[int, dict] = {}

    def look(pid: int, born: float | None) -> bool:
        """Жив и тот самый: номер ушедшего процесса Windows отдаёт другой программе."""
        info = win.look(pid)
        if info is None or (born and info["born"] and abs(info["born"] - born) > 1):
            return False
        looked[pid] = info
        return True

    pids = win.job_pids(group["job"]) if group.get("job") else None
    if pids is not None:
        for p in pids:
            look(p, None)                            # в задании чужих нет — сверять рождение незачем
    else:
        # `roots` — программа заявки: она вышла, но её номер занят, пока агент держит её Popen
        todo = [(p, b) for p, b in known.items() if look(p, b)] + list(group["roots"].items())
        kids = win.children()
        while todo:
            parent, born = todo.pop()
            for p in kids.get(parent, ()):
                if p in looked or not look(p, None):
                    continue
                if born and looked[p]["born"] and looked[p]["born"] < born - 1:
                    del looked[p]                    # старше «родителя» — ребёнок прежнего хозяина номера
                    continue
                todo.append((p, looked[p]["born"]))
    return {p: i for p, i in looked.items() if re.split(r"[\\/]", i["exe"])[-1].lower() != "conhost.exe"}


def _exec_left_refresh(now: float) -> list[dict]:
    """Сверить живых потомков всех заявок и движение их байтов. → группы, где ещё кто-то жив."""
    with _EXEC_LEFT_LOCK:
        changed = False
        for g in list(_EXEC_LEFT):
            try:
                live = _exec_left_find(g)
            except Exception as e:             # не прочиталось — это не «кончились»: держим, что знали
                log.warning("процессы заявки %s не прочитаны: %s", g["request_id"] or "?", e)
                continue
            if not live:
                _EXEC_LEFT.remove(g)
                changed = changed or bool(g["procs"])
                if g["job"]:
                    _win().k.CloseHandle(g["job"])
                if g["procs"]:
                    log.info("процессы заявки %s кончились: %s", g["request_id"] or "?", _exec_names(g["procs"]))
                continue
            changed = changed or set(live) != set(g["procs"])
            procs = {}
            for p, info in live.items():
                was = g["procs"].get(p) or {}
                io, old = info["io"], was.get("io")
                if io is None:
                    g["moved_at"] = g["work_at"] = now       # счётчики закрыты: не знаем — значит, держим
                elif io != old:
                    g["moved_at"] = now
                    g["bytes"] += max(0, io[0] - (old[0] if old else 0))
                procs[p] = {"born": info["born"] or was.get("born"), "io": io or old,
                            "program": _exec_program(info["exe"], info["cmd"]) if info["exe"]
                            else was.get("program") or "процесс"}
                g["order"] = g["order"] or _exec_order(info["cmd"])
            g["procs"] = procs
            if g["bytes"] - g["work_bytes"] >= EXEC_LEFT_TRICKLE_BYTES:
                g["work_at"], g["work_bytes"] = now, g["bytes"]
        if changed:
            _exec_left_save()
        return list(_EXEC_LEFT)


def _exec_names(procs: dict[int, dict]) -> str:
    return ", ".join(f"{v['program']} (процесс {p})" for p, v in procs.items())


def _exec_left_path() -> Path:
    return Path(CONFIG.get("_config_path") or "agent.ini").resolve().with_name(EXEC_LEFT_FILE)


def _exec_left_save() -> None:
    """Список живых потомков — на диск. Не записался — не повод терять их в памяти."""
    rows = [{**{k: g[k] for k in ("nonce", "request_id", "order", "since", "moved_at", "work_at")},
             "procs": [{"pid": p, "born": v["born"], "program": v["program"]} for p, v in g["procs"].items()]}
            for g in _EXEC_LEFT if g["procs"]]
    path = _exec_left_path()
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        log.warning("%s не записан: %s", path.name, e)


def exec_left_restore() -> int:
    """После перезапуска агента: потомки прошлых заявок, которые ещё живы. → сколько заявок с живыми."""
    try:
        rows = json.loads(_exec_left_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0
    except (OSError, ValueError) as e:
        log.warning("%s не прочитан: %s", EXEC_LEFT_FILE, e)
        return 0
    now = time.time()
    with _EXEC_LEFT_LOCK:
        for r in rows if isinstance(rows, list) else ():
            try:
                procs = {int(p["pid"]): {"born": p.get("born"), "io": None, "program": str(p.get("program") or "")}
                         for p in r["procs"]}
                _EXEC_LEFT.append({"nonce": r.get("nonce"), "request_id": r.get("request_id"),
                                   "order": r.get("order"), "since": float(r["since"]), "job": None, "roots": {},
                                   "procs": procs, "bytes": 0, "work_bytes": 0,
                                   "moved_at": float(r.get("moved_at") or now),
                                   "work_at": float(r.get("work_at") or now)})
            except (AttributeError, KeyError, TypeError, ValueError) as e:
                log.warning("строка %s не разобралась: %s", EXEC_LEFT_FILE, e)
        left = len(_exec_left_refresh(now))
    if left:
        _exec_left_watch()
    return left


def _exec_left_watch() -> None:
    """Сторож живых потомков: пока они есть, раз в минуту сверяет, кто жив и двигаются ли байты."""
    global _EXEC_LEFT_WATCH

    def loop():
        global _EXEC_LEFT_WATCH
        while True:
            time.sleep(EXEC_LEFT_TICK_SEC)
            with _EXEC_LEFT_LOCK:
                if not _exec_left_refresh(time.time()):
                    _EXEC_LEFT_WATCH = None
                    return

    with _EXEC_LEFT_LOCK:
        if _EXEC_LEFT_WATCH is None:
            _EXEC_LEFT_WATCH = threading.Thread(target=loop, name="exec-left", daemon=True)
            _EXEC_LEFT_WATCH.start()


def _exec_left_add(owner: dict | None, job, proc, born: float, cmd: str, grace: float) -> dict[int, dict]:
    """Программа заявки вышла: остался ли кто-то работать. Остался — в список (держит «занята»), нет — задание
    закрыть. `grace` — сколько подождать тех, кто как раз выходит следом за программой. → живые процессы."""
    now, owner = time.time(), owner or {}
    g = {"nonce": owner.get("nonce"), "request_id": owner.get("request_id"), "order": _exec_order(cmd), "since": now,
         "job": job, "roots": {proc.pid: born}, "bytes": 0, "work_bytes": 0, "moved_at": now, "work_at": now,
         # программа, которую не удалось снять по пределу, сама и есть оставшийся процесс
         "procs": {} if proc.poll() is not None else {proc.pid: {"born": None, "io": None, "program": ""}}}
    with _EXEC_LEFT_LOCK:
        _EXEC_LEFT.append(g)
    end = time.monotonic() + grace
    while any(x is g for x in _exec_left_refresh(time.time())):
        if time.monotonic() >= end:
            with _EXEC_LEFT_LOCK:
                g["roots"] = {}               # дальше номер программы может достаться чужому процессу
                procs = dict(g["procs"])
            _exec_left_watch()
            return procs
        time.sleep(0.1)
    return {}


def exec_left(now: float | None = None) -> list[dict]:
    """Живые процессы, запущенные заявками, чья программа уже вышла (1.21): номер, программа, заказ, с какого
    времени, сколько прочитано и записано, держат ли станцию и почему. Старшие первыми."""
    now = time.time() if now is None else now
    out = []
    for g in sorted(_exec_left_refresh(now), key=lambda x: x["since"]):
        if not g["procs"]:
            continue
        idle, slow = now - g["moved_at"], now - g["work_at"]
        if idle > EXEC_LEFT_IDLE_SEC:
            holds, why = False, f"не читает и не пишет {int(idle // 60)} мин"
        elif slow > EXEC_LEFT_TRICKLE_SEC:
            holds, why = False, (f"за {_age_text(slow)} меньше {EXEC_LEFT_TRICKLE_BYTES >> 20} МБ — похоже на "
                                 f"сторожа, а не на чтение носителя")
        else:
            holds, why = True, (f"держит, пока работает; перестанет через {EXEC_LEFT_IDLE_SEC // 60} мин без чтения "
                                f"и записи или через {EXEC_LEFT_TRICKLE_SEC // 3600} ч почти без них")
        out.append({"request_id": g["request_id"], "nonce": g["nonce"], "order": g["order"],
                    "since": _utc_iso(g["since"]), "running_sec": max(0, int(now - g["since"])),
                    "procs": [{"pid": p, "program": v["program"],
                               "started": _utc_iso(v["born"]) if v["born"] else None}
                              for p, v in g["procs"].items()],
                    "moved_mb": g["bytes"] >> 20, "idle_sec": max(0, int(idle)), "holds": holds, "why": why})
    return out


def exec_left_hold(now: float, busy: list, stale: list) -> None:
    """Процесс, оставленный заявкой, — наша работа (7863): по нему читают диск клиента, и смена версии или
    перезапуск под ним опасны так же, как под заданием исполнителя. Не работает — `stale`: видно, но не держит."""
    for it in exec_left(now):
        who = ", ".join(f"{p['program']} (процесс {p['pid']})" for p in it["procs"])
        text = (f"работает процесс, запущенный заявкой {it['request_id'] or '?'}: {who}"
                f"{', заказ К' + it['order'] if it['order'] else ''}, {it['running_sec'] // 60} мин")
        if it["holds"]:
            busy.append(text)
        else:
            stale.append(f"{text} — {it['why']}: станцию не держит")


def restart_hold(now: float | None = None) -> list[str]:
    """Что оборвёт перезапуск самого агента (1.20, #7262) — его спрашивает обновлятор перед установкой: идущие
    команды сервера (их потоки живут в процессе агента), процессы, оставленные заявками (1.21: остановку задачи
    планировщика они переживают — проба 29.12, Windows 10, — но их вывод в трубу агента оборвался бы), листинги, которые агент запустил сам и ведёт (переживёт ли
    их процесс перезапуск агента, не проверялось — ждём), и помощник рук посреди нажатия (обновлятор перезапускает и
    его). Дела исполнителя здесь не названы: исполнитель — своя задача планировщика, обновлятор агента её не трогает."""
    now = time.time() if now is None else now
    hold: list[str] = []
    exec_load(now, hold)
    exec_left_hold(now, hold, [])
    if LISTINGS is not None:
        try:
            hold += [f"идёт листинг {it.get('id')}" for it in LISTINGS.list() if it.get("running")]
        except OSError as e:
            log.warning("не прочитать идущие листинги (%s)", e)
    hands_load(now, hold, [])
    return hold


def exec_enabled() -> bool:
    return str(CONFIG.get("exec", "")).strip().lower() in ("on", "true", "1", "yes")


def station_who() -> dict:
    """Кем работает агент. По этому видно, хватает ли ему прав ставить задачи планировщика —
    без этого приходилось звать человека на станцию (задача 4872). Только чтение."""
    out = {"user": os.environ.get("USERNAME") or None,
           "domain": os.environ.get("USERDOMAIN") or None,
           "session": None, "elevated": None, "pid": os.getpid()}
    try:
        import ctypes
        sid = ctypes.c_ulong()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
            out["session"] = int(sid.value)          # 0 — служебная: окон пользователя оттуда не видно
        out["elevated"] = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception as e:                           # не та ОС, нет прав на запрос — не повод падать
        out["error"] = str(e)[:200]
    return out


def ensure_ready(path: str) -> dict:
    """Довести agent.ini до рабочего состояния без человека на станции (задача 4872).

    Решение Виктора 03.12.2026 ~16:15: «может, так же кнопкой, как на Lab 2, нажму, пускай всё
    работает» — ручной шаг на станции заменён доставкой. Дописываются ровно две строки, и только
    если их нет:

      exec = on       иначе ворота сервера до станции не доходят вовсе: `/exec` отвечает 404, и
                      кнопка «Разрешить один раз» сгорает впустую (так было на LAB-VLAD 03.12);
      hands_secret    секрет канала «агент → помощник»; без него ручки `/hands` тоже 404.

    Защита от этого не слабеет: каждая команда всё равно идёт только с разрешением сервера, и
    подпись разрешения проверяет `check_approval` — кнопку держит Виктор, а не станция.

    Уже заданное значение не перезаписываем: решение владельца сильнее нашего умолчания.
    Файл правим текстом, а не configparser-ом: иначе из agent.ini пропали бы все пояснения.
    """
    out: dict = {}
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        log.warning("agent.ini не прочитан (%s) — exec и hands_secret не проверяю", e)
        return out
    add = {}
    if not re.search(r"(?mi)^\s*exec\s*=", text):
        add["exec"] = "on"
    if not re.search(r"(?mi)^\s*hands_secret\s*=", text):
        add["hands_secret"] = secrets.token_urlsafe(32)
    if not add:
        return out
    lines = text.splitlines(keepends=True)
    where = next((i + 1 for i, line in enumerate(lines) if line.strip().lower() == "[agent]"), None)
    if where is None:
        log.warning("в agent.ini нет секции [agent] — ничего не меняю")
        return out
    block = ["%s = %s\n" % (k, v) for k, v in add.items()]
    bak = p.with_name(p.name + ".before-4872.bak")
    try:
        if not bak.exists():
            bak.write_text(text, encoding="utf-8")
        p.write_text("".join(lines[:where] + block + lines[where:]), encoding="utf-8")
    except OSError as e:
        log.warning("agent.ini не записан (%s) — работаю как раньше", e)
        return out
    check = configparser.ConfigParser()
    if not check.read(str(p), encoding="utf-8") or "agent" not in check:
        p.write_text(text, encoding="utf-8")         # битый конфиг хуже ненастроенного
        log.warning("agent.ini после правки не читается — вернул прежний файл")
        return out
    for key, value in add.items():
        CONFIG[key] = value                          # действует сразу, второй перезапуск не нужен
    out = {k: (v if k == "exec" else "задан") for k, v in add.items()}   # секрет в журнал не пишем
    log.info("agent.ini доведён до рабочего состояния (4872): %s; копия прежнего — %s",
             ", ".join("%s=%s" % kv for kv in out.items()), bak.name)
    return out


def exec_key() -> bytes:
    """Ключ подписи разрешений. Выводится из токена станции, а не равен ему: токен ходит в каждом запросе,
    а ключ не покидает станцию и сервер."""
    return hmac.new((CONFIG.get("token") or "").encode("utf-8"), b"lab-exec-approval-v1", hashlib.sha256).digest()


def cmd_fingerprint(cmd: str, shell: str, cwd: str | None) -> str:
    """Отпечаток ровно того, что выполнится. Разрешение привязано к нему — подменить текст команды после
    нажатия нельзя: отпечаток не сойдётся."""
    body = "\n".join([(shell or "cmd").strip().lower(), (cwd or "").strip(), cmd or ""])
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def approval_signature(appr: dict) -> str:
    payload = json.dumps({k: appr.get(k) for k in EXEC_SIGNED_FIELDS},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(exec_key(), payload, hashlib.sha256).hexdigest()


def _exec_used_path() -> Path:
    return Path(CONFIG.get("_config_path") or "agent.ini").resolve().with_name(EXEC_USED_FILE)


def _exec_used_load() -> list:
    try:
        got = json.loads(_exec_used_path().read_text(encoding="utf-8"))
        return [x for x in (got.get("used") or []) if isinstance(x, list) and len(x) == 2]
    except FileNotFoundError:
        return []
    except Exception as e:
        # Файл потерян или испорчен — считаем, что ничего не использовано: иначе станция встанет совсем.
        # Защита от повтора остаётся на сервере (одна заявка — одно разрешение) и в сроке (TTL).
        log.warning("список использованных разрешений не прочитан (%s) — начинаю с пустого", e)
        return []


def exec_nonce_used(nonce: str) -> bool:
    """Был ли этот номер уже предъявлен. Читает файл, поэтому видит и номера до перезапуска агента."""
    return any(x[0] == nonce for x in _exec_used_load())


def exec_use_nonce(nonce: str, now: float | None = None) -> bool:
    """Отметить номер использованным. False — уже был (повтор того же разрешения). Отметка ставится ДО
    запуска команды: упавшая посреди работы команда второй раз не пойдёт."""
    ts = int(now if now is not None else time.time())
    with _EXEC_USED_LOCK:
        used = _exec_used_load()
        if any(x[0] == nonce for x in used):
            return False
        used.append([nonce, ts])
        used = used[-EXEC_USED_KEEP:]
        path = _exec_used_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"used": used}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    return True


def check_approval(appr: dict, cmd: str, shell: str, cwd: str | None, now: float | None = None) -> str:
    """Годно ли разрешение сервера. Пустая строка — годно; иначе причина отказа (её же видит человек).
    Номер здесь не расходуется: сначала проверяем всё, тратим — перед запуском."""
    if not isinstance(appr, dict) or not appr:
        return "разрешения нет"
    nonce = str(appr.get("nonce") or "")
    if not EXEC_NONCE_RE.match(nonce):
        return "номер разрешения не в том виде"
    if not (CONFIG.get("token") or ""):
        return "у станции нет токена — проверить подпись нечем"
    try:
        issued = int(appr.get("issued_at") or 0)
    except (TypeError, ValueError):
        return "время выписки не число"
    age = int(now if now is not None else time.time()) - issued
    if issued <= 0 or age > EXEC_APPROVAL_TTL or age < -60:
        return f"срок разрешения вышел (выписано {age} с назад, годно {EXEC_APPROVAL_TTL} с)"
    want = cmd_fingerprint(cmd, shell, cwd)
    if str(appr.get("fingerprint") or "") != want:
        return "разрешение выдано на другую команду"
    if not hmac.compare_digest(str(appr.get("signature") or ""), approval_signature(appr)):
        return "подпись не сошлась"
    if exec_nonce_used(nonce):
        return "разрешение уже использовано"
    return ""


# ── Руки станции: заявки помощнику PC-3000 (1.9, задача 4820) ──
# Агент работает задачей «вне входа» — служебная сессия Windows (сессия 0). Рабочего стола пользователя оттуда
# не видно, и окнам PC-3000 (они от администратора) ничего не послать: мешает защита Windows UIPI. Поэтому
# действия комплекса выполняет помощник Recovery Lab (`modules/pc3000/hands.py`) в сессии пользователя с
# наивысшими правами, а общение — папкой-очередью: файл в папке ни сессией, ни уровнем прав не ограничен.
#
# Чего агент НЕ делает:
#   • не решает, можно ли действие: белый список и запреты — `catalog.py` + `guard.check` на станции. Второго
#     списка здесь нет специально, иначе списки разошлись бы;
#   • не передаёт ни `hwnd` окна, ни ID пункта меню, ни путь скрипта: hwnd и ID меняются от запуска к запуску
#     (в живых окнах 63 из 254 ID означают разные пункты), а скрипт помощник берёт из своей папки. По сети —
#     только номер порта и текст пути пункта меню;
#   • не выписывает разрешений: их выдаёт сервер после нажатия Виктора, агент их только проверяет (он один
#     знает токен станции) — поэтому помощник второй проверки подписи сервера не делает.
HANDS_PROTOCOL = 1                       # версия протокола очереди; та же у помощника (`hands.PROTOCOL`)
HANDS_DEFAULT_DIR = r"%ProgramData%\rlab\pc3000\hands"
HANDS_IN = "in"
HANDS_OUT = "out"
HANDS_STATE_FILE = "state.json"
HANDS_ALIVE_SEC = 60                     # отметка помощника старше — «рук» на станции считаем нет
#: Номер заявки заодно становится именем файла, поэтому ни путей, ни точек (как `hands.ID_RE`).
HANDS_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
#: Вид имени действия — это написание, а не разрешение: решает всё равно `guard.check` по `catalog.ACTIONS`.
HANDS_ACTION_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}(\.[a-z][a-z0-9_]{1,30}){0,2}$")
#: «Оболочка» в отпечатке разрешения: отличает заявку рук от командной строки, чтобы разрешение, выписанное
#: на команду, нельзя было предъявить рукам (и наоборот).
HANDS_SHELL = "hands"
#: Эти параметры по сети не принимаются совсем (см. выше). `hwnd` помощник отвергает и сам, но лучше отказать
#: до записи заявки: иначе номер разрешения сгорел бы зря.
HANDS_NET_FORBIDDEN = ("hwnd", "script")


def hands_secret() -> str:
    """Секрет канала «агент → помощник». Пусто — ручек рук нет (404): подписать заявку нечем."""
    return str(CONFIG.get("hands_secret") or "").strip()


def hands_enabled() -> bool:
    return bool(hands_secret())


def hands_dir() -> Path:
    """Корень очереди заявок. Ту же папку вычисляет помощник (настройка `pc3000_hands_dir`)."""
    return Path(os.path.expandvars(str(CONFIG.get("hands_dir") or HANDS_DEFAULT_DIR)))


def hands_cmd_text(action: str, params: dict | None) -> str:
    """То, на что сервер выписывает разрешение: действие и его параметры одной строкой, в одном и том же виде.
    Отпечаток считает та же `cmd_fingerprint`, что и для команд, — значит и срок, и подпись, и одноразовость
    у рук ровно те же (`shell` = «hands»)."""
    body = json.dumps(dict(params or {}), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{action}\n{body}"


def hands_sign(request: dict) -> str:
    """Подпись заявки: HMAC-SHA256 от всех полей, кроме самой подписи. Канон — тот же, что у помощника
    (`hands.canonical`): без него подпись не сошлась бы из-за порядка ключей или пробелов."""
    body = {k: v for k, v in dict(request).items() if k != "подпись"}
    payload = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(hands_secret().encode("utf-8"), payload, hashlib.sha256).hexdigest()


def hands_request(action: str, params: dict | None, appr: dict, *, engineer_who: str = "", actor: str = "",
                  ident: str | None = None, now: datetime | None = None) -> dict:
    """Собрать подписанную заявку помощнику. Поля — русскими именами: их ждёт `hands.check_request`."""
    request = {
        "протокол": HANDS_PROTOCOL,
        # Номер — шестнадцатеричный, а не token_urlsafe: он попадает в имя файла, в URL и в команду
        # `cli.py hands result <id>`, а номер, начинающийся с дефиса, командная строка примет за ключ.
        "id": ident or secrets.token_hex(9),
        "время": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "действие": action,
        "параметры": dict(params or {}),
        "разрешение": {"nonce": str(appr.get("nonce") or ""), "кто": str(appr.get("by") or ""),
                       "когда": str(appr.get("issued_at") or "")},
        "да-инженера": str(engineer_who or ""),
        "кто": str(actor or "сервер"),
    }
    request["подпись"] = hands_sign(request)
    return request


def hands_put(request: dict) -> Path:
    """Положить заявку в `in/` через .tmp + переименование: помощник не должен прочитать кусок файла."""
    folder = hands_dir() / HANDS_IN
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{request['id']}.json"
    write_atomic(path, json.dumps(request, ensure_ascii=False).encode("utf-8"))
    return path


def hands_answer(ident: str) -> dict | None:
    """Ответ помощника по номеру заявки или None, пока его нет."""
    try:
        got = json.loads((hands_dir() / HANDS_OUT / f"{ident}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def hands_queue() -> int | None:
    """Сколько заявок ждёт помощника прямо сейчас. Считаем сами по папке: отметка помощника может быть
    и лежалой, а очередь важна именно текущая. Папки нет — заявок нет (0); None — папку не прочитать."""
    folder = hands_dir() / HANDS_IN
    if not folder.is_dir():
        return 0
    try:
        return sum(1 for p in folder.iterdir() if p.suffix == ".json")
    except OSError as e:
        log.warning("очередь рук не прочитана (%s)", e)
        return None


def _age_sec(when) -> int | None:
    """Сколько секунд назад поставлена отметка времени (ISO). None — время не разобралось."""
    try:
        stamp = datetime.fromisoformat(str(when))
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return int((datetime.now(timezone.utc) - stamp).total_seconds())


_STARTED_AT = time.time()


def _mb(num) -> float:
    return round(float(num) / (1024 * 1024), 1)


def _memory_windows() -> dict:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):                       # PROCESS_MEMORY_COUNTERS_EX
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    kernel.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    c = Counters()
    c.cb = ctypes.sizeof(c)
    if not kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(c), c.cb):
        raise OSError("GetProcessMemoryInfo: код %s" % ctypes.get_last_error())
    return {"rss_mb": _mb(c.WorkingSetSize), "peak_mb": _mb(c.PeakWorkingSetSize), "private_mb": _mb(c.PrivateUsage)}


def _memory_proc() -> dict:
    vals = {}
    with open("/proc/self/status", encoding="ascii", errors="replace") as f:
        for line in f:
            key, _, rest = line.partition(":")
            if key in ("VmRSS", "VmHWM", "VmData"):
                vals[key] = int(rest.split()[0]) * 1024          # kB
    return {"rss_mb": _mb(vals["VmRSS"]), "peak_mb": _mb(vals["VmHWM"]), "private_mb": _mb(vals["VmData"])}


def process_memory() -> dict:
    """Блок `memory` в /health и /station: сколько памяти занимает сам агент (задача 5306).

    `rss_mb` — рабочий набор процесса сейчас, `peak_mb` — его пик с запуска, `private_mb` — выделенная
    процессом (коммит: её Windows не урезает под давлением, в отличие от рабочего набора; 05.12 замер
    3,6 ГБ → 0,4 ГБ за минуты не был освобождением). `uptime_sec` — чтобы рост читался во времени.

    Только стандартная библиотека. Замер не должен ронять /health: по нему обновлятор решает, что версия
    встала (`updater.install_update`), поэтому при сбое — `error` и пустые числа, а не исключение."""
    out = {"rss_mb": None, "peak_mb": None, "private_mb": None, "pid": os.getpid(),
           "uptime_sec": int(time.time() - _STARTED_AT)}
    try:
        out.update(_memory_windows() if os.name == "nt" else _memory_proc())
    except Exception as e:
        log.warning("память агента не измерена: %s", e)
        out["error"] = str(e)[:200]
    return out


def hands_health() -> dict:
    """Блок `hands` в /health: есть ли «руки» на станции и чем они заняты. Секретов здесь нет — /health
    отвечает и с loopback, а сам секрет виден только как «задан/не задан».

    Набор полей всегда один и тот же, даже когда помощника нет: сервер читает ответ по именам, и пропавшее
    поле стоило бы ему исключения там, где надо просто показать «рук на станции нет»."""
    try:
        return _hands_health()
    except Exception as e:
        # /health роняет больше, чем кажется: по нему обновлятор решает, что версия встала, и иначе откатывает
        # агента (`updater.install_update`). Руки — не повод откатить станцию: говорим про них ошибкой в блоке.
        log.warning("состояние рук не прочитано: %s", e)
        return {"enabled": hands_enabled(), "dir": str(CONFIG.get("hands_dir") or HANDS_DEFAULT_DIR),
                "protocol": HANDS_PROTOCOL, "secret_set": hands_enabled(), "queue": None, "alive": False,
                "age_sec": None, "session": None, "elevated": None, "pid": None, "host": None,
                "queue_seen": None, "last_request": None, "done_since_start": None,
                "hands_protocol": None, "hands_secret_set": None, "claude_auth": None, "screen": None,
                "error": str(e)[:200]}


def _hands_health() -> dict:
    try:
        was = json.loads((hands_dir() / HANDS_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        was = None
    if not isinstance(was, dict):
        # Помощника на станции нет или он ни разу не отмечался: так и говорим, а не «наверное живой».
        was = {}
    age = _age_sec(was.get("время")) if was else None
    return {
        "enabled": hands_enabled(),
        "dir": str(hands_dir()),
        "protocol": HANDS_PROTOCOL,
        "secret_set": hands_enabled(),
        "queue": hands_queue(),
        "alive": age is not None and age <= HANDS_ALIVE_SEC,
        "age_sec": age,
        "session": was.get("сессия"),                     # 0 — служебная: окон пользователя оттуда не видно
        "elevated": was.get("права-администратора"),      # без повышения окна PC-3000 не отвечают на нажатия
        "pid": was.get("pid"),
        "host": was.get("хост"),
        "queue_seen": was.get("в-очереди"),               # что видел помощник на своём последнем круге
        "last_request": was.get("последняя-заявка"),
        "done_since_start": was.get("выполнено-за-запуск"),
        "hands_protocol": was.get("протокол"),
        "hands_secret_set": was.get("секрет-задан"),
        # вход Claude для сессий по заданиям (#6896): итог сторожа входа Recovery Lab (`station/claude_auth.py`
        # `health`) — ок / истёк / лимит / нет / не проверен и что сделать человеку. Токена там нет. Старый
        # помощник поля не пишет — None, «не знаем», а не «вход есть».
        "claude_auth": was.get("вход-claude") if isinstance(was.get("вход-claude"), dict) else None,
        # обновляется ли экран станции (#10305): помощник следит за часами панели задач. {"обновляется": да / нет /
        # null — не знает, "без-перемен-сек", "с"}. Стоит экран — подсказок у кнопок PC-3000 нет. Старый помощник
        # поля не пишет — None.
        "screen": was.get("экран") if isinstance(was.get("экран"), dict) else None,
    }


# ── Что открыто на станции и подъём после перезагрузки (1.14, задача 4873) ──
# Агент здесь только читатель: снимок делает помощник Recovery Lab из сессии пользователя, потому что
# рабочего стола из служебной сессии не видно. Сервер по этим полям показывает в карточке станции «что
# открыто сейчас» и «что было перед последней перезагрузкой», а подъём PC-3000 идёт заявкой рук с
# разрешением Виктора — отдельной ручки «поднять» у агента нет намеренно.
OPENED_DEFAULT_DIR = r"%ProgramData%\rlab\pc3000\opened"
OPENED_NOW_FILE = "opened_now.json"
OPENED_PLAN_FILE = "restore_plan.json"
OPENED_STATE_FILE = "restore_state.json"
OPENED_PREFIX, OPENED_SUFFIX = "opened-", ".jsonl"
OPENED_FRESH_SEC = 180                   # снимок старше — «снимки не идут» (помощник пишет раз в минуту)
OPENED_MAX_HISTORY = 500                 # сколько снимков истории отдаём за один запрос
OPENED_MAX_DAYS = 31


def opened_dir() -> Path:
    """Папка снимков. Ту же папку вычисляет помощник (настройка `pc3000_opened_dir`)."""
    return Path(os.path.expandvars(str(CONFIG.get("opened_dir") or OPENED_DEFAULT_DIR)))


def _opened_json(name: str):
    try:
        got = json.loads((opened_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def opened_history(limit: int = 50, days: int = 3) -> list[dict]:
    """Снимки из истории, от старых к новым. Файл на сутки, строка на снимок."""
    folder = opened_dir()
    try:
        names = sorted(p for p in os.listdir(folder)
                       if p.startswith(OPENED_PREFIX) and p.endswith(OPENED_SUFFIX))
    except OSError:
        return []
    rows: list[dict] = []
    for name in names[-max(1, min(days, OPENED_MAX_DAYS)):]:
        for rec in read_jsonl(folder / name):
            rows.append(rec)
    return rows[-max(1, min(limit, OPENED_MAX_HISTORY)):]


def opened_before_reboot(current: dict | None = None, rows: list[dict] | None = None) -> dict | None:
    """Последний снимок ПРОШЛОЙ загрузки Windows — то, что было открыто перед перезагрузкой.

    Загрузка сравнивается не по часам, а по `работает-секунд` из снимка: служба времени подводит часы
    станции, и посчитанное начало загрузки от этого ползёт (тот же расчёт, что в `opened.same_boot`).
    """
    rows = rows if rows is not None else opened_history(limit=OPENED_MAX_HISTORY, days=OPENED_MAX_DAYS)
    current = current if current is not None else _opened_json(OPENED_NOW_FILE)
    if not rows:
        return None
    if current is None:
        current = rows[-1]
    now_boot = _boot_stamp(current)
    if now_boot is None:
        return None
    for snap in reversed(rows):
        was = _boot_stamp(snap)
        if was is not None and abs(was - now_boot) > 180:
            return snap
    return None


def _boot_stamp(snap: dict) -> float | None:
    uptime = (snap or {}).get("работает-секунд")
    when = (snap or {}).get("время")
    if not uptime or not when:
        return None
    try:
        stamp = datetime.strptime(str(when), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return stamp.timestamp() - float(uptime)


def _opened_counts(snap: dict | None) -> dict:
    snap = snap or {}
    return {"pc3000": len(snap.get("pc3000") or []), "programs": len(snap.get("программы") or []),
            "claude": len([c for c in snap.get("claude") or [] if c.get("session-id")]),
            "de_tasks": len(snap.get("задачи-de") or [])}


def opened_health() -> dict:
    """Блок `opened` в /health: идут ли снимки, что открыто сейчас, ждёт ли разрешения подъём.

    Как и у рук, набор полей один и тот же, даже когда снимков нет: сервер читает ответ по именам.
    """
    try:
        return _opened_health()
    except Exception as e:
        # По /health обновлятор решает, что версия встала (`updater.install_update`): беда со снимками
        # не повод откатывать агента — говорим про неё полем error.
        log.warning("состояние «что открыто» не прочитано: %s", e)
        return {"enabled": False, "dir": str(CONFIG.get("opened_dir") or OPENED_DEFAULT_DIR),
                "at": None, "age_sec": None, "fresh": False, "boot_at": None, "uptime_sec": None,
                "counts": _opened_counts(None), "setup_window": None, "history": None,
                "before_reboot_at": None, "restore": None, "plan": None, "error": str(e)[:200]}


def _opened_health() -> dict:
    snap = _opened_json(OPENED_NOW_FILE)
    state = _opened_json(OPENED_STATE_FILE)
    plan = _opened_json(OPENED_PLAN_FILE)
    age = _age_sec((snap or {}).get("время")) if snap else None
    before = opened_before_reboot(snap)
    return {
        "enabled": snap is not None,
        "dir": str(opened_dir()),
        "at": (snap or {}).get("время"),
        "age_sec": age,
        # снимки идут только пока в сессии пользователя работает помощник: вошли в Windows — идут
        "fresh": age is not None and age <= OPENED_FRESH_SEC,
        "boot_at": (snap or {}).get("загрузка"),
        "uptime_sec": (snap or {}).get("работает-секунд"),
        "counts": _opened_counts(snap),
        # окно Windows «Вы почти закончили настройку ПК» закрывает рабочий стол: пока оно висит,
        # поднимать нечего, и человеку надо сказать это сразу, а не «ничего не поднялось»
        "setup_window": ((snap or {}).get("окно-настройки-windows") or {}).get("заголовок"),
        "history": _opened_history_size(),
        "before_reboot_at": (before or {}).get("время"),
        "restore": None if not state else {
            "at": state.get("время"), "verdict": state.get("вердикт"), "note": state.get("примечание"),
            "restored": len([d for d in state.get("поднято-самим") or []
                             if d.get("вердикт") == "поднято"]),
            "failed": len([d for d in state.get("поднято-самим") or []
                           if d.get("вердикт") == "не-вышло"]),
            "pc3000_verdict": state.get("вердикт-pc3000"), "plan_done": state.get("план-выполнен")},
        # что станция предлагает поднять по разрешению Виктора: сервер делает из этого одну карточку
        "plan": None if not plan else {
            "id": plan.get("id"), "at": plan.get("создан"), "was_at": plan.get("снимок-время"),
            "steps": len(plan.get("по-разрешению") or []), "cannot": len(plan.get("нечем") or []),
            "used_at": plan.get("расходован")},
    }


def _opened_short(snap: dict | None) -> dict | None:
    """Снимок без командных строк: порт, задача, программа с открытым файлом, сессии Claude.

    Командные строки нужны только самой станции для подъёма, а в пульсе они раздували бы ответ и
    тащили бы на сервер содержимое чужих команд. Полный снимок отдаётся по `full=1`.
    """
    if not snap:
        return None
    return {
        "время": snap.get("время"), "хост": snap.get("хост"),
        "загрузка": snap.get("загрузка"), "работает-секунд": snap.get("работает-секунд"),
        "окно-настройки-windows": (snap.get("окно-настройки-windows") or {}).get("заголовок"),
        "pc3000": [{k: row.get(k) for k in ("порт", "номер-порта", "вид", "задача", "подпись",
                                            "отвечает", "pid")}
                   for row in snap.get("pc3000") or []],
        "задачи-de": [{k: row.get(k) for k in ("путь", "из", "порт", "открыта-без-закрытия",
                                               "журнал-изменён")}
                      for row in snap.get("задачи-de") or []],
        "программы": [{k: row.get(k) for k in ("имя", "заголовок", "файл", "pid")}
                      for row in snap.get("программы") or []],
        "claude": [{k: row.get(k) for k in ("session-id", "вид", "папка", "remote-control", "pid",
                                            "процессов")}
                   for row in snap.get("claude") or []],
        # COM-терминалы (10265): явный список без времени и счётчиков — сервер считает отпечаток по всему
        # снимку, и лишнее поле заводило бы строку истории на каждый опрос.
        "терминалы": [{**{k: row.get(k) for k in ("com", "адаптер", "вид", "состояние", "почему", "шлейф")},
                       "держит": [{k: h.get(k) for k in ("pid", "комплекс", "порт", "программа")}
                                  for h in row.get("держит") or []]}
                      for row in snap.get("терминалы") or []],
        # Наши диски хранения PC-3000 SAS (10072): какие тома пропали, а какие есть не так. Без времени («с какого
        # часа нет»), серийников и меток — по той же причине, что у терминалов: отпечаток считается по всему снимку.
        "диски-хранения": _storage_short(snap.get("диски-хранения")),
    }


def _storage_short(store: dict | None) -> dict:
    """Диски хранения для пульса: буква, модель, порт, состояние, заказы, подтверждено ли второй описью.
    Снимок старого помощника (до 10072) ключа не знает — пусто."""
    if not isinstance(store, dict) or not store:
        return {}
    def rows(key: str) -> list[dict]:
        return [{"буква": r.get("letter"), "модель": r.get("model"), "порт": r.get("port"),
                 "состояние": r.get("state"), "заказы": r.get("orders") or [], "подтверждён": bool(r.get("confirmed"))}
                for r in store.get(key) or [] if isinstance(r, dict)]
    return {"программа": store.get("программа") or "", "примечание": store.get("примечание") or "",
            "пропали": rows("пропали"), "не-так": rows("не-так")}


def _opened_restore_short(state: dict | None) -> dict | None:
    """Итог подъёма без командных строк: что поднялось, что нет и почему."""
    if not state:
        return None
    out = {k: v for k, v in state.items() if k not in ("поднято-самим", "план")}
    out["поднято-самим"] = [{k: row.get(k) for k in ("вид", "что", "вердикт", "почему", "pid",
                                                     "session-id", "папка", "файл")}
                            for row in state.get("поднято-самим") or []]
    out["план"] = _opened_plan_short(state.get("план"))
    return out


def _opened_plan_short(plan: dict | None) -> dict | None:
    """План подъёма для сервера: шаги PC-3000 и «нечем поднять» — без команд того, что станция
    поднимает сама (их сервер не нажимает, а командные строки чужих программ ему не нужны)."""
    if not plan:
        return None
    out = {k: v for k, v in plan.items() if k != "сами"}
    out["сами"] = len(plan.get("сами") or []) if isinstance(plan.get("сами"), list) else plan.get("сами")
    return out


def _opened_history_size() -> dict:
    folder = opened_dir()
    try:
        names = [p for p in os.listdir(folder)
                 if p.startswith(OPENED_PREFIX) and p.endswith(OPENED_SUFFIX)]
    except OSError:
        return {"days": 0, "bytes": 0}
    total = 0
    for name in names:
        try:
            total += (folder / name).stat().st_size
        except OSError:
            continue
    return {"days": len(names), "bytes": total}


def _decode_out(b: bytes) -> str:
    """Вывод консоли: PowerShell мы просим писать UTF-8, cmd пишет в OEM-кодировке (cp866 у русской Windows)."""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("cp866", "replace")


class _OutPipe:
    """Вывод программы в своём потоке: хранит начало (EXEC_MAX_OUT), остальное считает и выбрасывает.

    Читает до закрытия, даже когда итог уже отдан: трубу мог унаследовать потомок, и закрытая с нашей стороны
    труба уронила бы его на первой же записи — посреди чтения диска клиента."""

    def __init__(self, pipe):
        self.pipe, self.buf, self.total = pipe, bytearray(), 0
        self.done = False                       # итог отдан: копить больше незачем
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._read, name="exec-out", daemon=True)
        self.thread.start()

    def _read(self):
        try:
            while data := self.pipe.read1(65536):
                with self.lock:
                    if not self.done:
                        self.total += len(data)
                        self.buf += data[:EXEC_MAX_OUT - len(self.buf)]
        except (OSError, ValueError) as e:
            log.debug("вывод команды оборвался: %s", e)
        finally:
            self.pipe.close()

    def take(self, wait: float) -> tuple[bytes, bool, bool]:
        """→ (вывод, обрезан ли, держит ли его ещё кто-то). Ждёт закрытия не дольше `wait` секунд."""
        self.thread.join(max(0.0, wait))
        with self.lock:
            self.done = True
            return bytes(self.buf), self.total > EXEC_MAX_OUT, self.thread.is_alive()


def _exec_start(args, use_shell: bool, cwd: str | None):
    """Запустить программу сразу в своём задании Windows — по нему потом видны все её потомки. → (процесс, задание).

    Программа стартует замороженной и отпускается уже в задании: иначе быстрый `start` успел бы породить потомка
    раньше. Задание не вышло — команда идёт без него (потомки ищутся по родителям): учёт не условие запуска."""
    import subprocess
    kw = dict(shell=use_shell, cwd=cwd or None, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
              stderr=subprocess.PIPE)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    job = win = None
    try:
        win = _win()
        job = win.job_new() if win else None
    except (OSError, AttributeError) as e:
        log.warning("задание для потомков команды не создано: %s", e)
    if not job:
        return subprocess.Popen(args, creationflags=flags, **kw), None
    try:
        proc = subprocess.Popen(args, creationflags=flags | win.CREATE_SUSPENDED, **kw)
    except BaseException:
        win.k.CloseHandle(job)
        raise
    if not win.k.AssignProcessToJobObject(job, int(proc._handle)):
        log.warning("команда не вошла в задание: %s", win.c.get_last_error())
        win.k.CloseHandle(job)
        job = None
    rc = win.nt.NtResumeProcess(int(proc._handle))
    if rc != 0:                       # ни одной команды ещё не выполнено — снять и запустить обычным образом
        log.warning("замороженная команда не отпускается (%#x) — запускаю без задания", rc & 0xFFFFFFFF)
        proc.kill()
        proc.stdout.close()
        proc.stderr.close()
        if job:
            win.k.CloseHandle(job)
        return subprocess.Popen(args, creationflags=flags, **kw), None
    return proc, job


def run_command(cmd: str, *, shell: str = "cmd", cwd: str | None = None,
                timeout: int = EXEC_DEFAULT_TIMEOUT, owner: dict | None = None) -> dict:
    """Выполнить команду и вернуть {exit_code, stdout, stderr, ms, timed_out, truncated, left, left_pids}.
    PowerShell — через -EncodedCommand: так текст команды доходит как есть, без споров о кавычках командной строки.

    Ждём саму программу, а не закрытия её вывода (1.21, #10419): вывод наследует процесс, запущенный через
    `Start-Process -RedirectStandardOutput` или `start /b`, и держит его часами. Программа вышла — итог сразу, с её
    кодом; оставшийся процесс не снимаем, он назван в `left` словами и в `left_pids` номерами и держит «занята»
    (`exec_left`). Предел кончился при живой программе — снимается её дерево, `timed_out`. Каждое ожидание — с
    пределом. `owner` — запись заявки (`exec_run_recorded`): чей это процесс."""
    import base64
    import subprocess
    if shell == "powershell":
        script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; " + cmd
        args = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode("ascii")]
        use_shell = False
    else:
        args, use_shell = cmd, True
    t0, born = time.monotonic(), time.time()
    proc, job = _exec_start(args, use_shell, cwd)
    pipes = [_OutPipe(proc.stdout), _OutPipe(proc.stderr)]
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = proc.poll() is None        # успела выйти на самом пределе — это не обрыв
    if timed_out:
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=EXEC_KILL_WAIT_SEC,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            proc.wait(timeout=EXEC_KILL_WAIT_SEC)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("команда не снялась по пределу (процесс %s): %s", proc.pid, e)
    ms = int((time.monotonic() - t0) * 1000)
    end = time.monotonic() + EXEC_DRAIN_SEC
    (out, cut_out, held_out), (err, cut_err, held_err) = [p.take(end - time.monotonic()) for p in pipes]
    held = held_out or held_err
    try:
        procs = _exec_left_add(owner, job, proc, born, cmd, 0.0 if held else 0.5)
    except Exception:                          # команда выполнена: сбой учёта не должен стать её неудачей
        log.exception("потомки команды не посчитаны")
        procs = {}
    code, left = proc.poll(), None
    if procs:
        left = (f"программа не снялась по пределу и ещё работает: {_exec_names(procs)}" if code is None
                else f"запущенный процесс остался работать: {_exec_names(procs)}")
    elif held:
        left = "запущенный процесс остался работать: держит вывод команды, номер не известен"
    res = {"exit_code": code, "stdout": _decode_out(out), "stderr": _decode_out(err), "ms": ms,
           "timed_out": timed_out, "truncated": cut_out or cut_err, "left": left, "left_pids": sorted(procs)}
    log.info("exec [%s] %s → код %s за %d мс%s%s", shell, cmd[:500].replace("\n", " ⏎ "), code, ms,
             " (по таймауту)" if timed_out else "", f"; {left}" if left else "")
    return res


POOL = None        # datapool.Index — индекс дисков (None — выключен: index = off)
COPIER = None      # datapool.Copier — выгрузка на шару
SIZER = None       # datapool.Sizer — размеры папок индекса (1.5)
TRASH = None       # datapool.Trash — корзина станции (1.5)
LISTINGS = None    # listings.Listings — листинги по файл-образам (1.61; None — нет построителя)
RLAB = None        # rlab.Releases — версии Recovery Lab на станции (1.7; None — нет rlab_root)
INCOMING = None    # rlab.Incoming — присланный сервером код станции (применяет station_update.py)

# Задание станции «в работе»: исполнитель держит папку и пишет в неё — такую папку не переносим и не удаляем.
ACTIVE_JOB_STATES = {"queued", "running", "waiting_answer", "waiting_selection", "cancel_requested"}
# Отметки, под которыми исполнитель читает носитель или образ клиента, — версию под ними не переключаем, пока
# исполнитель по делу пишет (station_load). Ожидание ответа или выбора клиента — не чтение.
BUSY_JOB_STATES = ("running", "cancel_requested", "extracting")
BUSY_STALE_SEC = 2 * 3600   # без записей исполнителя дольше — отметка зависла (как STALE_JOB_SEC в station/runner_task.py, 4828)
PID_BORN_SLACK_SEC = 5      # процесс создан позже записи пульса больше чем на это — номер уже не исполнителя
# Операции дела, которые ведёт не исполнитель, а сессия станции на рабочем столе (`claude`, 5561): разведка и
# наблюдение за тем, как читает PC-3000/DE. Носитель она не держит, процесс у неё свой и переключение его не
# обрывает — выкатку такое дело не держит, а видно в GET /rlab списком `watching` (7070).
WATCH_JOB_OPS = ("claude",)
# Дела, которые нельзя «закрыть, обновить и открыть заново» ради обновления (7070, правило 17.12 п.3): держат всегда.
NO_RESTART_OPS = {"image": "образ носителя: каждое чтение заново тратит ресурс деградирующего носителя",
                  "deliver": "запись выгрузки клиенту: оборванная запись оставит на его носителе полувыгрузку"}
RESTART_MARK = "restart_release"   # отметка в папке дела: закрыть модуль и сделать дело заново из версии `to`
HANDS_DOING_STALE_SEC = 30 * 60    # заявка рукам «идёт» дольше — зависла, переключение не держит (95% — 65 с, #5604)
PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")

try:                # монитор PC-3000 по заголовкам окон + опись плат ACE — только чтение
    import pc3000mon
    pc3000mon.helper_dir = opened_dir       # окна от помощника в сессии пользователя: тот же opened_now.json, что у /opened (1.15, 5044)
except Exception:   # noqa: BLE001 — без монитора агент работает как раньше
    pc3000mon = None


def pc3000_annotate(snap: dict) -> dict:
    """/disks: папкам задач, открытых сейчас в PC-3000, добавить pc3000 = {port, utility, responding}."""
    if pc3000mon is None:
        return snap
    try:
        open_ = {os.path.normcase(os.path.normpath(k["task"])): k for k in pc3000mon.kernels() if k.get("task")}
    except Exception:  # noqa: BLE001
        return snap
    if not open_:
        return snap
    snap = dict(snap)
    folders = []
    for f in snap.get("folders", []):
        k = open_.get(os.path.normcase(os.path.normpath(f.get("path", ""))))
        if k:
            f = dict(f, pc3000={"port": k.get("port"), "utility": k.get("utility"),
                                "responding": k.get("responding")})
        folders.append(f)
    snap["folders"] = folders
    return snap


def runner_pid_alive(pid, born_before: float | None = None) -> bool:
    """Жив ли процесс исполнителя с номером из его пульса (`_runner.json: pid`).

    Приём тот же, что у сторожа станции в Recovery Lab (`station/watch.py: pid_alive`): на Windows НЕ
    `os.kill(pid, 0)` — там это TerminateProcess, проверка убила бы исполнителя; поэтому OpenProcess и
    ожидание с нулевым таймаутом. Сверх того — защита от переиспользованного номера: процесс, созданный
    позже `born_before` (когда пульс был записан), этот пульс не писал, то есть исполнителя с таким номером
    уже нет, а номер достался другой программе. Время создания узнать не вышло — считаем живым: по
    границе ТЗ 4688 лучше лишний раз не переключить, чем переключить под чтением носителя.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)   # своя копия: прототипы не трогают windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    ft = ctypes.c_ulonglong
    k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(ft),) * 4
    SYNCHRONIZE, QUERY_LIMITED, WAIT_TIMEOUT, ACCESS_DENIED = 0x00100000, 0x1000, 0x102, 5
    handle = k32.OpenProcess(SYNCHRONIZE | QUERY_LIMITED, False, pid)
    if not handle:
        # нет доступа — процесс есть (чужой и защищённый); нет такого номера — ERROR_INVALID_PARAMETER
        return ctypes.get_last_error() == ACCESS_DENIED
    try:
        if k32.WaitForSingleObject(handle, 0) != WAIT_TIMEOUT:
            return False                       # процесс закончился, остался только его объект
        if born_before is None:
            return True
        created, t1, t2, t3 = ft(), ft(), ft(), ft()
        if not k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(t1), ctypes.byref(t2),
                                   ctypes.byref(t3)):
            return True
        created_unix = created.value / 1e7 - 11644473600       # FILETIME: сотни нс от 1601-01-01
        return created_unix <= born_before + PID_BORN_SLACK_SEC
    finally:
        k32.CloseHandle(handle)


def _iso_ts(raw) -> float | None:
    """`2026-11-20T12:18:33Z` → секунды эпохи; не то — None."""
    try:
        return datetime.strptime(str(raw), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None


def _led_jobs(pulse: dict) -> list[str]:
    """Дела, которые исполнитель называет в пульсе своими (`jobs_running`): номер или {job_id|id: …}."""
    out = []
    items = pulse.get("jobs_running")
    for it in items if isinstance(items, (list, tuple)) else []:
        ref = (it.get("job_id") or it.get("id")) if isinstance(it, dict) else it
        if isinstance(ref, (str, int)) and str(ref):
            out.append(str(ref))
    return out


def station_load(now: float | None = None, for_jobs=()) -> dict:
    """Чем станция занята прямо сейчас (`busy`), что только наблюдает (`watching`) и что лишь похоже на
    занятость (`stale`).

    Правило Виктора 17.12.2026 ~17:58 (7070): работа чужого софта (PC-3000, Data Extractor, Hard Disk
    Sentinel, R-Studio/DMDE) станцию занятой НЕ делает — её окна и процессы здесь не смотрят вовсе. «Занята» —
    только когда сейчас работает НАШ Recovery Lab: под `busy` версию не переключаем и не откатываем
    (ТЗ 4688: «не перезапускать, пока идёт листинг или задание по носителю клиента»). Это:
      - идущий листинг — процесс построителя, который агент запустил сам и который ещё жив;
      - дело из пульса исполнителя (`_runner.json: jobs_running`), пока исполнитель жив: пульс свежий
        ИЛИ жив его процесс (`pid`). Одного `alive` мало: во время долгого дела исполнитель Recovery Lab
        пульс не обновляет (`station/runner.py: spawn_and_watch`), и через три опроса пульс «гаснет»
        под идущим чтением носителя;
      - `jobs_active` > 0 в свежем пульсе без имён дел (исполнитель 1.3);
      - отметка `running` / `cancel_requested` / `extracting` в папке дела исполнителя, по которой он
        писал (`state.json`, `events.jsonl`) не раньше BUSY_STALE_SEC назад — дело кто-то ведёт;
      - помощник рук посреди заявки (`сейчас` в его отметке): нажатие в окно комплекса не обрываем;
      - команда сервера посреди выполнения (`/exec`, 1.20, #7262): многочасовую выгрузку по одному «да» не рвём;
      - процесс, который команда запустила и оставила работать (1.21, #7863), пока он читает или пишет.
    `watching` — задание сессии станции (`op` из WATCH_JOB_OPS): она смотрит, как читает PC-3000/DE, носитель
    не держит, её процесс переключение не обрывает — выкатку она не держит (7070: иначе наблюдение держало
    выкатку до 6 ч, сервер ждёт занятую станцию `WAIT_MAX_MIN`).
    `for_jobs` — дела, ради которых и обновляемся (правило 17.12, п.3: «Recovery Lab чего-то не умеет — закрыть,
    обновить, открыть заново и продолжить»): такое дело уходит в `restart`, а не в `busy`, — после включения
    агент кладёт ему отметку RESTART_MARK, исполнитель закрывает модуль и делает дело заново из новой версии.
    Кроме NO_RESTART_OPS: образ носителя и запись клиенту держат всегда.
    `stale` — отметка «в работе», которую исполнитель не ведёт и по которой давно ничего не писал: её
    оставил упавший или перезапущенный посреди дела исполнитель, и сама она не снимется. Переключение
    она не держит (задача 4879: на LAB-VLAD K46691 с 20.11 и K46749 с 30.11 при живом исполнителе с
    `jobs_running: []` держали каждую выкатку), а видна в GET /rlab — разбирает её человек.
    """
    now = time.time() if now is None else now
    wanted = {str(j) for j in (for_jobs or ()) if str(j)}
    busy: list[str] = []
    watching: list[str] = []
    stale: list[str] = []
    restart: list[str] = []
    out = {"busy": busy, "watching": watching, "stale": stale, "restart": restart}

    def ours(job_id: str, text: str, op: str) -> None:
        """Наша работа по делу: держит выкатку, если не названа в `for_jobs` и её можно начать заново."""
        if job_id in wanted:
            if op in NO_RESTART_OPS:
                busy.append(f"{text} — обновление для этого дела не ждёт только то, что можно открыть "
                            f"заново, а «{op}» — нет ({NO_RESTART_OPS[op]})")
                return
            restart.append(job_id)
            return
        busy.append(text)

    if LISTINGS is not None:
        try:
            busy += [f"идёт листинг {it.get('id')}" for it in LISTINGS.list() if it.get("running")]
        except OSError as e:
            log.warning("не прочитать идущие листинги (%s)", e)
    hands_load(now, busy, stale)
    exec_load(now, busy)
    exec_left_hold(now, busy, stale)
    root = jobs_root()
    if root is None or not root.is_dir():
        return out

    pulse = runner_pulse(now) or {}
    led, live = _led_jobs(pulse), False
    if pulse.get("alive"):
        live, how = True, f"пульс {pulse.get('age_sec')} с назад"
    elif led and runner_pid_alive(pulse.get("pid"), _iso_ts(pulse.get("at"))):
        live, how = True, f"пульс {pulse.get('age_sec')} с назад, но процесс {pulse.get('pid')} жив"
    if live:
        for j in led:
            ours(j, f"исполнитель ведёт задание {j} ({how})", job_op(root / j))
    if pulse.get("alive") and not led:
        # Исполнитель 1.3 (LAB-VLAD) считает в пульсе `jobs_active` — то, что ведёт сам (05.12: 0 при двух
        # зависших `running`). Число без имён — тоже работа: лучше не переключить, чем угадать.
        try:
            active = int(pulse.get("jobs_active") or 0)
        except (TypeError, ValueError):
            active = 0
        if active > 0:
            busy.append(f"исполнитель {pulse.get('version') or ''} ведёт дел: {active} (jobs_active, {how})")

    limit = busy_stale_sec()
    for d in sorted(root.iterdir()):
        if not d.is_dir() or not JOB_ID_RE.match(d.name) or not (d / "job.json").is_file():
            continue
        if live and d.name in led:
            continue                                   # уже названо выше — по пульсу
        state = job_state(d)
        if state not in BUSY_JOB_STATES:
            continue
        op = job_op(d)
        last = _executor_wrote_at(d, now)
        if last is not None and now - last <= limit:
            ago = int((now - last) // 60)
            if op in WATCH_JOB_OPS:
                watching.append(f"задание {d.name} ({op}, {state}, писало {ago} мин назад) — сессия станции "
                                f"смотрит, носитель не держит: выкатку не держит")
            else:
                ours(d.name, f"задание {d.name} в работе ({state}, исполнитель писал {ago} мин назад)", op)
        elif last is None:
            stale.append(f"задание {d.name}: отметка {state}, а исполнитель по нему ничего не писал — "
                         f"переключение не держит")
        else:
            who = (f"исполнитель, который его вёл (pid {pulse.get('pid')}), не работает" if d.name in led
                   else "в пульсе исполнителя его нет")
            stale.append(f"задание {d.name}: застряло с {_mtime_iso(last)} (отметка {state}, "
                         f"{_age_text(now - last)} без записей исполнителя, {who}) — переключение не держит")
    return out


def job_op(d: Path) -> str:
    """Операция дела из `job.json` (его пишет агент по просьбе сервера). Не прочиталось — ''."""
    try:
        data = json.loads((d / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str((data.get("op") if isinstance(data, dict) else "") or "").strip().lower()


def hands_load(now: float, busy: list, stale: list) -> None:
    """Помощник рук посреди заявки — тоже наша работа (7070, п.3 задачи): нажатие в окно комплекса не обрываем.

    Помощник пишет в свою отметку `сейчас` = {id, действие, с} на время выполнения заявки и снимает после
    (`modules/pc3000/hands.py: _round`). Отметка старше HANDS_DOING_STALE_SEC — заявка зависла или помощник
    умер посреди неё: такое переключение не держит (`stale`), иначе одна упавшая заявка держала бы выкатку
    вечно. Сам помощник уходит на новую версию только между заявками, поэтому переключение под нажатием его
    не обрывает — держим ради порядка: сначала нажатие, потом версия."""
    try:
        was = json.loads((hands_dir() / HANDS_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    doing = was.get("сейчас") if isinstance(was, dict) else None
    if not isinstance(doing, dict) or not doing:
        return
    what = f"заявка рукам {doing.get('id') or '?'} ({doing.get('действие') or '?'})"
    age = _age_sec(doing.get("с"))
    if age is None:
        stale.append(f"{what}: время начала не разобралось — переключение не держит")
    elif age <= HANDS_DOING_STALE_SEC:
        busy.append(f"руки выполняют {what} {age} с")
    else:
        stale.append(f"{what}: начата {age // 60} мин назад и не закончена — помощник завис или умер посреди "
                     f"неё, переключение не держит")


def _executor_wrote_at(d: Path, now: float) -> float | None:
    """Когда исполнитель последний раз писал по делу: `state.json` и `events.jsonl` пишет только он
    (`job.json` и `cancel` — агент, по ним «живость» дела не видна). Файл есть, а `stat` не прошёл — его
    как раз подменяют записью: считаем, что пишут сейчас. Ничего не писал — None."""
    out = None
    for p in (d / "state.json", d / "events.jsonl"):
        try:
            t = p.stat().st_mtime
        except FileNotFoundError:
            continue
        except OSError:
            t = now
        out = t if out is None else max(out, t)
    return out


def _age_text(sec: float) -> str:
    """Сколько стоит отметка — по-человечески: часы, а с двух суток — сутки."""
    hours = int(sec // 3600)
    return f"{hours} ч" if hours < 48 else f"{hours // 24} сут"


def station_busy(for_jobs=()) -> list[str]:
    """Только живая работа станции — её спрашивают `rlab.Releases.activate/rollback` (busy_fn). Наблюдатели
    (`watching`) и дела, ради которых обновляемся (`for_jobs` → `restart`), сюда не входят (7070)."""
    return station_load(for_jobs=for_jobs)["busy"]


def stale_note(what: str) -> list[str]:
    """Переключили или откатили при зависших отметках — в журнал агента, какими они были: раньше такие
    отметки переключение держали, и след решения должен остаться на станции (4879)."""
    stale = station_load()["stale"]
    if stale:
        log.warning("%s при зависших отметках (переключение они не держат): %s", what, "; ".join(stale))
    return stale


def busy_stale_sec() -> float:
    """Через сколько без записей исполнителя отметка «в работе» считается зависшей (`busy_stale_min`)."""
    try:
        return max(60.0, float(CONFIG.get("busy_stale_min", BUSY_STALE_SEC / 60)) * 60)
    except (TypeError, ValueError):
        return float(BUSY_STALE_SEC)


# ── Включение версии: дела «для обновления» и проверка после включения (1.18, задача 7070) ──
# Сторож станции (`station/watch.py` Recovery Lab) каждый проход пишет WATCH_PASS_FILE: когда прошёл и из какой
# версии. Наблюдение за вычиткой PC-3000/DE — это он; переключение версии его не обрывает, но новая версия может
# его сломать. Поэтому после включения агент ждёт прохода сторожа ИЗ НОВОЙ версии, и если до выкатки сторож шёл,
# а после — нет, откатывает на прошлую (как при непрошедшей проверке версии).
WATCH_PASS_FILE = "_watch_pass.json"
WATCH_PASS_FRESH_SEC = 15 * 60   # проход сторожа свежее — наблюдение до выкатки шло (сторож ходит раз в 2 мин)
AFTER_CHECK_SEC = 10 * 60        # за столько после включения сторож новой версии обязан пройти
AFTER_POLL_SEC = 15
AFTER: dict = {}                 # итог последней проверки после включения — GET /rlab → after_activate
AFTER_LOCK = threading.Lock()


def _ref12(ref) -> str:
    return str(ref or "").strip().lower()[:12]


def watch_pass() -> dict | None:
    """Последний проход сторожа станции: `{at, ref, …, _t, path}` или None. Сторож пишет его рядом со своим
    журналом — в папке журнала агента (`logfile`), без неё — в папке дел (`station/watch.py: log_path`)."""
    places = []
    if CONFIG.get("logfile"):
        places.append(Path(str(CONFIG["logfile"])).resolve().parent / WATCH_PASS_FILE)
    root = jobs_root()
    if root is not None:
        places.append(root / WATCH_PASS_FILE)
    best = None
    for p in places:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        t = _iso_ts(data.get("at")) if isinstance(data, dict) else None
        if t is not None and (best is None or t > best["_t"]):
            best = dict(data, _t=t, path=str(p))
    return best


def watching_jobs() -> list[str]:
    """Номера дел-наблюдателей, которые сейчас «в работе» (то же, что `watching` у station_load)."""
    root = jobs_root()
    if root is None or not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir()):
        if (d.is_dir() and JOB_ID_RE.match(d.name) and (d / "job.json").is_file()
                and job_state(d) in BUSY_JOB_STATES and job_op(d) in WATCH_JOB_OPS):
            out.append(d.name)
    return out


def mark_restart(job_ids, ref: str, by: str) -> list[str]:
    """Делам, ради которых обновились, — отметка RESTART_MARK: исполнитель (`station/runner.py`) закрывает модуль,
    возвращает дело в очередь и выходит; сторож поднимает его из новой версии, и он делает дело заново. Отметка
    действует, только пока текущая версия — `to`: сорвалось включение — она ничего не перезапустит."""
    root = jobs_root()
    done = []
    for j in job_ids or ():
        d = root / str(j) if root is not None else None
        if d is None or not d.is_dir():
            continue
        try:
            (d / RESTART_MARK).write_text(json.dumps({"to": ref, "at": _now_z(), "by": by}, ensure_ascii=False),
                                          encoding="utf-8")
            done.append(str(j))
        except OSError as e:
            log.warning("отметка перезапуска делу %s не записана: %s", j, e)
    return done


def _now_z(t: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if t is None else t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def after_activate(ref: str, at: float, before: dict | None, watching: list[str], *, prev: str | None = None,
                   wait: float = AFTER_CHECK_SEC, poll: float = AFTER_POLL_SEC,
                   sleep=time.sleep, clock=time.time) -> dict:
    """Проверка после включения версии `ref` в момент `at` (7070, п.2 задачи). → итог, он же в AFTER.

    Сторож до выкатки шёл (`before` свежее WATCH_PASS_FRESH_SEC) и шёл из прежней текущей версии `prev` (сторож из
    клона или чужой папки новую версию не возьмёт никогда — ждать его прохода из неё нечестно, это был бы
    ложный откат) — ждём его проход из `ref` не дольше `wait`;
    не дождались — откат на прошлую (`RLAB.rollback`) и строка `check` в журнал версий. Сторож не шёл — проверять
    нечего: так и говорим, не откатываем. Дела-наблюдатели (`watching`): пишут ли они после включения — их
    процесс переключение не обрывает, поэтому это только сведения, отката по ним нет. Пока ждём, на станции
    включили другую версию — проверка снимается: судить новую версию будет её собственная проверка.
    """
    res = {"ref": ref, "at": _now_z(at), "state": "checking", "watch": "", "jobs": {}, "rolled_back": False}
    _after_put(res)
    fresh = before is not None and at - before["_t"] <= WATCH_PASS_FRESH_SEC
    follows = before is not None and (prev is None or _ref12(before.get("ref")) == _ref12(prev))
    seen = None
    if fresh and not follows:
        fresh = False
    if fresh:
        while True:
            got = watch_pass()
            if got and got["_t"] >= at - 1 and _ref12(got.get("ref")) == _ref12(ref):
                seen = got
                break
            if RLAB is not None and _ref12(RLAB.current_ref()) != _ref12(ref):
                res.update(state="superseded", watch=f"пока ждали сторожа, текущей стала {RLAB.current_ref()} — "
                                                     f"проверку снимаю")
                return _after_put(res)
            if clock() >= at + wait:
                break
            sleep(poll)
    for j in watching:
        d = jobs_root() / j if jobs_root() is not None else None
        last = _executor_wrote_at(d, clock()) if d is not None else None
        state = job_state(d) if d is not None else "?"
        res["jobs"][j] = ("пишет после включения" if last is not None and last >= at
                          else f"закончено ({state})" if state not in BUSY_JOB_STATES
                          else "после включения не писало")
    if not fresh and before is not None and not follows:
        was = before.get("ref") or "не из выкаченной"
        res.update(state="no_watch", watch=(f"сторож до выкатки шёл не из текущей версии ({was} при текущей "
                                            f"{prev or '—'}) — новую он не возьмёт, проверять нечего, не откатываю"))
    elif not fresh:
        res.update(state="no_watch", watch=("сторож до выкатки не шёл" + (
            f" (последний проход {before.get('at')})" if before else " (отметки прохода нет)") +
            " — проверять нечего, не откатываю"))
    elif seen is not None:
        res.update(state="ok", watch=f"сторож прошёл из {_ref12(ref)} в {seen.get('at')}")
    else:
        res.update(state="failed", watch=f"сторож шёл до выкатки ({before.get('at')}), а из {_ref12(ref)} за "
                                         f"{int(wait // 60)} мин не прошёл ни разу")
    if RLAB is not None:
        RLAB.say("check", res["state"] != "failed", ref, f"после включения: {res['watch']}; наблюдатели: "
                 + ("; ".join(f"{k} — {v}" for k, v in res["jobs"].items()) or "нет"), "агент (7070)")
        if res["state"] == "failed" and _ref12(RLAB.current_ref()) == _ref12(ref):
            st, err = RLAB.rollback(by="агент: наблюдение не поднялось после включения (7070)")
            res["rolled_back"] = err is None
            res["rollback"] = err or f"откат на {(st or {}).get('current')}"
    if res["state"] == "failed":
        log.warning("проверка после включения %s: %s", ref, res)
    else:
        log.info("проверка после включения %s: %s", ref, res["watch"])
    return _after_put(res)


def _after_put(res: dict) -> dict:
    with AFTER_LOCK:
        AFTER.clear()
        AFTER.update(res)
    return res


def activate_rlab(ref: str, by: str, force: bool = False, for_jobs=(), check: bool = True):
    """Включить версию и запустить проверку после включения. → (status, error, extra) — extra в ответ сервера:
    `restarted` (дела, которым ушла отметка перезапуска), `after_activate` (что и сколько будем проверять)."""
    before = watch_pass()
    prev = RLAB.current_ref()
    watching = watching_jobs()
    restart = station_load(for_jobs=for_jobs)["restart"] if for_jobs else []
    st, err = RLAB.activate(ref, by=by, force=force, for_jobs=for_jobs)
    if err:
        return st, err, {}
    at = time.time()
    extra = {"restarted": mark_restart(restart, st.get("current") or ref, by) if restart else [],
             "watching": watching}
    if check:
        threading.Thread(target=after_activate, args=(st.get("current") or ref, at, before, watching),
                         kwargs={"prev": prev}, name="rlab-after-activate", daemon=True).start()
        extra["after_activate"] = (f"жду прохода сторожа из новой версии до {int(AFTER_CHECK_SEC // 60)} мин; "
                                   f"итог — GET /rlab → after_activate")
    return st, None, extra


def setup_rlab() -> None:
    """Версии Recovery Lab на станции (1.7, задача 4688): их везёт сервер (`POST /rlab/release`),
    станция хранит, проверяет, переключает и держит прошлую для отката. Код самой станции агент только
    складывает в `incoming` — применяет его отдельный процесс (station_update.py)."""
    global RLAB, INCOMING
    try:
        import rlab
    except ImportError as e:    # обновлятор мог ещё не привезти rlab.py — агент работает как раньше
        log.warning("rlab.py не установлен (%s) — версиями Recovery Lab агент не управляет", e)
        return
    root = str(CONFIG.get("rlab_root", "")).strip() or str(state_dir() / "rlab")
    RLAB = rlab.Releases(root, keep=int(CONFIG.get("rlab_keep", 3)), busy_fn=station_busy)
    INCOMING = rlab.Incoming(RLAB.incoming_dir)
    log.info("версии Recovery Lab: %s | текущая: %s", RLAB.root, RLAB.current_ref() or "нет")


def setup_listings() -> None:
    """Листинг по файл-образу: агент только запускает построитель и отдаёт результат. Построитель —
    из текущей версии Recovery Lab (её привёз сервер), а если текущей нет — старый `listing_tool`
    из agent.ini (ТЗ 4688 п.2: «нет текущей — как сейчас»)."""
    global LISTINGS
    tool = str(CONFIG.get("listing_tool", "")).strip()
    if not tool and RLAB is None:
        return
    try:
        import listings
    except ImportError as e:
        log.warning("listings.py не установлен (%s) — без листингов", e)
        return
    root = Path(CONFIG.get("listing_dir", r"C:\lab\listings"))
    try:
        LISTINGS = listings.Listings(root, tool, pool=POOL, releases=RLAB)
    except TypeError:
        # Обновлятор везёт файлы по одному белому списку, но прежний список (lab-agent 1.6) не знал
        # про listings.py: мог приехать агент 1.7 с прежним listings.py, который про версии Recovery
        # Lab не знает. Без этой ветки станция осталась бы вообще без листингов (как в 4662).
        LISTINGS = listings.Listings(root, tool, pool=POOL)
        log.warning("listings.py прежней версии — листинги строятся по listing_tool, "
                    "версия Recovery Lab подключится после следующего прохода обновлятора")


def state_dir() -> Path:
    return Path(CONFIG.get("state_dir") or Path(__file__).resolve().parent)


def _paths_in(obj, out: set, depth: int = 0) -> None:
    """Все абсолютные пути, какие есть в задании: имя поля не угадываем — у разных заданий они разные."""
    if depth > 6:
        return
    if isinstance(obj, str):
        s = obj.strip()
        if PATH_RE.match(s):
            out.add(os.path.normpath(s))
    elif isinstance(obj, dict):
        for v in obj.values():
            _paths_in(v, out, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _paths_in(v, out, depth + 1)


def delivery_health() -> dict:
    """Для `/health` (1.9, #6442): откуда шара выдачи и можно ли в неё писать. Пароля здесь нет и не будет: только
    отпечаток `key_fp`, по которому сервер узнаёт, что станции уже отдана нужная учётка."""
    if COPIER is None:
        return {"delivery_setup": {"source": "none", "root": "", "user": "", "key_fp": ""}, "delivery_threads": 0,
                "delivery_probe": None}
    return {"delivery_setup": COPIER.setup_info(), "delivery_threads": COPIER.threads,
            "delivery_probe": COPIER.probe_status() if COPIER.root else None}


def busy_paths() -> set:
    """Папки, по которым идёт работа станции: источник идущей выгрузки и папки заданий в работе (пути из
    job.json + папки индекса с номером заказа этого задания). Корзина спрашивает это перед каждым переносом."""
    out: set = set()
    if COPIER:
        for it in COPIER.list():
            if it.get("state") in ("queued", "connecting", "counting", "copying", "verifying") and it.get("src"):
                out.add(os.path.normpath(it["src"]))
    root = jobs_root()
    if root is None or not root.is_dir():
        return {p for p in out if p}
    import datapool
    live_orders: set = set()
    for d in sorted(root.iterdir()):
        if not d.is_dir() or not JOB_ID_RE.match(d.name) or not (d / "job.json").is_file():
            continue
        if job_status(d, 0)["state"] not in ACTIVE_JOB_STATES:
            continue
        try:
            job = json.loads((d / "job.json").read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        _paths_in(job, out)
        ref = str((job or {}).get("order_ref") or "")
        live_orders |= set(datapool.order_nums(ref) or re.findall(r"\d{5,6}", ref))
    if live_orders and POOL is not None:
        for f in POOL.folders():
            if live_orders & set(f.get("order_nums") or []):
                out.add(os.path.normpath(f.get("path") or ""))
    return {p for p in out if p}


def setup_datapool(start_thread: bool = True) -> None:
    """Индекс дисков, размеры, выгрузка и корзина (2480, 4131). Системный том не индексируем: на нём Windows."""
    global POOL, COPIER, SIZER, TRASH
    try:
        import datapool
    except ImportError as e:
        # Обновлятор 1.3 про datapool.py не знает: первым проходом приезжает только этот файл. Без защиты агент не
        # поднялся бы, обновлятор откатил бы версию и занёс коммит в плохие (LAB-VLAD, 25.11 14:05, #4129).
        log.warning("datapool.py не установлен (%s) — без индекса дисков и выгрузки до следующего прохода обновлятора", e)
        return
    if str(CONFIG.get("index", "on")).strip().lower() not in ("0", "off", "false", "no"):
        sysdrive = (os.environ.get("SystemDrive") or "C:")[:1].upper()
        skip = {x.strip().upper()[:1] for x in str(CONFIG.get("index_skip", sysdrive)).split(",") if x.strip()}
        # задачи PC-3000 на системном томе (Program Files\ACE Lab\PC-3000\Bin) — сами + index_extra из agent.ini
        extra = datapool.pc3000_task_roots() + [x.strip() for x in str(CONFIG.get("index_extra", "")).split(";")
                                                if x.strip()]
        POOL = datapool.Index(state_dir() / "datapool_index.json", list_volumes, skip=skip,
                              interval_sec=float(CONFIG.get("index_interval_min", 15)) * 60, extra_roots=extra)
        if str(CONFIG.get("sizes", "on")).strip().lower() not in ("0", "off", "false", "no"):
            SIZER = datapool.Sizer(state_dir() / "datapool_sizes.json", POOL.folders,
                                   between_sec=float(CONFIG.get("size_pause_sec", datapool.SIZE_BETWEEN_SEC)),
                                   max_sec=float(CONFIG.get("size_max_min", 30)) * 60)
            POOL.sizes_fn = SIZER.all
        if start_thread:
            threading.Thread(target=POOL.loop, daemon=True, name="datapool-index").start()
            if SIZER is not None:
                threading.Thread(target=SIZER.loop, daemon=True, name="datapool-sizes").start()
    COPIER = datapool.Copier(state_dir() / "delivery_copies.json", root=CONFIG.get("delivery_root", "").strip(),
                             user=CONFIG.get("delivery_user", "").strip(),
                             password=CONFIG.get("delivery_password", ""),
                             allowed_fn=(POOL.paths if POOL else (lambda: set())),
                             fresh_sec=float(CONFIG.get("delivery_fresh_min", 10)) * 60,
                             threads=int(CONFIG.get("delivery_threads", 8) or 8),
                             setup_path=state_dir() / DELIVERY_SETUP_FILE)
    # Корзина: удаляет только то, что индекс нашёл сам, поэтому `index = off` — это и «удалять нечего».
    TRASH = datapool.Trash(state_dir() / "folder_trash.json",
                           allowed_fn=(POOL.paths if POOL else (lambda: set())),
                           index_fn=(POOL.folders if POOL else (lambda: [])),
                           busy_fn=busy_paths,
                           sizes_fn=(SIZER.get if SIZER is not None else (lambda _p: None)),
                           forget_fn=(SIZER.forget if SIZER is not None else None),
                           fresh_sec=float(CONFIG.get("delivery_fresh_min", 10)) * 60)


def git_commit() -> str:
    """Коммит, из которого запущен агент (станция обновляется сама из открытого репозитория — updater.py).
    Файл REVISION пишет обновлятор; иначе — .git/HEAD рабочей копии. Ничего нет — пусто."""
    here = Path(__file__).resolve().parent
    try:
        return (here / "REVISION").read_text(encoding="utf-8").strip()[:12]
    except OSError:
        pass
    git = here / ".git"
    try:
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head[:12]
        ref = head[4:].strip()
        if (git / ref).exists():
            return (git / ref).read_text(encoding="utf-8").strip()[:12]
        for line in (git / "packed-refs").read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split()[0][:12]
    except OSError:
        pass
    return ""


def screens_dir() -> Path:
    return Path(CONFIG.get("screens_dir") or Path(__file__).resolve().with_name("screens"))


# ── проверки с пределом времени (9340, 9333) ──
# Любое обращение к диску на станции может повиснуть минутами: корень на отвалившемся USB-ридере (LAB-2, `M:\`),
# занятый или тормозящий HDD. /station от этого защищён с 1.2 (`list_volumes`: поток на том с пределом), /health,
# /rlab и корни данных — не были, а обновлятор ждёт /health 5 с на попытку. Здесь одна общая обёртка.
HEALTH_DEADLINE = 3.5         # с на весь /health: обновлятор ждёт 5 с на попытку (updater.health)
RLAB_DEADLINE = 10.0          # с на /rlab: занятость читает папки дел, на нагруженном диске это секунды
ROOTS_TIMEOUT = 2.5           # с на проверку всех корней разом (resolve, потом exists)
ROOTS_RESOLVE_TTL = 60.0      # корень раскрывается раз в минуту: путь диска не меняется, а запросов к нему много
PC3000_BINS_LOCK_WAIT = 1.0   # с ждать замок перечня Bin PC-3000, потом отдать прошлый перечень
SLOW_CHECK_LOG_SEC = 1.0      # проверка дольше этого — строка в журнал, даже если ответ уже ушёл
CHECK_LOG_EVERY = 30.0        # одну и ту же строку «не успела» не чаще раза в столько секунд
_CHECKS: dict = {}            # имя → идущая или последняя проверка
_CHECKS_LOCK = threading.Lock()
_CHECK_LAST_GOOD: dict = {}   # имя → последнее удачное значение
_CHECK_LOGGED: dict = {}      # имя+причина → когда писали в журнал


class _Check:
    __slots__ = ("name", "started", "done", "value", "error", "elapsed", "gave_up")

    def __init__(self, name: str):
        self.name, self.started = name, time.monotonic()
        self.done, self.value, self.error, self.elapsed = threading.Event(), None, None, None
        self.gave_up = False         # кто-то уже не дождался её в срок: следующие не ждут вовсе


def _check_log_once(key: str, text: str, *args) -> None:
    """Предупреждение в журнал не чаще раза в CHECK_LOG_EVERY на ключ: /tree по висящему корню приходит пачкой."""
    now = time.monotonic()
    if now - _CHECK_LOGGED.get(key, -1e9) < CHECK_LOG_EVERY:
        return
    _CHECK_LOGGED[key] = now
    log.warning(text, *args)


def _check_start(key: str, fn) -> _Check:
    """Запустить `fn` в потоке. Проверка с этим ключом уже идёт — вернуть её, второй поток не заводить: на висящем
    диске каждый запрос плодил бы по зависшему потоку."""
    with _CHECKS_LOCK:
        cur = _CHECKS.get(key)
        if cur is not None and not cur.done.is_set():
            return cur
        job = _CHECKS[key] = _Check(key)

    def work():
        try:
            job.value = fn()
            _CHECK_LAST_GOOD[key] = job.value
        except Exception as e:
            job.error = e
        finally:
            job.elapsed = time.monotonic() - job.started
            job.done.set()
            if job.elapsed >= SLOW_CHECK_LOG_SEC:   # причина видна по журналу, даже когда ответ ушёл без неё
                log.warning("проверка «%s» шла %.1f с%s", key, job.elapsed,
                            f" и упала: {type(job.error).__name__}: {str(job.error)[:150]}" if job.error else "")

    threading.Thread(target=work, name=f"check:{key}", daemon=True).start()
    return job


def run_bounded(checks: dict, timeout: float, scope: str = "", what: str = "") -> dict:
    """Все проверки `{имя: функция}` — разом, каждая в своём потоке, общий срок `timeout`. Итог — `{имя: (ok, value,
    note)}`. Не успела — `ok=False`, `note="не успел: <what><имя>"`, `value` — её последнее удачное значение или None
    (кто не вправе отдать устаревшее, смотрит на `ok`). Упала — `note="ошибка: …"`. Проверку, которая уже висит дольше
    срока, не ждём вовсе: ответ не складывается из таймаутов."""
    jobs = {n: _check_start(f"{scope}:{n}" if scope else n, fn) for n, fn in checks.items()}
    end = time.monotonic() + timeout
    out = {}
    for n, job in jobs.items():
        now = time.monotonic()
        if not job.done.is_set():
            job.done.wait(0.0 if job.gave_up or now - job.started > timeout else max(0.0, end - now))
        if job.done.is_set():
            if job.error is None:
                out[n] = (True, job.value, "")
                continue
            note = f"ошибка: {what}{n}: {type(job.error).__name__}: {str(job.error)[:150]}"
            _check_log_once(job.name + "|error", "проверка «%s» упала: %s", job.name, note)
            out[n] = (False, _CHECK_LAST_GOOD.get(job.name), note)
            continue
        job.gave_up = True
        note = f"не успел: {what}{n}"
        _check_log_once(job.name + "|late", "проверка «%s» не успела за %.1f с, идёт уже %.1f с", job.name, timeout,
                        time.monotonic() - job.started)
        out[n] = (False, _CHECK_LAST_GOOD.get(job.name), note)
    return out


_ROOT_RESOLVED: dict = {}     # корень из data_roots → (когда раскрыт, Path)


def _root_raws() -> list[str]:
    return [raw.strip() for raw in CONFIG.get("data_roots", "").split(";") if raw.strip()]


def _resolve_root(raw: str) -> Path:
    path = Path(raw).resolve()
    _ROOT_RESOLVED[raw] = (time.monotonic(), path)
    return path


def _roots_resolved(timeout: float | None = None) -> dict:
    """`{корень из data_roots: (Path | None, пояснение)}`. Свежо раскрытый (ROOTS_RESOLVE_TTL) берётся без потока;
    остальные раскрываются разом с пределом. Не раскрылся — прошлый путь, если был, иначе None и пояснение."""
    timeout = ROOTS_TIMEOUT if timeout is None else timeout
    raws = _root_raws()
    now = time.monotonic()
    out: dict = {}
    todo: dict = {}
    for raw in raws:
        hit = _ROOT_RESOLVED.get(raw)
        if hit is not None and now - hit[0] < ROOTS_RESOLVE_TTL:
            out[raw] = (hit[1], "")
        else:
            todo[raw] = (lambda raw=raw: _resolve_root(raw))
    if todo:
        for raw, (ok, val, note) in run_bounded(todo, timeout, scope="resolve", what="корень ").items():
            hit = _ROOT_RESOLVED.get(raw)
            out[raw] = (val, "") if ok else (hit[1] if hit else val, note)
    return {raw: out[raw] for raw in raws}


def _roots() -> list[Path]:
    """Корни данных, которые раскрылись. Висящий корень не задерживает остальные и не роняет запрос."""
    return [p for p, _ in _roots_resolved().values() if p is not None]


def roots_report(timeout: float | None = None) -> list[dict]:
    """Состояние каждого корня из data_roots — как `root_state`, а не раскрылся или не ответил за срок —
    `exists: None` и `error: "не успел: корень …"`: «не знаем» не равно «корня нет» (9340)."""
    timeout = ROOTS_TIMEOUT if timeout is None else timeout
    t0 = time.monotonic()
    resolved = _roots_resolved(timeout)
    paths = {raw: p for raw, (p, _) in resolved.items() if p is not None}
    states = run_bounded({raw: (lambda p=p: root_state(p)) for raw, p in paths.items()},
                         max(0.5, timeout - (time.monotonic() - t0)), scope="exists", what="корень ")
    out = []
    for raw, (p, note) in resolved.items():
        if p is None:
            out.append({"path": raw, "exists": None, "error": note or f"не успел: корень {raw}"})
            continue
        ok, val, snote = states[raw]
        out.append(val if ok else {"path": str(p), "exists": None, "error": snote})
    return out


def roots_alive() -> list[Path]:
    """Корни, о которых точно известно «есть»: по ним можно ходить без риска зависнуть на мёртвом томе."""
    return [Path(s["path"]) for s in roots_report() if s.get("exists") is True]


def root_state(root: Path) -> dict:
    """Есть ли корень: `{path, exists}`, не спросить — ещё `error`. `Path.exists()` глотает не все ошибки Windows:
    буква без тома (LAB-2, 31.12.2026: WinError 87) бросает исключение, а не отвечает «нет»."""
    try:
        return {"path": str(root), "exists": root.exists()}
    except OSError as e:
        return {"path": str(root), "exists": False, "error": str(e)[:200]}


def safe_path(raw: str) -> Path | None:
    """Путь внутри разрешённых корней либо None.

    resolve() снимает `..` и раскрывает симлинки — сравнение уже настоящих путей.
    """
    if not raw:
        return None
    try:
        target = Path(raw).resolve()
    except Exception:
        return None
    for root in _roots():
        try:
            target.relative_to(root)
            return target
        except ValueError:
            continue
    return pc3000_task_path(target)


# ── задачи PC-3000 на системном томе: только чтение (#6028) ──
# Виктор 09.12 ~16:46: «Открыть папки PC-3000» — серверу на чтение (опись /tree и файл /file) папки задач в
# …\ACE Lab\PC-3000*\Bin\<задача>; Windows, профили и ключи станции закрыты. Задачи, заведённые руками, PC-3000 кладёт
# туда, а data_roots C: не включает: индекс (/disks) видел 535 таких папок на LAB-2, открыть не мог ни одну.
# Открыто ровно то, что ниже: сам Bin (программа, её настройки и ключи), служебные подпапки (!Profiles, Repository…)
# и папки без признаков задачи — нет. safe_path зовут только GET /tree и GET /file: запись, корзина и удаление
# сюда не ведут (корзина — datapool.Trash, системный том у неё закрыт своим запретом, #5323).
PC3000_BINS_TTL_SEC = 600
_PC3000_BINS: dict = {"at": None, "bins": []}
_PC3000_BINS_LOCK = threading.Lock()


def pc3000_read_bins() -> list[Path]:
    """Папки Bin PC-3000 этой машины (как их находит индекс — datapool.pc3000_task_roots), внутри которых задачи
    открыты на чтение. `pc3000_read = off` в agent.ini — закрыть. Перечень освежается раз в 10 минут: PC-3000
    поставили или переставили — агента перезапускать не нужно."""
    if str(CONFIG.get("pc3000_read", "on")).strip().lower() in ("0", "off", "false", "no"):
        return []
    # Замок держит и опрос реестра/дисков (datapool.pc3000_task_roots): завис он — /tree, /file и /health встали бы
    # за ним все. Не дождались — отдаём прошлый перечень (9340).
    if not _PC3000_BINS_LOCK.acquire(timeout=PC3000_BINS_LOCK_WAIT):
        _check_log_once("pc3000_bins|lock", "перечень папок PC-3000 обновляется дольше %.1f с — отдаю прошлый",
                        PC3000_BINS_LOCK_WAIT)
        return list(_PC3000_BINS["bins"])
    try:
        now = time.monotonic()
        if _PC3000_BINS["at"] is not None and now - _PC3000_BINS["at"] < PC3000_BINS_TTL_SEC:
            return list(_PC3000_BINS["bins"])
        bins: list[Path] = []
        try:
            import datapool
            for raw, _product in datapool.pc3000_task_roots():
                try:
                    bins.append(Path(raw).resolve())
                except Exception as e:
                    log.warning("папка PC-3000 %s не раскрывается: %s", raw, e)
        except Exception as e:  # ImportError — datapool ещё не доехал (см. start_datapool), прочее — реестр
            log.warning("папки задач PC-3000 не найдены: %s", e)
        _PC3000_BINS.update(at=now, bins=bins)
        return list(bins)
    finally:
        _PC3000_BINS_LOCK.release()


def pc3000_task_path(target: Path) -> Path | None:
    """`target` (уже resolve) лежит внутри папки задачи PC-3000 (Bin\\<задача>\\…) — он же, иначе None.
    Сам Bin и всё, что не задача, — None."""
    for b in pc3000_read_bins():
        try:
            rel = target.relative_to(b)
        except ValueError:
            continue
        if not rel.parts:
            return None
        try:
            import datapool
            ok = datapool.is_pc3000_task_dir(str(b / rel.parts[0]))
        except Exception as e:
            log.warning("проверка задачи PC-3000 %s: %s", b / rel.parts[0], e)
            ok = False
        return target if ok else None
    return None


# ── задания: файлы ──

def jobs_root() -> Path | None:
    raw = (CONFIG.get("jobs_dir") or "").strip()
    return Path(raw).resolve() if raw else None


def job_dir(job_id: str) -> Path | None:
    """Папка задания внутри `jobs_dir` или None (нет jobs_dir / кривой id)."""
    root = jobs_root()
    if root is None or not isinstance(job_id, str) or not JOB_ID_RE.match(job_id):
        return None
    d = (root / job_id).resolve()
    try:
        d.relative_to(root)
    except ValueError:
        return None
    return d


def write_atomic(path: Path, data: bytes) -> None:
    """Записать целиком или никак: исполнитель не увидит недописанный файл."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                # недописанная последняя строка исполнителя — пропускаем, на следующем опросе будет целой
                log.warning("битая строка в %s: %r", path, line[:120])
                continue
            if isinstance(rec, dict):
                out.append(rec)
    return out


def append_once(path: Path, key: str, record: dict) -> bool:
    """Дописать строку, если записи с тем же `key` ещё нет. True — дописали."""
    with _APPEND_LOCK:
        if any(r.get(key) == record[key] for r in read_jsonl(path)):
            return False
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return True


def job_state(d: Path) -> str:
    """Состояние задания: `state.json` исполнителя, поверх — `cancel` агента. События не читаются."""
    state = "queued"
    st_file = d / "state.json"
    if st_file.exists():
        try:
            state = json.loads(st_file.read_text(encoding="utf-8")).get("state") or state
        except (ValueError, AttributeError):
            pass
    if (d / "cancel").exists() and state in ("queued", "running", "waiting_answer", "waiting_selection"):
        state = "cancel_requested"
    return state


def job_status(d: Path, since: int) -> dict:
    """Состояние задания и события с seq > since (не больше MAX_EVENTS_PER_REPLY)."""
    state = job_state(d)
    events = [e for e in read_jsonl(d / "events.jsonl")
              if isinstance(e.get("seq"), int) and e["seq"] > since]
    events.sort(key=lambda e: e["seq"])
    return {"job_id": d.name, "state": state,
            "events": events[:MAX_EVENTS_PER_REPLY], "more": len(events) > MAX_EVENTS_PER_REPLY}


def _mtime_iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def list_jobs() -> list[dict]:
    """Все задания `jobs_dir`: только папки с job.json (рядом лежит `_runner.json` и прочее).

    Сервер по этому списку находит и задания, заведённые на станции руками (ТЗ §10б п.2).
    """
    root = jobs_root()
    if root is None or not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir()):
        if not d.is_dir() or not JOB_ID_RE.match(d.name) or not (d / "job.json").is_file():
            continue
        st = job_status(d, 0)
        events = st["events"]
        mt = [p.stat().st_mtime for p in (d / "job.json", d / "state.json", d / "events.jsonl") if p.exists()]
        order_ref = None
        try:
            order_ref = json.loads((d / "job.json").read_text(encoding="utf-8")).get("order_ref")
        except (ValueError, OSError, AttributeError):
            pass
        out.append({"job_id": d.name, "order_ref": order_ref, "state": st["state"],
                    "last_seq": max((e["seq"] for e in events), default=0),
                    "updated_at": _mtime_iso(max(mt, default=None))})
    return out


def list_job_files(d: Path, max_entries: int = MAX_JOB_FILES) -> dict:
    """Опись папки задания: путь от папки (через «/»), размер, mtime. Недописанные `.tmp` не отдаём."""
    files, truncated = [], False
    for dirpath, dirnames, filenames in os.walk(d):
        dirnames.sort()
        for fn in sorted(filenames):
            if fn.endswith(".tmp"):
                continue
            p = Path(dirpath) / fn
            try:
                st = p.stat()
            except OSError:
                continue
            files.append({"name": p.relative_to(d).as_posix(), "size": st.st_size,
                          "mtime": _mtime_iso(st.st_mtime)})
            if len(files) >= max_entries:
                truncated = True
                break
        if truncated:
            break
    return {"job_id": d.name, "files": files, "count": len(files), "truncated": truncated}


def runner_pulse(now: float | None = None) -> dict | None:
    """`jobs_dir/_runner.json` исполнителя (он перезаписывает его каждый проход) + жив ли он.

    Мёртв — если `at` старше трёх `poll_seconds` (договорённость со станцией 17.11). `now` — для проверок.
    """
    root = jobs_root()
    if root is None:
        return None
    p = root / "_runner.json"
    if not p.is_file():
        return {"present": False, "alive": False}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {"present": True, "alive": False, "error": "не читается"}
    if not isinstance(data, dict):
        return {"present": True, "alive": False, "error": "не объект"}
    alive, age = False, None
    at = _iso_ts(data.get("at"))
    if at is not None:
        age = (time.time() if now is None else now) - at
        try:
            alive = age <= 3 * float(data.get("poll_seconds") or 60)
        except (ValueError, TypeError):
            pass
    return {"present": True, "alive": alive, "age_sec": None if age is None else int(age), **data}


def _volume_info(letter: str) -> dict:
    import ctypes
    k32 = ctypes.windll.kernel32
    root = f"{letter}:\\"
    kinds = {2: "removable", 3: "fixed", 4: "network", 5: "cdrom", 6: "ramdisk"}
    info = {"letter": letter, "type": kinds.get(k32.GetDriveTypeW(root), "unknown")}
    label = ctypes.create_unicode_buffer(261)
    fs = ctypes.create_unicode_buffer(261)
    serial = ctypes.c_uint32()
    if k32.GetVolumeInformationW(root, label, 261, ctypes.byref(serial), None, None, fs, 261):
        info.update(label=label.value, fs=fs.value, volume_serial=f"{serial.value:08X}")
        try:
            du = shutil.disk_usage(root)
            info.update(total=du.total, free=du.free)
        except OSError:
            pass
    else:
        info["ready"] = False
    return info


def list_volumes(timeout: float = VOLUME_TIMEOUT) -> list[dict]:
    """Тома Windows: буква, метка, ФС, объём, свободно.

    Каждый том — в своём потоке с пределом: отвалившийся сетевой или USB-том (M: 17.11 15:42)
    может держать вызов долго, а сводка станции не должна от этого висеть.
    """
    if os.name != "nt":
        return []
    import ctypes
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    out = []
    for i in range(26):
        if not mask & (1 << i):
            continue
        letter = chr(ord("A") + i)
        box: dict = {}
        t = threading.Thread(target=lambda l=letter: box.update(_volume_info(l)), daemon=True)
        t.start()
        t.join(timeout)
        out.append(box if box else {"letter": letter, "ready": False, "error": "timeout"})
    return out


def log_tails(lines: int) -> list[dict]:
    """Хвосты `*.log` из папки журнала агента (там же журнал исполнителя). Только эта папка."""
    logfile = CONFIG.get("logfile")
    if not logfile:
        return []
    folder = Path(logfile).resolve().parent
    out = []
    for p in sorted(folder.glob("*.log")):
        try:
            with open(p, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - LOG_TAIL_BYTES))
                tail = f.read().decode("utf-8", errors="replace").splitlines()[-lines:]
            out.append({"name": p.name, "size": size, "mtime": _mtime_iso(p.stat().st_mtime), "tail": tail})
        except OSError as e:
            out.append({"name": p.name, "error": str(e)[:200]})
    return out


def _is_volume_root(p: Path) -> bool:
    return p == p.parent


def scan_tree(base: Path, max_entries: int = 200_000) -> dict:
    """Плоский список файлов под base: путь, размер, mtime. Чего в описи нет, она говорит сама (1.22, #10624).

    Папки «$…» пропускаются только в корне тома: там это служебное самой станции ($RECYCLE.BIN, $WinREAgent), их имена —
    в `skipped_dirs`. Внутри папки данных «$RECYCLE.BIN» и «$R1A2B3C» — файлы клиента, найденные в его корзине.
    `unreadable` — сколько папок и файлов обход не смог прочитать (длинные пути Windows — #5912)."""
    files, total, truncated, skipped, unreadable = [], 0, False, [], 0

    def failed(_err: OSError) -> None:
        nonlocal unreadable
        unreadable += 1

    at_root = _is_volume_root(base)
    for dirpath, dirnames, filenames in os.walk(base, onerror=failed):
        if at_root and Path(dirpath) == base:
            skipped = sorted(d for d in dirnames if d.startswith("$"))
            dirnames[:] = [d for d in dirnames if not d.startswith("$")]
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                st = p.stat()
            except OSError:
                unreadable += 1
                continue
            files.append({
                "path": str(p),
                "rel": str(p.relative_to(base)),
                "size": st.st_size,
                "mtime": int(st.st_mtime),
            })
            total += st.st_size
            if len(files) >= max_entries:
                truncated = True
                break
        if truncated:
            break
    return {"base": str(base), "files": files, "count": len(files),
            "bytes": total, "truncated": truncated, "skipped_dirs": skipped, "unreadable": unreadable}


# ── приём соединений (1.23, #11466) ──
HANDSHAKE_TIMEOUT_SEC = 10.0     # всё рукопожатие TLS целиком, а не каждое чтение из сокета
REQUEST_WAIT_SEC = 30.0          # рукопожатие прошло — за сколько клиент обязан прислать строку запроса
LISTEN_BACKLOG = 128             # у socketserver — 5: пять повисших в очереди, и новым — таймаут соединения
HANDSHAKE_LOG_EVERY_SEC = 60.0   # строка журнала на одну причину — не чаще; пропущенные — числом в следующей


def handshake_reason(e: Exception) -> str:
    """Почему рукопожатие не состоялось — словами. Набор причин конечен: по ним считается частота строк журнала."""
    if isinstance(e, TimeoutError):
        return "клиент молчит"
    if isinstance(e, (ssl.SSLEOFError, ssl.SSLZeroReturnError, ConnectionError)):
        return "клиент оборвал соединение"
    if isinstance(e, ssl.SSLError):
        return f"не TLS или чужие настройки: {e.reason or type(e).__name__}"
    return f"{type(e).__name__} {getattr(e, 'winerror', None) or getattr(e, 'errno', None) or ''}".strip()


class AgentServer(ThreadingHTTPServer):
    """HTTPS-сервер агента: цикл приёма только принимает, рукопожатие TLS — в потоке клиента и с пределом времени.

    Слушающий сокет в TLS НЕ оборачивать: тогда рукопожатие идёт внутри accept(), и один молчащий клиент запирает
    станцию для всех (LAB-VLAD 30.12.2026, 17:44–17:53)."""

    request_queue_size = LISTEN_BACKLOG

    def __init__(self, address, handler, tls: ssl.SSLContext):
        self.tls = tls
        self._conn_lock = threading.Lock()
        self._conn = {"now": 0, "handshaking": 0, "peak": 0, "accepted": 0, "handshake_failed": 0}
        self._last_failed: dict | None = None
        self._failed_logged: dict[str, list] = {}      # причина → [когда писали, сколько пропустили]
        super().__init__(address, handler)

    def finish_request(self, request, client_address):
        started, tls = time.monotonic(), None
        with self._conn_lock:
            c = self._conn
            c["accepted"] += 1
            c["now"] += 1
            c["handshaking"] += 1
            c["peak"] = max(c["peak"], c["now"])
        try:
            try:
                request.settimeout(HANDSHAKE_TIMEOUT_SEC)
                tls = self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
                tls.do_handshake()
            except (OSError, ValueError) as e:         # ssl.SSLError и TimeoutError — тоже OSError
                self._handshake_failed(e, client_address, time.monotonic() - started)
                return
            finally:
                with self._conn_lock:
                    self._conn["handshaking"] -= 1
            tls.settimeout(REQUEST_WAIT_SEC)           # снимет Handler.parse_request
            self.RequestHandlerClass(tls, client_address, self)
        finally:
            if tls is not None:                        # wrap_socket забрал сокет себе: request уже пустой
                self.shutdown_request(tls)
            with self._conn_lock:
                self._conn["now"] -= 1

    def _handshake_failed(self, e: Exception, client_address, waited: float) -> None:
        reason, now = handshake_reason(e), time.monotonic()
        addr = "%s:%s" % tuple(client_address[:2])
        with self._conn_lock:
            self._conn["handshake_failed"] += 1
            total = self._conn["handshake_failed"]
            self._last_failed = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "addr": addr,
                                 "reason": reason, "waited_sec": round(waited, 1)}
            seen = self._failed_logged.get(reason)
            if seen and now - seen[0] < HANDSHAKE_LOG_EVERY_SEC:
                seen[1] += 1
                return
            skipped = seen[1] if seen else 0
            self._failed_logged[reason] = [now, 0]
        log.warning("рукопожатие не состоялось: %s — %s, ждали %.1f с%s; всего с запуска: %d", addr, reason, waited,
                    f"; таких же без строки: {skipped}" if skipped else "", total)

    def connections(self) -> dict:
        with self._conn_lock:
            return {**self._conn, "last_failed": self._last_failed, "backlog": self.request_queue_size,
                    "handshake_timeout_sec": HANDSHAKE_TIMEOUT_SEC}


def connections_health(server) -> dict | None:
    """Блок `connections` в /health. `now` считает и сам этот запрос. Не наш сервер (тесты без TLS) — None."""
    fn = getattr(server, "connections", None)
    return fn() if callable(fn) else None


def _jobs_exist() -> bool:
    jr = jobs_root()
    return bool(jr) and jr.exists()


def _rlab_health() -> dict | None:
    if RLAB is None:
        return None
    return {"ref": RLAB.current_ref() or None, "prev": RLAB.prev_ref() or None,
            "at": RLAB.pointer_read().get("at"), "listing_tool": bool(RLAB.listing_tool())}


def build_health(server, deadline: float | None = None) -> dict:
    """Ответ GET /health. Каждая проверка — в потоке с пределом (`run_bounded`), все разом: на тормозящем или мёртвом
    диске ответ приходит в срок, без неё (9340, 9333; обновлятор ждёт 5 с на попытку).

    Не успела или упала — название в `late` («не успел: …») / `failed`, а поле — последнее удачное значение, если
    ему можно верить без свежей проверки (hands, opened, delivery, commit…). «Занята ли станция» устаревшим не
    отдаётся: `restart_hold` при срыве — строка «не успел: …», обновлятор такую откладывает, а не считает станцию
    свободной; `exec_running` и `exec_left` — None."""
    deadline = HEALTH_DEADLINE if deadline is None else deadline
    t0 = time.monotonic()
    checks = {
        "roots": lambda: roots_report(min(ROOTS_TIMEOUT, max(0.5, deadline - 1.0))),
        "pc3000_read": lambda: [str(b) for b in pc3000_read_bins()],
        "jobs": _jobs_exist,
        "commit": git_commit,
        "delivery": delivery_health,
        "exec_running": exec_running,
        "restart_hold": restart_hold,
        "exec_left": exec_left,
        "connections": lambda: connections_health(server),
        "hands": hands_health,
        "who": station_who,
        "opened": opened_health,
        "memory": process_memory,
        "rlab": _rlab_health,
    }
    res = run_bounded(checks, deadline, scope="health")
    late: list[str] = []
    failed: list[str] = []

    def got(name: str, default=None, stale_ok: bool = True):
        ok, val, note = res[name]
        if ok:
            return val
        (late if note.startswith("не успел") else failed).append(note)
        return val if stale_ok and val is not None else default

    roots = got("roots", [{"path": raw, "exists": None, "error": res["roots"][2]} for raw in _root_raws()],
                stale_ok=False)
    late += [s["error"] for s in roots if str(s.get("error", "")).startswith("не успел")]
    hold = got("restart_hold", [f"{res['restart_hold'][2]}: что оборвёт перезапуск, неизвестно"], stale_ok=False)
    out = {"ok": True, "name": CONFIG.get("name", ""), "version": VERSION, "roots": roots,
           # папки Bin PC-3000, чьи задачи открыты на чтение мимо data_roots (#6028)
           "pc3000_read": got("pc3000_read", []),
           "jobs": got("jobs", False), "commit": got("commit", ""),
           "disks_index": POOL is not None, "folder_sizes": SIZER is not None,
           "folder_trash": TRASH is not None,
           "delivery": bool(COPIER and COPIER.root), "exec": exec_enabled(),
           **got("delivery", {}),
           # станция проверяет разрешение сервера у /exec: по этому полю сервер понимает,
           # что кнопка Виктора действует (`lab_exec_gate._agent_requires_approval`)
           "exec_approval": True,
           # 1.17 (#6943): итог команды по номеру (`GET /exec/<номер>`), команда без ожидания
           # ответа (`async`) и её предел; keepalive на соединениях
           "exec_result": True, "exec_async": True,
           "exec_max_timeout": {"sync": EXEC_MAX_TIMEOUT, "async": EXEC_ASYNC_MAX_TIMEOUT},
           "tcp_keepalive": {"idle_ms": TCP_KEEPALIVE_IDLE_MS, "interval_ms": TCP_KEEPALIVE_INTERVAL_MS},
           # 1.20 (#7262): идущие команды сервера и что оборвёт перезапуск агента — по этому
           # полю обновлятор откладывает установку (`updater.py: restart_hold`)
           "exec_running": got("exec_running", None, stale_ok=False), "restart_hold": hold,
           # 1.21 (#10419, #7863): процессы, оставленные заявками, чья программа уже вышла
           "exec_left": got("exec_left", None, stale_ok=False),
           # 1.23 (#11466): соединения сейчас и несостоявшиеся рукопожатия TLS
           "connections": got("connections"),
           # есть ли «руки» на станции: помощник PC-3000 в сессии пользователя (задача 4820)
           "hands": got("hands"),
           # кем работает агент и что он сам донастроил в agent.ini (задача 4872):
           # по этому видно, хватает ли ему прав вместо человека на станции
           "who": got("who"), "ready": CONFIG.get("_ready") or {},
           # что открыто сейчас и что было перед последней перезагрузкой (задача 4873)
           "opened": got("opened"),
           "listings": LISTINGS is not None, "pc3000": pc3000mon is not None,
           # сколько памяти занимает сам агент: по ней сторож видит утечку (задача 5306)
           "memory": got("memory"),
           # какая версия Recovery Lab стоит на станции (задача 4688)
           "rlab": got("rlab")}
    # 1.24 (#9340): какие проверки не успели или упали и за сколько собран весь ответ
    out["late"], out["failed"] = late, failed
    out["health_ms"] = int((time.monotonic() - t0) * 1000)
    return out


def build_rlab(deadline: float | None = None) -> dict:
    """Ответ GET /rlab с пределом по каждой проверке (9340). Занятость не успела — `busy` говорит «не знаю» и не
    пуст: сервер и обновлятор «станция свободна» по молчанию не прочтут."""
    deadline = RLAB_DEADLINE if deadline is None else deadline
    checks = {"status": RLAB.status, "load": station_load, "watch_pass": watch_pass, "revision": git_commit,
              "incoming": lambda: INCOMING.items() if INCOMING else []}
    res = run_bounded(checks, deadline, scope="rlab")
    late = [note for ok, _v, note in res.values() if not ok]
    status = res["status"][1] or {}
    load = res["load"][1] if res["load"][0] else {
        "busy": [f"{res['load'][2]}: занята ли станция, неизвестно"], "watching": [], "stale": []}
    wp = res["watch_pass"][1] if res["watch_pass"][0] else None
    with AFTER_LOCK:
        after = dict(AFTER)
    return dict(status, busy=load["busy"], stale=load["stale"], watching=load["watching"],
                watch_pass=({k: v for k, v in wp.items() if k != "_t"} if wp else None),
                after_activate=after or None,
                station={"revision": res["revision"][1] or "", "version": VERSION,
                         "incoming": res["incoming"][1] or []},
                late=late)


def make_server(host: str, port: int, certfile: str, keyfile: str) -> AgentServer:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
    return AgentServer((host, port), Handler, ctx)


class Handler(BaseHTTPRequestHandler):
    server_version = f"LabAgent/{VERSION}"

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    def setup(self):
        super().setup()
        # 1.17 (#6943): ответ на долгий запрос уходит в соединение, которое молчало минутами; роутер офиса такое
        # забывает, и ответ пропадает (№88, №129, №140). Пробы раз в минуту держат соединение живым.
        tcp_keepalive(self.connection)

    def parse_request(self):
        """Запрос разобран — предел ожидания (`AgentServer.finish_request`) снят: тело, долгая заявка и отдача
        файла идут сколько идут. До этого места предел действует: молчун после рукопожатия поток не держит."""
        ok = super().parse_request()
        self.connection.settimeout(None)
        return ok

    # ── проверки ──

    def _client_allowed(self) -> bool:
        allow = [a.strip() for a in CONFIG.get("allow_ips", "").split(",") if a.strip()]
        if not allow:
            return True  # пусто = без ограничения (см. README, так делать не надо)
        return self.client_address[0] in allow

    def _token_ok(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        # compare_digest — чтобы по времени ответа нельзя было подбирать токен
        return hmac.compare_digest(header[7:].strip(), CONFIG.get("token", ""))

    def _guard(self, loopback_ok: bool = False) -> bool:
        # /health с этой же машины — без списка IP (токен всё равно нужен): обновлятор проверяет агента
        # после установки на 127.0.0.1, а allow_ips на станции — только адрес сервера (LAB-VLAD 18.11 ~04:35:
        # иначе любое автообновление кончалось бы откатом).
        local = loopback_ok and self.client_address[0] in ("127.0.0.1", "::1")
        if not local and not self._client_allowed():
            log.warning("отказ по IP: %s", self.client_address[0])
            self._json({"error": "forbidden"}, 403)
            return False
        if not self._token_ok():
            log.warning("отказ по токену: %s", self.client_address[0])
            self._json({"error": "unauthorized"}, 401)
            return False
        return True

    def _json(self, payload: dict, code: int = 200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ── маршруты ──

    def do_GET(self):
        parsed = urlparse(self.path)
        q = parse_qs(parsed.query)
        route = parsed.path.rstrip("/") or "/"
        if not self._guard(loopback_ok=(route == "/health")):
            return

        try:
            if route == "/health":
                self._json(build_health(self.server))

            elif route == "/pc3000":
                if pc3000mon is None:
                    self._json({"error": "pc3000 monitor unavailable"}, 404)
                    return
                self._json(pc3000mon.snapshot())

            elif route == "/hardware":
                if pc3000mon is None:
                    self._json({"error": "pc3000 monitor unavailable"}, 404)
                    return
                self._json(pc3000mon.hardware(force=(q.get("refresh") or [""])[0] in ("1", "true")))

            elif route.startswith("/hands/"):
                self._get_hands(route)

            elif route == "/opened":
                self._get_opened(q)

            elif route == "/listings":
                if LISTINGS is None:
                    self._json({"error": "listings disabled (no listing_tool)"}, 404)
                    return
                self._json({"items": LISTINGS.list()})

            elif route.startswith("/listings/"):
                parts = route.split("/")            # ['', 'listings', id] или [..., id, 'file']
                if LISTINGS is None or len(parts) not in (3, 4):
                    self._json({"error": "not found"}, 404)
                    return
                if len(parts) == 4 and parts[3] == "file":
                    target = LISTINGS.file(parts[2], (q.get("name") or [""])[0])
                    if not target:
                        self._json({"error": "no such file"}, 404)
                        return
                    self._send_file(target)
                    return
                st = LISTINGS.status(parts[2])
                if not st:
                    self._json({"error": "no such listing"}, 404)
                    return
                self._json(st)

            elif route == "/disks":
                if POOL is None:
                    self._json({"error": "disks index disabled (index = off)"}, 404)
                    return
                if (q.get("refresh") or [""])[0] in ("1", "true"):
                    POOL.request()
                out = pc3000_annotate(POOL.snapshot())
                # размеры считает отдельный поток: видно, какую папку он считает сейчас и сколько уже знает
                out["sizes"] = ({"enabled": False} if SIZER is None else
                                {"enabled": True, "busy": SIZER.busy, "known": len(SIZER.all()),
                                 "todo": len(SIZER.stale_folders())})
                self._json(out)

            elif route == "/folders/trash":
                if TRASH is None:
                    self._json({"error": "folder trash disabled (no disks index)"}, 404)
                    return
                import datapool
                self._json({"enabled": True, "trash_name": datapool.TRASH_NAME,
                            "items": TRASH.list((q.get("state") or [""])[0])})

            elif route == "/delivery/copies":
                self._json({"enabled": bool(COPIER and COPIER.root),
                            "root": COPIER.root if COPIER else "", "items": COPIER.list() if COPIER else [],
                            "probe": COPIER.probe_status() if COPIER and COPIER.root else None})

            elif route.startswith("/delivery/copies/"):
                item = COPIER.get(route.rsplit("/", 1)[1]) if COPIER else None
                if not item:
                    self._json({"error": "no such copy"}, 404)
                    return
                self._json(item)

            elif route == "/rlab":
                if RLAB is None:
                    self._json({"error": "rlab disabled (нет rlab.py)"}, 404)
                    return
                self._json(build_rlab())

            elif route == "/station":
                try:
                    lines = max(0, min(MAX_LOG_LINES, int((q.get("lines") or ["50"])[0])))
                except ValueError:
                    self._json({"error": "lines must be int"}, 400)
                    return
                self._json({"name": CONFIG.get("name", ""), "agent_version": VERSION,
                            "now": _mtime_iso(datetime.now(timezone.utc).timestamp()),
                            "runner": runner_pulse(), "volumes": list_volumes(),
                            "memory": process_memory(),
                            "logs": log_tails(lines),
                            # может ли агент писать в шару выдачи из своей сессии (S4U — без сетевых учёток)
                            "delivery": COPIER.probe_status() if COPIER and COPIER.root else None})

            elif route == "/jobs":
                if jobs_root() is None:
                    self._json({"error": "jobs disabled (no jobs_dir)"}, 404)
                    return
                self._json({"jobs": list_jobs(), "runner": runner_pulse()})

            elif route == "/order-dir":
                num = (q.get("num") or [""])[0].strip()
                if not num:
                    self._json({"error": "num required"}, 400)
                    return
                self._json(self._find_order_dir(num))

            elif route == "/tree":
                target = safe_path((q.get("path") or [""])[0])
                if not target or not target.is_dir():
                    self._json({"error": "path not allowed or not a directory"}, 400)
                    return
                self._json(scan_tree(target))

            elif route == "/file":
                self._send_file(safe_path((q.get("path") or [""])[0]))

            elif route.startswith("/jobs/"):
                self._get_job(route, q)

            elif route.startswith("/exec/"):
                self._get_exec_result(route)

            elif route == "/screenshot":
                # без name — свежий кадр помощника из сессии пользователя; с name — кадр из ленты
                self._send_screen((q.get("name") or [""])[0])

            elif route == "/screenshots":
                import screen
                rec = screen.Recorder(screens_dir())
                since = float((q.get("since") or ["0"])[0] or 0)
                try:
                    _, age = screen.read_latest(screens_dir(), float(CONFIG.get("screen_max_age_sec", 120)))
                    latest = {"ok": True, "age_sec": int(age)}
                except screen.ScreenError as e:
                    latest = {"ok": False, "error": str(e)}
                self._json({"enabled": True, "interval_sec": int(CONFIG.get("screen_interval_sec", 300)),
                            "latest": latest, "last_error": None if latest["ok"] else latest["error"],
                            "items": rec.listing(since)})

            else:
                self._json({"error": "not found"}, 404)

        except Exception as e:
            log.exception("ошибка обработки %s", route)
            self._json({"error": str(e)[:200]}, 500)

    def do_POST(self):
        if not self._guard():
            return
        route = urlparse(self.path).path.rstrip("/") or "/"
        try:
            if route == "/jobs":
                self._post_create_job()
            elif route == "/delivery/copy":
                body = self._read_json()
                if body is None:
                    return
                if COPIER is None:
                    self._json({"error": "delivery disabled"}, 404)
                    return
                item, err = COPIER.start(str(body.get("src") or ""), ref=str(body.get("ref") or ""))
                if err:
                    self._json({"error": err}, 409)
                    return
                log.info("выгрузка: %s → %s (запрос бэка)", item["src"], item["dst"])
                self._json({"ok": True, "copy": item})
            elif route == "/delivery/setup":
                self._post_delivery_setup()
            elif route.startswith("/delivery/copies/") and route.endswith("/cancel"):
                if COPIER is None:
                    self._json({"error": "delivery disabled"}, 404)
                    return
                item, err = COPIER.cancel(route.split("/")[3])
                if err:
                    self._json({"error": err}, 404)
                    return
                log.info("выгрузка %s: отмена (запрос бэка), состояние %s", item["id"], item["state"])
                self._json({"ok": True, "copy": item})
            elif route == "/listings":
                body = self._read_json()
                if body is None:
                    return
                if LISTINGS is None:
                    self._json({"error": "listings disabled (no listing_tool)"}, 404)
                    return
                item, err = LISTINGS.start(str(body.get("path") or ""), str(body.get("order") or ""),
                                           body.get("volumes"), body.get("pbr_base"))
                if err:
                    self._json({"error": err}, 409)
                    return
                self._json({"ok": True, "listing": item})
            elif route.startswith("/listings/") and route.endswith("/cancel"):
                bid = route.split("/")[2]
                if LISTINGS is None or not LISTINGS.cancel(bid):
                    self._json({"error": "not running"}, 404)
                    return
                self._json({"ok": True})
            elif route in ("/folders/trash", "/folders/delete", "/folders/restore", "/folders/purge"):
                self._post_folder_action(route)
            elif route in ("/rlab/release", "/rlab/activate", "/rlab/rollback", "/station/release"):
                self._post_rlab(route)
            elif route == "/exec":
                self._post_exec()
            elif route.startswith("/hands/"):
                self._post_hands(route)
            elif route.startswith("/jobs/"):
                self._post_job_action(route)
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            log.exception("ошибка обработки POST %s", route)
            self._json({"error": str(e)[:200]}, 500)

    def _post_delivery_setup(self):
        """`POST /delivery/setup {root, user, password}` (1.9, #6442): шара выдачи и учётка от сервера. Пароль в ответ и
        в журнал не попадает — только отпечаток."""
        body = self._read_json()
        if body is None:
            return
        if COPIER is None:
            self._json({"error": "delivery disabled"}, 404)
            return
        try:
            info = COPIER.configure(str(body.get("root") or ""), str(body.get("user") or ""),
                                    str(body.get("password") or ""))
        except ValueError as e:
            self._json({"ok": False, "error": str(e)}, 409)
            return
        COPIER.probe_status(max_age=0)                       # проверка записи — в фоне, итог — в /health
        self._json({"ok": True, **info})

    def _post_exec(self):
        """`POST /exec {cmd, shell?: cmd|powershell, cwd?, timeout?, approval}` — только при `exec = on`
        (иначе 404, как будто ручки нет). Ответ — вывод команды; ошибка запуска — 500 с текстом.

        #4570: без годного разрешения сервера (`approval`) — **403**, команда не запускается. Разрешение
        одноразовое и привязано к тексту команды, выписывает его сервер только после нажатия Виктора в Telegram
        (`dashboard/lab_exec_gate.py`). Поэтому «любая команда» значит «любая, которую разрешил человек»."""
        if not exec_enabled():
            self._json({"error": "not found"}, 404)
            return
        body = self._read_json()
        if body is None:
            return
        cmd = str(body.get("cmd") or "").strip()
        shell = str(body.get("shell") or "cmd").strip().lower()
        cwd = str(body.get("cwd") or "").strip() or None
        appr = body.get("approval") if isinstance(body.get("approval"), dict) else {}
        why = check_approval(appr, cmd, shell, cwd)
        if why:
            log.warning("отказ /exec без разрешения (%s): %s", why, (cmd or "")[:200].replace("\n", " ⏎ "))
            self._json({"error": f"нет разрешения сервера: {why}", "need_approval": True}, 403)
            return
        if not cmd:
            self._json({"error": "cmd required"}, 400)
            return
        if shell not in ("cmd", "powershell"):
            self._json({"error": "shell: cmd или powershell"}, 400)
            return
        if cwd and not Path(cwd).is_dir():
            self._json({"error": f"нет папки {cwd}"}, 400)
            return
        detached = body.get("async") is True
        limit = EXEC_ASYNC_MAX_TIMEOUT if detached else EXEC_MAX_TIMEOUT
        try:
            timeout = max(1, min(limit, int(body.get("timeout") or EXEC_DEFAULT_TIMEOUT)))
        except (TypeError, ValueError):
            self._json({"error": "timeout — число секунд"}, 400)
            return
        # Номер расходуется ДО запуска: повтор того же разрешения не выполнит команду второй раз, даже если
        # первая упала или связь оборвалась на ответе.
        nonce = str(appr.get("nonce"))
        if not exec_use_nonce(nonce):
            log.warning("отказ /exec: разрешение %s уже использовано", appr.get("nonce"))
            self._json({"error": "нет разрешения сервера: разрешение уже использовано", "need_approval": True}, 403)
            return
        log.info("разрешение %s принято (разрешил: %s, заявка %s%s)", nonce, appr.get("by") or "?",
                 appr.get("request_id") or "—", ", без ожидания ответа" if detached else "")
        if detached:
            # 1.17 (#6943): ответ сразу, итог — `GET /exec/<номер>`. Соединение не висит на время команды.
            base = exec_begin(appr, shell, cwd, timeout, "async")
            threading.Thread(target=exec_run_recorded, args=(appr, cmd, shell, cwd, timeout, "async", base),
                             name=f"exec-{nonce[:12]}", daemon=True).start()
            self._json({"ok": True, "async": True, "nonce": nonce, "state": "running", "timeout": timeout,
                        "result": f"/exec/{nonce}"}, 202)
            return
        rec = exec_run_recorded(appr, cmd, shell, cwd, timeout, "sync")
        if rec.get("state") == "failed":
            # Как раньше: не запустилась — 500 с текстом (итог с той же ошибкой лежит и в журнале).
            self._json({"error": rec.get("error") or "команда не запустилась", "nonce": nonce}, 500)
            return
        self._json({"ok": True, "nonce": nonce,
                    **{k: rec.get(k) for k in ("exit_code", "stdout", "stderr", "ms", "timed_out", "truncated",
                                              "left", "left_pids")}})

    def _get_exec_result(self, route: str):
        """`GET /exec/<номер>` (1.17, #6943) — итог команды по номеру разрешения: `state` running | done | failed |
        lost (агент перезапускался посреди команды) | unreadable, поля вывода — как в ответе `POST /exec`.
        Итога нет — 404 с `nonce_used`: принимала ли станция этот номер вообще (true — команда была принята, но
        итог не записан: агент до 1.17 или журнал потерян; false — до станции не дошла, не выполнялась)."""
        if not exec_enabled():
            self._json({"error": "not found"}, 404)
            return
        nonce = route[len("/exec/"):]
        if exec_result_path(nonce) is None:
            self._json({"error": "номер разрешения не того вида"}, 400)
            return
        rec = exec_result_read(nonce)
        if rec is None:
            used = exec_nonce_used(nonce)
            self._json({"error": "итога команды по этому номеру нет", "nonce": nonce, "nonce_used": used,
                        "state": "unknown" if used else "not_received"}, 404)
            return
        if rec.get("state") == "running":
            # 1.20 (#7262): ход идущей команды для журнала заявки — сколько идёт и когда агент снимет её сам.
            now_run = next((it for it in exec_running() if it["nonce"] == nonce), None)
            if now_run:
                rec = dict(rec, running_sec=now_run["running_sec"], deadline=now_run["deadline"])
        self._json(rec)

    # ── руки станции (1.9, задача 4820) ──

    def _post_hands(self, route: str):
        """`POST /hands/<действие> {params, approval, engineer_who?, by?}` — заявка помощнику PC-3000.

        Агент только проверяет разрешение сервера (как у /exec) и кладёт подписанную заявку в очередь. Можно
        ли действие, решает Recovery Lab на станции (`guard.check` по `catalog.ACTIONS`) — второго белого
        списка здесь нет. Ответ — `{id}`; сам ответ помощника забирается `GET /hands/<id>`.
        """
        if not hands_enabled():
            self._json({"error": "hands disabled (no hands_secret)"}, 404)
            return
        action = route[len("/hands/"):].strip().strip("/")
        if not HANDS_ACTION_RE.match(action):
            self._json({"error": "действие не того вида: ожидается имя как port.terminate"}, 400)
            return
        body = self._read_json()
        if body is None:
            return
        params = body.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            self._json({"error": "params — объект JSON"}, 400)
            return
        bad = [k for k in HANDS_NET_FORBIDDEN if k in params]
        if bad:
            # Проверяем до расхода номера: иначе разрешение Виктора сгорело бы на заведомо негодной заявке.
            self._json({"error": f"по сети не передаётся: {', '.join(bad)}. hwnd и ID пункта меню меняются от "
                                 f"запуска к запуску, путь скрипта помощник берёт из своей папки — укажите "
                                 f"порт (port) и текст пути пункта меню", "need_approval": False}, 400)
            return
        appr = body.get("approval") if isinstance(body.get("approval"), dict) else {}
        why = check_approval(appr, hands_cmd_text(action, params), HANDS_SHELL, None)
        if why:
            log.warning("отказ /hands/%s без разрешения: %s", action, why)
            self._json({"error": f"нет разрешения сервера: {why}", "need_approval": True}, 403)
            return
        # Номер расходуется ДО записи заявки — ровно как у /exec: заявка, положенная в очередь, уже не
        # отменяется, и повтор того же разрешения не должен нажать в окнах второй раз.
        if not exec_use_nonce(str(appr.get("nonce"))):
            log.warning("отказ /hands/%s: разрешение %s уже использовано", action, appr.get("nonce"))
            self._json({"error": "нет разрешения сервера: разрешение уже использовано", "need_approval": True}, 403)
            return
        request = hands_request(action, params, appr, engineer_who=str(body.get("engineer_who") or ""),
                                actor=str(body.get("by") or "сервер"))
        try:
            hands_put(request)
        except OSError as e:
            # Номер уже израсходован, а заявки нет: повторить по тому же разрешению нельзя, нужна новая заявка.
            log.exception("заявка рук не положена в очередь")
            self._json({"error": f"очередь рук недоступна ({e}) — разрешение израсходовано, нужна новая заявка",
                        "id": request["id"]}, 500)
            return
        log.info("заявка рук %s: действие %s, разрешил %s (заявка сервера %s)", request["id"], action,
                 appr.get("by") or "?", appr.get("request_id") or "—")
        hands = hands_health()
        self._json({"ok": True, "id": request["id"], "action": action, "at": request["время"],
                    # живы ли «руки» прямо сейчас: ответа не будет, пока помощник не запущен
                    "hands_alive": hands.get("alive"), "queue": hands.get("queue")})

    def _get_hands(self, route: str):
        """`GET /hands/<id>` — ответ помощника как есть (вердикт, причина, запись журнала, снимки до и после)
        или 404, пока ответа нет: заявка может ждать своей очереди или выполняться."""
        if not hands_enabled():
            self._json({"error": "hands disabled (no hands_secret)"}, 404)
            return
        ident = route[len("/hands/"):].strip().strip("/")
        if not HANDS_ID_RE.match(ident):
            self._json({"error": "номер заявки не того вида"}, 400)
            return
        answer = hands_answer(ident)
        if answer is None:
            hands = hands_health()
            self._json({"error": "ответа ещё нет", "id": ident, "hands_alive": hands.get("alive"),
                        "queue": hands.get("queue")}, 404)
            return
        self._json(answer)

    def _get_opened(self, q: dict):
        """`GET /opened?history=N&days=N&full=1` — что открыто на станции (1.14, задача 4873).

        Отдаёт четыре вещи: снимок «сейчас», снимок «перед последней перезагрузкой», состояние подъёма
        и план, который ждёт разрешения Виктора. `history=N` добавляет N последних снимков — сервер
        держит у себя историю, чтобы ответить «что было открыто» и после того, как станция её прорежет.
        `full=1` отдаёт снимки целиком (с командными строками); без него — только счёт и состав,
        чтобы ответ не раздувался на каждом опросе пульса.
        """
        snap = _opened_json(OPENED_NOW_FILE)
        if snap is None and not opened_dir().is_dir():
            self._json({"error": "снимков «что открыто» на станции нет: помощник Recovery Lab "
                                 "(opened record) ни разу не отработал", "dir": str(opened_dir()),
                        "health": opened_health()}, 404)
            return
        try:
            limit = max(0, min(OPENED_MAX_HISTORY, int((q.get("history") or ["0"])[0])))
            days = max(1, min(OPENED_MAX_DAYS, int((q.get("days") or ["3"])[0])))
        except ValueError:
            self._json({"error": "history и days — числа"}, 400)
            return
        full = (q.get("full") or [""])[0] in ("1", "true", "yes")
        rows = opened_history(limit=limit, days=days) if limit else []
        before = opened_before_reboot(snap)
        restore, plan = _opened_json(OPENED_STATE_FILE), _opened_json(OPENED_PLAN_FILE)
        self._json({"ok": True, "name": CONFIG.get("name", ""), "agent_version": VERSION,
                    "health": opened_health(),
                    "now": snap if full else _opened_short(snap),
                    "before_reboot": before if full else _opened_short(before),
                    # В состоянии подъёма и в плане лежат командные строки поднятых программ: они
                    # нужны самой станции, а в пульс уходить не должны (как и в снимке).
                    "restore": restore if full else _opened_restore_short(restore),
                    "plan": plan if full else _opened_plan_short(plan),
                    "history": rows if full else [_opened_short(r) for r in rows]})

    # ── версии Recovery Lab на станции (1.7, задача 4688) ──

    def _post_rlab(self, route: str):
        """Выкатку делает наш сервер: репозиторий Recovery Lab закрытый, ключей GitHub на станции нет.

            POST /rlab/release?ref=<sha>&sha256=<hex>&activate=1   тело — zip (`git archive`) версии
            POST /rlab/activate   {"ref": …}    сделать версию текущей (прошлая остаётся рядом)
            POST /rlab/rollback   {}            вернуться на прошлую версию
            POST /station/release?ref=&sha256=  тело — zip кода станции: агент только кладёт архив,
                                                применяет его station_update.py (сам себя не обновляет)

        `force=1` снимает две защиты — «версия не прошла проверку» и «станция занята»; без него
        переключения под идущим листингом не будет."""
        if RLAB is None:
            self._json({"error": "rlab disabled (нет rlab.py)"}, 404)
            return
        import rlab
        q = parse_qs(urlparse(self.path).query)
        arg = lambda name: (q.get(name) or [""])[0].strip()            # noqa: E731
        force = arg("force") in ("1", "true", "yes")
        who = f"сервер {self.client_address[0]}"
        # Дела, ради которых и обновляемся (7070): `for_jobs=K46768,K46790` в строке запроса или списком в теле.
        for_jobs = [j for j in re.split(r"[\s,;]+", arg("for_jobs")) if JOB_ID_RE.match(j)]

        if route in ("/rlab/release", "/station/release"):
            data = self._read_body(rlab.MAX_ARCHIVE)
            if data is None:
                return
            if route == "/station/release":
                item, err = INCOMING.put(arg("ref"), data, arg("sha256"), by=who)
                if err:
                    self._json({"error": err}, 400)
                    return
                self._json({"ok": True, "station_release": item,
                            "note": "архив принят; применит station_update.py следующим проходом"})
                return
            item, err = RLAB.receive(arg("ref"), data, arg("sha256"), by=who, force=force)
            if err:
                self._json({"error": err}, 400)
                return
            if arg("activate") in ("1", "true", "yes"):
                st, err, extra = activate_rlab(item["ref"], by=who, force=force, for_jobs=for_jobs)
                if err:
                    self._json({"ok": True, "release": item, "activated": False, "error": err}, 409)
                    return
                self._json({"ok": True, "release": item, "activated": True, "rlab": st,
                            "stale": stale_note(f"переключение на {item['ref']}"), **extra})
                return
            self._json({"ok": True, "release": item, "activated": False})
            return

        body = {}
        if self.headers.get("Content-Length", "").strip() not in ("", "0"):
            body = self._read_json()
            if body is None:
                return
        extra = {}
        if route == "/rlab/activate":
            listed = body.get("for_jobs") if isinstance(body.get("for_jobs"), list) else []
            for_jobs += [str(j) for j in listed if JOB_ID_RE.match(str(j)) and str(j) not in for_jobs]
            st, err, extra = activate_rlab(str(body.get("ref") or arg("ref")), by=who, force=force,
                                           for_jobs=for_jobs)
        else:
            st, err = RLAB.rollback(by=who, force=force)
        if err:
            self._json({"error": err}, 409)
            return
        what = f"переключение на {st.get('current')}" if route == "/rlab/activate" else f"откат на {st.get('current')}"
        self._json({"ok": True, "rlab": st, "stale": stale_note(what), **extra})

    # ── корзина и удаление (1.5, ТЗ §3.2–3.4) ──

    def _post_folder_action(self, route: str):
        """`/folders/trash|delete|restore|purge`. Решение «можно ли» принимает бэк (права, заказ закрыт,
        подтверждение номером), а запреты по самим данным — агент: он один видит, что лежит на дисках."""
        if TRASH is None:
            self._json({"error": "folder trash disabled (no disks index)"}, 404)
            return
        body = self._read_json()
        if body is None:
            return
        who = str(body.get("from") or "")[:200]
        if route in ("/folders/trash", "/folders/delete"):
            path = str(body.get("path") or "")
            order_ref = str(body.get("order_ref") or "")
            if route == "/folders/trash":
                rec, err = TRASH.move(path, order_ref=order_ref, by=who)
            else:
                rec, err = TRASH.delete_now(path, order_ref=order_ref, by=who)
        else:
            tid = str(body.get("id") or "")
            if not JOB_ID_RE.match(tid):
                self._json({"error": "id required ([A-Za-z0-9_-]{1,64})"}, 400)
                return
            rec, err = TRASH.restore(tid) if route == "/folders/restore" else TRASH.purge(tid, by=who)
        if err:
            # 409, а не 500: это не сбой агента, а «так делать нельзя» — текст показываем человеку как есть
            self._json({"error": err}, 409)
            return
        self._json({"ok": True, "item": rec})

    # ── задания (§5, §5а) ──

    def _job_from_route(self, route: str, action: str = "") -> Path | None:
        """`/jobs/<id>[/<action>]` → папка существующего задания, иначе ответ 404 и None."""
        parts = route.split("/")  # ['', 'jobs', '<id>', <action>?]
        if len(parts) != (4 if action else 3) or (action and parts[3] != action):
            self._json({"error": "not found"}, 404)
            return None
        if jobs_root() is None:
            self._json({"error": "jobs disabled (no jobs_dir)"}, 404)
            return None
        d = job_dir(parts[2])
        if d is None or not (d / "job.json").is_file():
            self._json({"error": "job not found"}, 404)
            return None
        return d

    def _get_job(self, route: str, q: dict):
        if route.endswith("/files"):
            d = self._job_from_route(route, "files")
            if d is not None:
                self._json(list_job_files(d))
            return
        if route.endswith("/file"):
            d = self._job_from_route(route, "file")
            if d is None:
                return
            name = (q.get("name") or [""])[0]
            target = None
            if name:
                try:
                    cand = (d / name).resolve()
                    cand.relative_to(d)
                    target = cand
                except (ValueError, OSError):
                    target = None
            try:
                offset = int((q.get("offset") or ["0"])[0])
            except ValueError:
                offset = -1
            if offset < 0:
                self._json({"error": "offset must be int >= 0"}, 400)
                return
            self._send_file(target, offset)
            return
        d = self._job_from_route(route)
        if d is None:
            return
        try:
            since = int((q.get("since") or ["0"])[0])
        except ValueError:
            self._json({"error": "since must be int"}, 400)
            return
        self._json(job_status(d, since))

    def _read_body(self, limit: int) -> bytes | None:
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._json({"error": "Content-Length required"}, 411)
            return None
        if n < 0 or n > limit:
            self._json({"error": f"body too large (> {limit})"}, 413)
            return None
        return self.rfile.read(n)

    def _read_json(self) -> dict | None:
        raw = self._read_body(MAX_JSON_BODY)
        if raw is None:
            return None
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._json({"error": "bad json"}, 400)
            return None
        if not isinstance(body, dict):
            self._json({"error": "json object expected"}, 400)
            return None
        return body

    def _post_create_job(self):
        root = jobs_root()
        if root is None:
            self._json({"error": "jobs disabled (no jobs_dir)"}, 404)
            return
        body = self._read_json()
        if body is None:
            return
        job_id = body.get("job_id")
        d = job_dir(job_id)
        if d is None:
            self._json({"error": "job_id required ([A-Za-z0-9_-]{1,64})"}, 400)
            return
        root.mkdir(parents=True, exist_ok=True)
        try:
            d.mkdir()
        except FileExistsError:
            # Повтор (сервер не дождался ответа) — no-op, содержимое не трогаем.
            self._json({"ok": True, "job_id": job_id, "existed": True})
            return
        write_atomic(d / "job.json", json.dumps(body, ensure_ascii=False, indent=1).encode("utf-8"))
        log.info("задание %s принято (заказ %s)", job_id, body.get("order_ref"))
        self._json({"ok": True, "job_id": job_id, "existed": False})

    def _post_job_action(self, route: str):
        parts = route.split("/")
        action = parts[3] if len(parts) == 4 else ""
        if action not in ("answer", "note", "selection", "cancel"):
            self._json({"error": "not found"}, 404)
            return
        d = self._job_from_route(route, action)
        if d is None:
            return

        if action == "selection":
            raw = self._read_body(MAX_SELECTION_BODY)
            if raw is None:
                return
            if not raw.startswith(SQLITE_MAGIC):
                self._json({"error": ".roa (SQLite) expected"}, 400)
                return
            write_atomic(d / "selection.roa", raw)
            log.info("задание %s: отметки клиента, %d Б", d.name, len(raw))
            self._json({"ok": True, "bytes": len(raw)})
            return

        body = self._read_json()
        if body is None:
            return

        if action == "cancel":
            rec = {"reason": str(body.get("reason") or "")[:MAX_TEXT],
                   "from": str(body.get("from") or "")[:200]}
            write_atomic(d / "cancel", json.dumps(rec, ensure_ascii=False).encode("utf-8"))
            log.info("задание %s: отмена (%s)", d.name, rec["reason"][:80])
            self._json({"ok": True})
            return

        key = "question_id" if action == "answer" else "note_id"
        rid, text = body.get(key), body.get("text")
        if not isinstance(rid, str) or not JOB_ID_RE.match(rid):
            self._json({"error": f"{key} required ([A-Za-z0-9_-]{{1,64}})"}, 400)
            return
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            self._json({"error": f"text required, <= {MAX_TEXT} chars"}, 400)
            return
        rec = {key: rid, "text": text, "from": str(body.get("from") or "")[:200],
               "at": str(body.get("at") or "")[:40]}
        added = append_once(d / ("answers.jsonl" if action == "answer" else "notes.jsonl"), key, rec)
        log.info("задание %s: %s %s от %s%s", d.name, action, rid, rec["from"], "" if added else " (повтор)")
        self._json({"ok": True, "duplicate": not added})

    def _find_order_dir(self, num: str) -> dict:
        """Папка заказа внутри корней: `45685`, `45685-1`, `45685_data`."""
        best = None
        for root in roots_alive():            # висящий или мёртвый корень не держит поиск по остальным (9340)
            try:
                if not root.is_dir():
                    continue
                for child in root.iterdir():
                    if not child.is_dir() or not child.name.startswith(num):
                        continue
                    st = child.stat()
                    if best is None or st.st_mtime > best[1]:
                        best = (child, st.st_mtime)
            except OSError as e:
                log.warning("не читается корень %s: %s", root, e)
        if not best:
            return {"found": False, "num": num}
        return {"found": True, "num": num, "path": str(best[0])}

    def _send_screen(self, name: str):
        """Кадр экрана. Агент сам не снимает (он в сессии 0) — отдаёт то, что записал screen_helper.py."""
        import screen
        if name:
            target = screen.Recorder(screens_dir()).path(name)
            if not target:
                self._json({"error": "no such screenshot"}, 404)
                return
            body, age = target.read_bytes(), None
        else:
            try:
                body, age = screen.read_latest(screens_dir(), float(CONFIG.get("screen_max_age_sec", 120)))
            except screen.ScreenError as e:
                self._json({"error": str(e)}, 409)
                return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if age is not None:
            self.send_header("X-Screen-Age", str(int(age)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, target: Path | None, offset: int = 0):
        """Файл потоком. `offset` — докачка растущего файла (переписка, журнал) с места:
        отдаём байты [offset, size), полный размер — в X-File-Size. offset > size — 416
        (файл перезаписали короче — сервер качает заново с нуля)."""
        if not target or not target.is_file():
            self._json({"error": "path not allowed or not a file"}, 400)
            return
        with open(target, "rb") as f:
            # размер по открытому файлу: строка, дописанная после stat, не порвёт Content-Length
            f.seek(0, os.SEEK_END)
            size = f.tell()
            if offset > size:
                self._json({"error": "offset beyond end", "size": size}, 416)
                return
            f.seek(offset)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size - offset))
            self.send_header("X-File-Size", str(size))
            self.send_header("X-Offset", str(offset))
            self.end_headers()
            left = size - offset
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


def load_config(path: str) -> dict:
    parser = configparser.ConfigParser()
    if not parser.read(path, encoding="utf-8"):
        sys.exit(f"Не читается конфиг: {path}")
    if "agent" not in parser:
        sys.exit("В конфиге нет секции [agent]")
    cfg = dict(parser["agent"])
    for required in ("token", "data_roots", "certfile", "keyfile"):
        if not cfg.get(required):
            sys.exit(f"В конфиге не задан {required}")
    if len(cfg["token"]) < 32:
        sys.exit("Токен короче 32 символов — сгенерируйте длиннее (см. README)")
    return cfg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="agent.ini")
    args = ap.parse_args()

    global CONFIG
    CONFIG = load_config(args.config)
    # Рядом с конфигом лежат служебные файлы агента: список использованных разрешений (exec_used.json).
    CONFIG["_config_path"] = args.config
    CONFIG["_ready"] = ensure_ready(args.config)     # exec и секрет рук — доставкой, а не человеком (4872)

    # Агент живёт задачей планировщика под pythonw: консоли нет (sys.stderr = None), журнал —
    # только файл, по суткам, 14 дней (logfile_days), иначе за полгода вырастет без предела.
    logfile = CONFIG.get("logfile", "lab_agent.log")
    Path(logfile).resolve().parent.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.handlers.TimedRotatingFileHandler(
        logfile, when="midnight", backupCount=int(CONFIG.get("logfile_days", 14)), encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        handlers=handlers,
    )

    port = int(CONFIG.get("port", 0))
    if not port:
        sys.exit("В конфиге не задан port")

    # С пределом (9340): корень на отвалившемся ридере не должен держать запуск до открытия порта.
    states = roots_report()
    missing = [s["path"] for s in states if s.get("exists") is False]
    unknown = [f"{s['path']} ({s.get('error')})" for s in states if s.get("exists") is None]
    if missing:
        log.warning("корни не найдены (диск не подключён?): %s", ", ".join(missing))
    if unknown:
        log.warning("корни не удалось проверить в срок: %s", "; ".join(unknown))

    try:
        setup_datapool()
    except Exception:                    # индекс и выгрузка — не повод не отдавать остальное
        log.exception("индекс дисков / выгрузка не запущены")
    try:
        setup_rlab()                     # до листингов: построитель берётся из текущей версии Recovery Lab
    except Exception:
        log.exception("версии Recovery Lab не подняты")
    try:
        setup_listings()
    except Exception:
        log.exception("листинги не запущены")

    try:
        exec_left_restore()              # чтение, которое шло до перезапуска агента, снова держит «занята» (1.21)
    except Exception:
        log.exception("процессы прошлых заявок не подняты")

    server = make_server("0.0.0.0", port, CONFIG["certfile"], CONFIG["keyfile"])

    allow = CONFIG.get("allow_ips", "")
    log.info("агент «%s» слушает :%d | корни: %s | allow_ips: %s | задания: %s | руки: %s",
             CONFIG.get("name", "?"), port, CONFIG.get("data_roots"),
             allow or "ВСЕ (небезопасно)", CONFIG.get("jobs_dir") or "выключены (нет jobs_dir)",
             f"{hands_dir()}" if hands_enabled() else "выключены (нет hands_secret)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("остановлен вручную")


if __name__ == "__main__":
    main()

# OM-1: tylko-odczytowe API statusów dla klienta AI (MCP), zakres `read:statuses`

| Pole | Wartość |
|---|---|
| **ID** | `016` |
| **Data** | 2026-12-21 |
| **Status** | `done` |
| **Moduł** | `backend/app/modules/monitor/external`, `backend/app/modules/monitor/api_keys` |
| **Source** | Zadanie OM-1 (część backendowa), szkic: meta-repo `.docs/analyses/2026-12-21--om1-mcp-ops-monitor.md` |
| **Severity** | — (nowa funkcja z wymaganiami bezpieczeństwa) |

## Opis zadania

Claude Code ma odpowiadać na pytania typu „jaki jest stan serwisów?” przez lokalny serwer MCP, który odpytuje Ops Monitor. Istniejące endpointy statusów wymagają sesji użytkownika (`CurrentUser`), a klient AI nie może jej używać. Potrzebne są osobne endpointy tylko do odczytu, dostępne wyłącznie kluczem API z wąskim zakresem. Największe ryzyko to nie uwierzytelnianie, tylko treść snapshotów (`rawData`). Piszą ją monitorowane serwisy, więc może zawierać identyfikatory klientów, dane osobowe, poświadczenia w URL-ach i tekst przygotowany pod prompt injection. Sanityzacja odbywa się po stronie backendu, a nie u klienta.

Poza zakresem tej gałęzi: serwer MCP (`mcp/`, osobno), ELK (OM-2), rate limiting.

## Checklist

- [x] **Zakres `read:statuses`** w `ALLOWED_SCOPES` (`api_keys/db_models.py`). Walidacja przy tworzeniu klucza (API i CLI) działa przez istniejące `validate_scopes`. Pomoc CLI `--scope` wymienia oba zakresy. W UI nie ma ekranu kluczy API, więc front bez zmian.
- [x] **Router `external`** (`/api/monitor/external`, tylko GET):
  - `GET /sites`: kompaktowa lista z polami `id`, `name`, `environment`, `serverLabel`, `enabled`, `internetFacing`, `healthUrl`, `systemUrl`, `ip`, `tags` oraz `health`/`system`/`ssl` jako `{status, polledAt}`;
  - `GET /sites/{id}`: to samo plus pełne zsanityzowane snapshoty;
  - `GET /sites/{id}/snapshots/{health|system|ssl}?limit=`: `limit` 1–100, domyślnie 20, od najnowszych.
  - Zależność klucza jest ustawiona na poziomie **routera**, więc nowy endpoint dodany później nie może jej pominąć. Test sprawdza, że każda trasa ma tę zależność i tylko metodę GET. Uwierzytelnianie wykonuje się przed walidacją parametrów, więc brak klucza z `limit=1000` daje 401, a nie 422.
  - Snapshot jest zwracany tylko wtedy, gdy serwis ma odpowiedni URL (jak w UI).
- [x] **Schematy z allowlisty** (`external/schemas.py`, `extra="forbid"`). Nie da się ich zbudować z `SiteDB.to_response()`, co sprawdza test. Nigdy nie zawierają: `token`, `teamsWebhookUrl`, `hasToken`, `hasTeamsWebhook`, `polling*`, `expectedMeta`, `description`, `sslCheckUrl`. `healthUrl`/`systemUrl` są zwracane bez userinfo i query stringa (tam mógłby siedzieć token). Walidatory `data` i `serviceText.fields` odrzucają klucz sekretopodobny z niezamaskowaną wartością, czyli kończą się 500 zamiast wycieku (wzorzec jak w `AlertChannelResponse`).
  - `metaMismatches` jest zredukowane do `metaMismatchKeys` (same nazwy kluczy), bo zapisane komunikaty zawierają wartości z `expectedMeta`.
  - `error` snapshotu (generowany przez Ops Monitor: timeout, HTTP status, błąd połączenia) przechodzi przez `sanitize_text`.
- [x] **Sanityzacja `rawData`** (`external/sanitize.py`, czyste funkcje, osobne testy):
  - napisy ≤ 500 znaków (maskowanie przed przycięciem), klucze ≤ 100, listy ≤ 100 elementów, głębokość ≤ 8;
  - snapshot ≤ 16 kB po serializacji. Po przekroczeniu klucze najwyższego poziomu są dobierane w kolejności, a te, które się nie mieszczą, są pomijane (mniejsze, późniejsze klucze wciąż trafiają). Dochodzi `_truncated: true` w `data` i `truncated: true` w snapshocie;
  - w napisach: URL-e tracą query (`?***`), fragment i userinfo; `id_*=…`, `*_id=…`, `nip`, `pesel`, `regon` (składnia `=`, `:`, JSON) → `***`; e-maile → `***@***`; ciągi 10–11 cyfr oraz NIP z myślnikami → `***`. IP, wersje i daty ISO zostają bez zmian;
  - klucze sekretopodobne (`*token`, `*password`, `*secret`, `*apikey`, `*webhookurl`, `authorization`, `cookie`, …) i identyfikatorowe (`id_klienta`, `nip`, `email`, …) mają wartość `***`;
  - pola tekstowe od serwisu (`errors`, `error`, `reason`, `last_error`, `message`, `detail(s)`, `meta`, na dowolnej głębokości) są wyjęte z `data` do `serviceText: {untrusted: true, source: "monitored-service", fields: {"<ścieżka JSON>": wartość}}`.
- [x] **Audyt** na loggerze `app.audit.external_api` (własna klasa trasy `AuditedExternalRoute`): jedna linia na żądanie, także odrzucone (401, 404, 422). Zawiera `key_id`, `key_name`, metodę, szablon trasy, parametry ścieżki i query (ograniczone, przez `%r`), status i czas. Nie loguje nagłówków ani treści odpowiedzi. Test sprawdza, że wartość klucza (również błędnego) nie pojawia się w żadnym logu.
- [x] **Testy** (`backend/tests/test_external_api.py`, `backend/tests/test_external_sanitize.py`, 36 testów):
  - (a) żaden endpoint nie zwraca `token`/`teamsWebhookUrl` ani pozostałych zabronionych kluczy, sprawdzone na serwisie z ustawionym tokenem, webhookiem, `expectedMeta`, opisem i tokenem w query `healthUrl`;
  - (b) 401 dla: braku poświadczeń, JWT użytkownika (nagłówek i cookie), śmieciowego klucza, klucza `read:package-updates`, klucza wygasłego i unieważnionego, na każdym endpoincie;
  - (c) klucz `read:statuses` dostaje 401 na `/sites`, `/site-statuses`, `/sites/{id}`, `/sites/{id}/secrets`, `/sites/{id}/snapshots/…`, `POST /sites/{id}/poll`, `/alert-channels`, `/alert-channels/{id}/secrets`, `GET/POST /api-keys`, `/package-updates`;
  - (d) sanityzacja: `id_klienta`/`id_biura` w różnych składniach, długie napisy, URL z query, e-mail, NIP/PESEL, sekrety, przycięcie listy, głębokości i rozmiaru, rozdział pól niezaufanych;
  - (e) rozmiar `/external/sites` dla 20 serwisów z pełnymi snapshotami: **10 121 B (~506 B/serwis)**, próg testu < 12 kB; detal serwisu z ogromnym `rawData` < 20 kB.

## Przegląd niezależny (2026-12-21) i poprawki

Przegląd agenta i uwagi użytkownika wykazały, że sanitizer przepuszczał część realnych kształtów danych. Poprawione na tej gałęzi, z testem regresyjnym dla każdego punktu:

- identyfikatory jako liczby, listy i camelCase (`pesel_klienta: 85010112345`, `id_klientow: [..]`, `idKlienta`, `clientId`) → klucz identyfikatora maskuje całe poddrzewo; liczby 10–11-cyfrowe są maskowane;
- sekrety w wolnym tekście: `token=…`, `password=…`, `"api_key": "…"`, `Bearer …`/`Basic …`, `opsm_…`, query w względnych URL-ach (`/api/x?token=…`), `idKlienta=`, `id_klienta%3D…`, escapowany JSON; numer klienta po słowie `client`/`klienta`/`biura` (`client 1001693`);
- klasyfikacja klucza sekretnego/identyfikatora na **surowym** kluczu (wcześniej maskowanie cyfr albo przycięcie klucza gubiło sufiks `token`);
- sekrety w ścieżce URL: hosty webhooków (Teams, Slack, Telegram, Discord) → `/***`, segmenty z `@` albo długie tokeny z cyframi (≥ 24 znaki) → `***`;
- liczba kluczy w słowniku ≤ 200 (`_omittedKeys`), `_fit_to_size` liczony liniowo: 60 tys. kluczy w 5 ms zamiast 4,4 s;
- warianty wolnego tekstu (`error_message`, `errorMessage`, `description`, `output`, …) z wartością tekstową też trafiają do `serviceText`;
- nadmiarowe maskowanie: `*_id` maskowane tylko, gdy nazwa wskazuje klienta/osobę/biuro (`kafka_group_id`, `site_id` zostają);
- audyt: query o nazwie sekretopodobnej lub `key` → `***`, wartości przez `sanitize_text` (np. `opsm_***`), parametry ścieżki przycięte do 100 znaków;
- historia snapshotów pomija typ bez skonfigurowanego URL-a (spójnie z listą i detalem).

Nieruszone (nity): kolizja ścieżek w `serviceText` (`"a.b"` vs `a.b`) nadpisuje wartość (strata danych, nie wyciek); pojedynczy klucz najwyższego poziomu > 16 kB jest pomijany w całości.

## Weryfikacja

```bash
docker exec ops-monitor-app python -m cli monitor api-keys create claude-mcp-test --scope read:statuses --expires-in-days 1
curl -H "Authorization: Bearer opsm_…" https://<host>/api/monitor/external/sites
curl -H "Authorization: Bearer opsm_…" https://<host>/api/monitor/sites   # → 401
```

## Otwarte

- ❓ Budżet kontekstu: szkic zakładał < 8 kB dla `ops_overview`. Surowe `/external/sites` dla 20 serwisów ma ~10 kB. Serwer MCP może skrócić wynik (np. pominąć URL-e i `null`), albo endpoint może dostać tryb `?fields=`. Do decyzji przy implementacji MCP.
- ❓ Progi „wymaga uwagi” (dysk, aktualizacje bezpieczeństwa, dni do wygaśnięcia SSL) wymagają danych z `rawData`. Lista kompaktowa podaje tylko statusy, więc `ops_overview` musi albo pobrać detal każdego serwisu (N żądań), albo lista musi dostać kilka liczb (`disk.percent`, `security_updates`, `days_remaining`). Do decyzji.
- 🟡 Maskowanie ciągów 10–11 cyfr obejmuje też uniksowe znaczniki czasu i wartości w bajtach (napisy i liczby). Agent podaje MB/GB, więc jego metryki nie są dotknięte; inne serwisy mogą stracić takie pola.
- 🟡 Ryzyko resztkowe: numer klienta bez rozpoznawalnej etykiety w prozie przejdzie. Klient MCP ma traktować każdy napis w `data` jako dane od serwisu.
- Dla serwera MCP: `meta` (np. `ksef_env`, `callback_failures_15m`) jest w `serviceText.fields.meta`, nie w `data`.
- Osobny limit żądań dla kluczy API: poza zakresem tej gałęzi (kontekst: issue 011).

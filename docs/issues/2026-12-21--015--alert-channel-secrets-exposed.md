# Sekrety kanałów alertów (webhook Teams, bot token Telegrama) w odpowiedziach API

| Pole | Wartość |
|---|---|
| **ID** | `015` |
| **Data** | 2026-12-21 |
| **Status** | `done` |
| **Moduł** | `backend/app/modules/monitor/alerts`, `src/modules/monitor` |
| **Source** | Pozycja „Otwarte” z [issue 008](./2026-07-20--008--monitor-secrets-exposed-to-any-user.md) (zadanie OM-0b) |
| **Severity** | High |

## Opis zadania

`AlertChannelDB.to_response()` zwracał `config` w całości. `GET /monitor/alert-channels` i `GET /monitor/alert-channels/{id}` są dostępne dla `CurrentUser`, a rejestracja jest otwarta. W efekcie **każdy zalogowany użytkownik** mógł odczytać `webhook_url` kanałów Teams i `bot_token` kanałów Telegrama, czyli dane, które pozwalają pisać na kanały organizacji. Sekrety wracały też w odpowiedziach `POST`/`PUT`. Odpowiedzi tych endpointów będą czytane także przez klientów innych niż UI (MCP dla AI), więc sekrety nie mogą trafiać do zwykłych odpowiedzi dla żadnej roli. To ten sam wzorzec co w 008 (commit `cc2353d`).

## Checklist

- [x] **Serializacja bezpieczna z założenia** (`alerts/channel_config.py`, `AlertChannelDB.to_response()`). Odpowiedź buduje się z allowlisty pól dla danego typu kanału:
  - `teams`: `webhook_url` → `hasWebhookUrl`
  - `telegram`: `bot_token` → `hasBotToken`, `chat_id` zostaje
  - `email`: `to` i `subject_prefix` zostają (brak sekretów; poświadczenia SMTP są w konfiguracji serwera)
  - Klucz nieznany dla danego typu jest pomijany, bo może to być poświadczenie. Klucz sekretny zapisany przy „złym” typie też nie wychodzi.
  - Dodatkowy bezpiecznik: walidator `AlertChannelResponse.config` odrzuca każdy klucz sekretny, więc przekazanie surowego `config` kończy się błędem 500 zamiast wycieku.
  - Dotyczy listy, detalu, create, update. Test kanału zwraca tylko `{success, message}`.
- [x] **`GET /monitor/alert-channels/{id}/secrets`** (`AdminOrOwnerUser`) zwraca `{channelId, webhookUrl, botToken}`. Audyt działa jak w `get_site_secrets`: wpis w tabeli `logs` (z `user_id`, fail-closed, czyli bez zapisu audytu nie ma sekretów) oraz na loggerze `app.audit.monitor_secrets`. Wpis zawiera kto, który kanał (id, nazwa, typ) i które sekrety są ustawione (`secrets_set=['bot_token']`), bez wartości. Pola tekstowe idą przez `%r`. Odpowiedź ma `Cache-Control: no-store`.
- [x] **PUT nie zeruje sekretu przez brak pola.** `merge_config_update()`: przesłany `config` zastępuje zapisany, ale sekret pominięty albo pusty (`""`/`null`; middleware i tak zamienia `""` na `null`) zachowuje zapisaną wartość. `PUT {"enabled": false}` nie dotyka `config`. Świadomie nie da się wyczyścić sekretu przez PUT; dla Teams i Telegrama jest on wymagany.
- [x] **Frontend.** `EditChannelDialog` przy `hasWebhookUrl`/`hasBotToken` pokazuje maskę (`ChannelStoredSecretReveal.vue`). Wartość jest pobierana dopiero po kliknięciu „Pokaż”, bez cache, a spóźniona odpowiedź po zmianie kanału jest odrzucana. Input sekretu startuje pusty (`type="password"`); pusty przy zapisie oznacza, że klucz nie jest wysyłany, czyli sekret się nie zmienia. Walidacja formularza akceptuje pusty input, jeśli sekret jest zapisany.
- [x] **Decyzja: `GET /alert-channels` zostaje na `CurrentUser`**, bez sekretów. Uzasadnienie: strona „Kanały alertów” jest w sidebarze dla wszystkich i nie ma guarda admina. Zwykły użytkownik korzysta z listy kanałów (nazwa, typ, filtry, włączony/wyłączony) i z dziennika `alert-events`. Po tej zmianie lista nie zawiera poświadczeń, więc przejście na `AdminUser` psułoby UI bez zysku bezpieczeństwa. Dostęp do `/secrets` mają tylko admin i owner.
- [x] **UI wg uprawnień:** `AlertChannelsPage` pokazuje przyciski Dodaj/Edytuj/Test/Włącz-Wyłącz/Usuń (i montuje dialogi) tylko przy `isAdmin`, zgodnie z `AdminUser` w backendzie. Pozostali widzą listę kanałów i dziennik alertów tylko do odczytu. Spec: `AlertChannelsPage.spec.ts`.
- [x] **Testy regresyjne** (`backend/tests/test_alert_channels_router.py`, na prawdziwym `AlertChannelDB`):
  - list i detal dla admina, ownera i usera nie zawierają wartości ani kluczy `webhook_url`/`bot_token`
  - create, update i test dla każdej roli: admin dostaje 2xx bez sekretów, owner i user dostają 403 bez sekretów
  - test kanału z senderem, który wkleja sekret w wyjątek, zwraca `***`
  - PUT bez sekretu lub z pustym sekretem zachowuje zapisany; toggle `enabled` nie rusza `config`
  - `/secrets`: 403 dla usera (bez wpisu audytu), 200 dla admina i ownera (teams i telegram, wpis audytu bez wartości, `no-store`), 404 dla nieznanego id, escape nazwy kanału, fail-closed
  - test mutacyjny: przy surowym `config` w `to_response()` testy padają
  - front: `ChannelStoredSecretReveal.spec.ts`, `EditChannelDialog.spec.ts` (brak pobrania przy otwarciu, payload PUT bez sekretu przy pustym inpucie)
- [x] **Przegląd wycieków poza odpowiedziami:**
  - tabela `alert_events`: tylko `site_id`, `channel_id`, `alert_type`, `status`, `sent_at` ✅
  - tabela `logs`: moduł monitor nie używa `@log_errors`; jedyny wpis kanałów to audyt `/secrets` bez wartości ✅
  - pola `error` snapshotów pochodzą z pollingu serwisów, nie z kanałów ✅
  - sendery od 008 sanityzują wyjątki httpx (`from None`), a `httpx`/`httpcore` są przypięte do WARNING ✅
  - **poprawione (defence in depth):** dispatcher logował błąd wysyłki z `exc_info=True`, a traceback powtarza surowy komunikat wyjątku. Teraz loguje typ wyjątku i komunikat po `redact()` (podmiana wartości sekretów kanału na `***`), bez tracebacka. Wynik testu kanału też przechodzi przez `redact()`.
  - **poprawione:** Sentry dołącza body żądania do eventów błędów, a domyślny `EventScrubber` nie zna nazw `webhook_url`/`bot_token`/`teamsWebhookUrl`. Przy 500 na create/update kanału lub serwisu sekret trafiłby do Sentry. Dodany `event_scrubber` z rozszerzoną denylistą (`recursive=True`). To shared core (`app_factory.py`), wpisane do „Pending mirror” w `docs/SHARED_CORE.md`.
  - 🟡 `DATABASE_ECHO=true` (tylko dev; w produkcji `sqlalchemy.engine` jest na WARNING) loguje parametry `INSERT`/`UPDATE`, w tym `config` kanału. Zostawione bez zmian, bo to świadomy tryb debugowania.

## Weryfikacja

`GET /monitor/alert-channels` jako dowolna rola: w `config` są tylko `hasWebhookUrl`/`hasBotToken` i pola niesekretne. `GET /monitor/alert-channels/{id}/secrets` jako admin lub owner zwraca wartości i zostawia wpis audytu bez nich. Dla zwykłego usera zwraca 403.

## Otwarte / poza zakresem

- ❓ Zwykły użytkownik nadal widzi adresy odbiorców kanałów email (`to`) i `chat_id` Telegrama. Nie są to poświadczenia (`chat_id` bez bot tokena nie pozwala pisać), ale adresy email to dane osobowe. Do decyzji, czy je ukryć przed nie-adminami.
- ❓ `AdminUser` (`require_admin`) nie przepuszcza ownera, więc owner może odczytać sekrety, ale nie może tworzyć, edytować ani testować kanałów (403). Tak samo jest przy serwisach. Problem istniał wcześniej, nie zmieniam go tutaj.

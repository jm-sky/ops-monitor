# Sekrety monitorowanych serwerów widoczne dla każdego zalogowanego użytkownika

| Pole | Wartość |
|---|---|
| **ID** | `008` |
| **Data** | 2026-07-20 |
| **Status** | `done` |
| **Moduł** | `backend/app/modules/monitor` |
| **Source** | [Security review — backend, SEC-1](../reviews/2026-07-20-security-backend.md) |
| **Severity** | High |

## Opis zadania

`SiteDB.to_response()` (`modules/monitor/db_models.py:63,70`) zwraca pole `token` (bearer token używany do pollowania `/health` + `/system` danego serwera) oraz `teamsWebhookUrl`. Endpointy `GET /monitor/sites` i `GET /monitor/site-statuses` (`modules/monitor/router.py:119-125,133-152`) są zabezpieczone tylko przez `CurrentUser` — dowolne zalogowane, zweryfikowane emailem konto.

Ponieważ `POST /auth/register` jest otwarty, **każdy, kto się zarejestruje i zweryfikuje email, może odczytać tokeny pollingu i webhooki Teams wszystkich monitorowanych serwerów** — dane, które pozwalają uderzyć bezpośrednio w wewnętrzne endpointy tych serwerów albo wysłać wiadomość na kanał Teams organizacji.

## Checklist

- [ ] Usunąć `token` i `teamsWebhookUrl` z odpowiedzi zwracanej użytkownikom bez roli admina (osobny schemat/detail view dla admina)
- [ ] Alternatywnie: zagate'ować `GET /monitor/sites` i `GET /monitor/site-statuses` za `AdminUser`
- [ ] Dodać test regresyjny: zwykły zalogowany user nie widzi `token`/`teamsWebhookUrl` w odpowiedzi

## Weryfikacja

`GET /monitor/sites` jako zwykły (nie-admin) użytkownik nie zawiera `token` ani `teamsWebhookUrl` w payloadzie.

## Rozszerzenie 2026-12-21: sekrety poza odpowiedziami dla wszystkich ról

**Powód:** po pierwszej poprawce `token` i `teamsWebhookUrl` nadal szły jawnym tekstem do każdego admina i ownera w `GET /monitor/sites`, `/site-statuses` i `/sites/{id}`, a także w odpowiedziach `POST`/`PUT`. Odpowiedzi API trafią też do klientów innych niż UI (MCP dla AI), więc sekrety nie mogą być w zwykłych odpowiedziach.

### Checklist

- [x] `SiteResponse` (a przez to `SiteStatusResponse`) nie zawiera `token` ani `teamsWebhookUrl` dla żadnej roli. Zamiast nich są `hasToken: bool` i `hasTeamsWebhook: bool`. Źródło to `SiteDB.to_response()`, więc nie trzeba pamiętać o redakcji w routerze.
- [x] `GET /monitor/sites/{id}/secrets` (`AdminOrOwnerUser`) zwraca `{siteId, token, teamsWebhookUrl}`. Każde użycie zapisuje się na loggerze `app.audit.monitor_secrets` (user id/email, site id/name, `has_token`, `has_teams_webhook`; czas z formattera). Wartości sekretów nie trafiają do logu.
- [x] Frontend: `EditSiteDialog` przy `hasToken` pokazuje maskę (`SiteStoredTokenReveal.vue`). Token jest pobierany dopiero po kliknięciu „Pokaż”, bez cache TanStack Query. Pusty input przy zapisie oznacza brak zmiany tokenu (pole `token` nie jest wysyłane).
- [x] Testy regresyjne (`backend/tests/test_monitor_router.py`): listy, detal, create i update nie zawierają `token`/`teamsWebhookUrl` dla admina, ownera i zwykłego usera (na prawdziwym `SiteDB`); `/secrets` zwraca 403 dla nie-admina, 200 dla admina i ownera (wraz z wpisem audytu bez wartości) oraz 404 dla nieistniejącego serwisu.
- [x] Przegląd wycieków przez logi, wyjątki i snapshoty:
  - token pollingu idzie tylko w nagłówku `Authorization`, więc nie trafia do `error` (`str(e)` z httpx zawiera najwyżej URL) ani do `rawData` (to body odpowiedzi serwisu) ✅
  - **znalezione i poprawione:** `TeamsSender` zgłaszał `HTTPStatusError` z pełnym URL webhooka w treści, a ten trafiał do logu dispatchera (`exc_info`) i do odpowiedzi „test channel”. Teraz błąd jest sanityzowany (`from None`). Tak samo `TelegramSender`, gdzie bot token jest w URL. Testy: `backend/tests/test_alert_senders_redaction.py`.
  - **znalezione i poprawione:** loggery `httpx`/`httpcore` na INFO logują pełny URL każdego żądania (webhook, `api.telegram.org/bot<token>`). Są teraz przypięte do WARNING w `app/core/logging_config.py`. To shared core, więc trzeba przenieść zmianę do gear-stack.

### Poprawki po niezależnym review (2026-12-21)

- [x] Audyt `/secrets` jest też zapisywany trwale do tabeli `logs` (`LogService`, z `user_id`). Działa fail-closed: gdy wpisu nie da się zapisać, sekrety nie są zwracane (500). Pola tekstowe idą przez `%r`, co chroni przed sfałszowaniem linii logu nazwą serwisu z `\n`.
- [x] `Cache-Control: no-store` na `/secrets`.
- [x] Sentry: `include_local_variables=False`. Zmienne lokalne ramek (`webhook_url`, `bot_token`, nagłówki `Authorization`) trafiłyby do eventów, bo domyślny scrubber nie łapie tych nazw. Zmiana w shared core, wpisana do „Pending mirror” w `docs/SHARED_CORE.md`.
- [x] Sendery łapią też `httpx.InvalidURL` (to nie jest `HTTPError`); w Telegramie parsowanie JSON ma osobny `try`.
- [x] Frontend: odpowiedź z `/secrets` jest ignorowana, jeśli w trakcie żądania zmienił się wyświetlany serwis. Placeholder nowego tokenu jest przetłumaczony i nie dubluje podpowiedzi.
- [x] Testy: override `get_current_user` jest zdejmowany nawet przy błędzie startu klienta.
- [x] Dodane `@vue/test-utils` i `SiteStoredTokenReveal.spec.ts`: brak pobrania przy montowaniu, pobranie tylko po „Pokaż”, ukrycie, odrzucenie spóźnionej odpowiedzi po zmianie serwisu (zweryfikowane mutacją: bez zabezpieczenia test pada), błąd pobrania.

### Otwarte / poza zakresem

- ❓ `GET /monitor/alert-channels` (`CurrentUser`) zwraca `config` kanałów, czyli `webhook_url` Teams i `bot_token` Telegrama, **każdemu zalogowanemu użytkownikowi**. To ten sam problem co 008, do osobnego issue (wymaga też zmian w edycji kanałów we froncie).
- Kolumna `sites.teams_webhook_url` nie jest używana przez dispatcher alertów (alerty idą przez kanały). Do decyzji, czy usunąć to pole.

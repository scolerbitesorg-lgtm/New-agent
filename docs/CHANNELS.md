# ARO Channels — Hinglish Quick-Start

Har channel official API / open protocol par chalta hai (koi unofficial WhatsApp QR / Signal / personal-account bridge nahi).
**Fail-closed rule:** agar channel ka webhook secret / token `.env` me set nahi hai, uska inbound endpoint **`403` (disabled)** return karta hai. Galat ya missing signature **`401`** par ruk jati hai aur `core.call("channel_inbound")` tak kabhi nahi pahunchti.

## Channels List (`./aro channels list`)
- **Existing (Phase E / Webhook Auth)**: `telegram`, `whatsapp` (Cloud API + `X-Hub-Signature-256`), `discord` (Ed25519), `slack` (`v0` + 5-min timestamp), `teams` (`x-aro-webhook-secret`), `email` (IMAP/SMTP), `imessage` (BlueBubbles optional).
- **Phase D3 Adapters (`gateway/src/channels_extra.ts`)**: `webchat`, `matrix`, `mattermost`, `irc`, `google_chat`, `line` (`x-line-signature`), `nextcloud_talk` (`X-Nextcloud-Talk-Signature`), `twitch` (`Twitch-Eventsub-Message-Signature`).

> **Honesty Status:** Jab tak aap apna real token `.env` me daal kar live message na bhejein, saare channels **`PARTIAL_NEEDS_KEY_OR_BIN`** hi rahenge.

## Server Par Setup (Example)
1. `.env` me sirf apne server par secret/token daalein (chat me kabhi mat bhejein):
   ```bash
   LINE_CHANNEL_SECRET=your_secret
   LINE_CHANNEL_ACCESS_TOKEN=your_token
   ```
2. Gateway start karein (`./aro gateway`) — webhook automatically `/webhooks/<channel>` par chalta hai.
3. CLI se manage karein:
   ```bash
   ./aro channels list
   ./aro channels disable twitch
   ./aro channels enable twitch
   ./aro channels test line
   ```

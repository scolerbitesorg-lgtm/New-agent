# ARO Connectors Setup Guide (Hinglish)

Saare OAuth tokens / API keys **sirf ARO ke encrypted vault** me save karo — repo ya chat me kabhi mat daalo.

## 1. Gmail (default: `read_only`)
- Google Cloud Console par apna OAuth client banao (`gmail.readonly` scope).
- Token milne par vault me store karo: key name `GMAIL_OAUTH_TOKEN`.
- Send/delete permission by default band hai; sirf owner approval se enable hota hai.

## 2. Google Calendar (default: `read_only`)
- Same Google Cloud project me Calendar API enable karo (`calendar.readonly` scope).
- Token vault key: `GCAL_OAUTH_TOKEN`.

## 3. GitHub (default: `read_only`)
- GitHub Settings -> Developer Settings -> Fine-grained PAT banao (read-only permissions pehle).
- Token vault key: `GITHUB_TOKEN`.

## 4. Notion (default: `read_only`)
- Notion Integrations me internal integration banao aur sirf read-content permission do.
- Token vault key: `NOTION_API_KEY`.
- Jis page ko ARO padhe, us page me integration ko share/connect karo.

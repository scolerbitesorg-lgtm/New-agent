# ARO Bot Mode — Hinglish Quick-Start

Har Bot ek standalone markdown file hai: `bots/<name>.md`. Isme persona, model preset, toolsets, allowed channels/groups, aur isolated memory scope (`bot-<name>`) rehta hai.

## Security Guarantees
- Har Bot ko apna alag memory DB, KB DB, vault namespace (`proj:bot-<name>:`), aur workspace milta hai.
- Bot A, Bot B ki memory ya vault keys nahi padh sakta.
- Koi Bot apne toolsets khud bada nahi sakta, approval khud nahi de sakta, aur doosre Bot ki files edit nahi kar sakta.
- Group me Bot sirf **`@mention`**, **`reply_to_bot`**, ya **Blackboard handoff** (`max_hops=3`, loop detection, `<UNTRUSTED_DATA>` wrapping) par bolta hai.

## Commands
```bash
./aro bot create researcher --persona "Find verified facts" --toolsets core,web,memory
./aro bot create coder --persona "Write clean tested code" --toolsets core,files,coding
./aro bot list
./aro bot disable coder
./aro bot enable coder
./aro bot chat researcher "Latest Python release summary"
```

Owner slash commands (Telegram / Web / Gateway): `/bots`, `/bot <name>`.
Gateway API: `GET /api/bots`, `POST /api/bots`.

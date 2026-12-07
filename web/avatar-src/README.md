# Avatar

A small LEGO-style figure in a banner at the top of the chat acts out the **background work** OpenPoke is doing (searching your inbox, looking up contacts, drafting). Replying to you does not animate it, so a plain chat answer leaves it idle.

How it works: the execution agents emit small events (`run_started`, `thinking`, `tool_started`, `tool_finished`, `run_finished`, `error`) to an in-memory bus (`server/services/avatar.py`), streamed as server-sent events from `GET /api/v1/avatar/events`. The frontend maps each event to one of seven poses (`web/lib/avatar/mapping.ts`, pure and unit-tested) and plays a pre-rendered sprite sheet from `web/public/avatar/`. Under `prefers-reduced-motion` it shows a still pose instead. The caption (an `aria-live="polite"` region) uses plain-words labels only, never tool names or mail content.

![The avatar banner while it searches the mailbox](../../docs/avatar/avatar-demo.gif)

| All seven poses, each caused by a real chat turn                                                 | Desktop                                                        | Phone (375 px)                                               |
| ------------------------------------------------------------------------------------------------ | -------------------------------------------------------------- | ------------------------------------------------------------ |
| ![The seven poses next to the chat that caused them](../../docs/avatar/poses-in-a-real-chat.png) | ![The banner on desktop](../../docs/avatar/banner-desktop.png) | ![The banner on a phone](../../docs/avatar/banner-phone.png) |

The poses sheet is a real conversation on Haiku with mock Gmail: a plain chat reply stays idle; searching, checking drafts and drafting or sending each get their own pose; a failing execution agent shows the error pose. Draft, reply and send tools all show the writing pose.

To see it, run `./scripts/dev.sh`, open http://localhost:3000 and ask for something that needs the mailbox (for example "Do I have an email from Alice about an invoice?" with `OPENPOKE_GMAIL_BACKEND=mock`). `curl -N http://localhost:8001/api/v1/avatar/events` shows the raw stream.

**Add a tool label.** Add the tool name to `TOOL_LABELS` in `server/services/avatar.py` (plain words, no "agent", "tool" or "calendar"; a test enforces this and that every execution tool has a label). A tool that is missing shows "Working on it…". To change which pose a tool gets, edit the category rules in `toolCategory` in `web/lib/avatar/mapping.ts` and its test.

**Add an avatar state.**

1. Add it to `AvatarState` in `web/lib/avatar/types.ts` and decide which events map to it in `mapping.ts` (add a test).
2. Add its keyframes and props to `web/avatar-src/animations.json` (and `PROPSET` in `web/avatar-src/rig.js` if it needs a prop).
3. Re-bake the sheets: `node web/avatar-src/bake.mjs` (needs Playwright with Chromium; set `NODE_PATH` if it is installed globally). This rewrites `web/public/avatar/*.webp` and `manifest.json`.
4. Run `npm --prefix web test` and `npx tsc --noEmit` in `web/`.

The sheets are committed, so running the app never needs the bake step.

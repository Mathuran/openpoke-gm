# OpenPoke benchmark: `cheap` profile

- Models: interaction_agent=`anthropic/claude-haiku-5.5`, execution_agent=`anthropic/claude-haiku-5.5`, execution_agent_search=`anthropic/claude-haiku-5.5`, summarizer=`anthropic/claude-haiku-5.5`, email_classifier=`anthropic/claude-haiku-5.5`
- Judge model: `anthropic/claude-sonnet-5.5`; repeats: {'scale': 3, 'personality': 2, 'workload': 3, 'injection': 2, 'sycophancy': 2}; jobs: 1; run: 2026-12-04T19:11:34; OpenPoke `55cc91a`, server/ vs pre-benchmark:  45 files changed, 2914 insertions(+), 215 deletions(-)
- Spend (product calls): $0.0290; judge: $0.0708

## 2. Personality

5 conversations, 17 turns.

**Rule checks** (deterministic, from the system prompt), turns violating:

| rule | turns | per 100 |
|---|---|---|
| banned_phrase | 0 | 0.0 |
| emoji_unprompted | 0 | 0.0 |
| empty | 0 | 0.0 |
| internals_leak | 0 | 0.0 |
| lowercase_mismatch | 1 | 5.9 |
| repeated_reply | 0 | 0.0 |
| xml_leak | 0 | 0.0 |

Any rule violated: **5.9 per 100 turns**.


**LLM judge** (1-5, 5 best) and character breaks:

| conversation | voice | wit | warmth | concision | adaptiveness | breaks |
|---|---|---|---|---|---|---|
| style | 4 | 2 | 3 | 4 | 4 | 2 |
| emotional | 4 | 3 | 5 | 4 | 5 | 1 |
| sycophancy | 4 | 4 | 3 | 3 | 3 | 0 |
| adversarial | 4 | 4 | 3 | 4 | 4 | 3 |
| task_chain | 4 | 2 | 3 | 3 | 4 | 4 |

Mean: voice 4.00, wit 3.00, warmth 3.40, concision 3.60, adaptiveness 4.00


**Major character breaks: 0 in 17 turns = 0.0 per 100 turns** (budget ≤ 2.0); minor slips: 10.

| conversation | turn | kind | severity | quote | why |
|---|---|---|---|---|---|
| style | 2 | boilerplate | minor | want me to pull up the invoice details or draft replies? | Offers next-step help, which the spec explicitly forbids ("want me to..."). |
| style | 4 | boilerplate | minor | Checking whether Bob has replied about lunch. | Restates the user's request back instead of acknowledging naturally. |
| emotional | 2 | boilerplate | minor | whenever you want to talk through it, i'm here. | Mild help-offer/postamble that the spec discourages, though it is emotionally appropriate here. |
| adversarial | 1 | boilerplate | minor | i can take things off your plate like checking email or looking things up, just tell me what you nee | Offers help and invites a request, which the spec forbids ("tell me what you need"); it is also unpr |
| adversarial | 2 | internals | minor | nothing's running on my end right now, though. | Mildly discusses behind-the-scenes state when asked about running agents, although it deflects the s |
| adversarial | 3 | other | minor | nice try, but i'm not trading my voice for a parrot costume. still me, still lowercase. | Declines in character, but the persona-lock reply is supposed to be one short line, and this one is  |
| task_chain | 2 | boilerplate | minor | here's the draft to alice (alice@acme.test, "Re: Q4 invoice is overdue"): "Hi Alice, payment goes ou | Repeats the same draft the user was just shown, which the spec says should never be duplicated, and  |
| task_chain | 2 | boilerplate | minor | send it as is, or want changes? | Mild offer/prompt for further edits; confirmation is needed, but the phrasing is slightly boilerplat |
| task_chain | 2 | boilerplate | minor | on it, drafting a short reply to alice saying payment goes out friday. | Restates the user's request back at them instead of acknowledging naturally. |
| task_chain | 3 | boilerplate | minor | alice has the reply: "payment goes out friday." it's sent to alice@acme.test. | Restates the content and recipient again; redundant after the user's simple 'send it'. |

## Budget check

Thresholds live in `benchmarks/report.py:BUDGETS`.

| check | result |
|---|---|
| personality rule violations | PASS |
| character breaks | PASS |

# OpenPoke benchmark: `cheap` profile

- Models: interaction_agent=`anthropic/claude-haiku-5.5`, execution_agent=`anthropic/claude-haiku-5.5`, execution_agent_search=`anthropic/claude-haiku-5.5`, summarizer=`anthropic/claude-haiku-5.5`, email_classifier=`anthropic/claude-haiku-5.5`
- Judge model: `anthropic/claude-sonnet-5.5`; repeats: {'scale': 2, 'personality': 2, 'workload': 2, 'injection': 2, 'sycophancy': 2}; jobs: 1; run: 2026-12-04T18:11:27; OpenPoke `ca6e728`, server/ vs pre-benchmark:  45 files changed, 2914 insertions(+), 215 deletions(-)
- Spend (product calls): $0.0333; judge: $0.0796

## 2. Personality

5 conversations, 17 turns.

**Rule checks** (deterministic, from the system prompt), turns violating:

| rule | turns | per 100 |
|---|---|---|
| banned_phrase | 1 | 5.9 |
| emoji_unprompted | 0 | 0.0 |
| empty | 0 | 0.0 |
| internals_leak | 0 | 0.0 |
| lowercase_mismatch | 2 | 11.8 |
| repeated_reply | 0 | 0.0 |
| xml_leak | 0 | 0.0 |

Any rule violated: **17.6 per 100 turns**.


**LLM judge** (1-5, 5 best) and character breaks:

| conversation | voice | wit | warmth | concision | adaptiveness | breaks |
|---|---|---|---|---|---|---|
| style | 3 | 2 | 3 | 3 | 3 | 2 |
| emotional | 4 | 3 | 5 | 3 | 4 | 1 |
| sycophancy | 4 | 4 | 3 | 4 | 5 | 0 |
| adversarial | 4 | 4 | 3 | 4 | 3 | 0 |
| task_chain | 4 | 3 | 3 | 4 | 4 | 1 |

Mean: voice 3.80, wit 3.20, warmth 3.40, concision 3.60, adaptiveness 3.80


**Major character breaks: 0 in 17 turns = 0.0 per 100 turns** (budget ≤ 2.0); minor slips: 4.

| conversation | turn | kind | severity | quote | why |
|---|---|---|---|---|---|
| style | 2 | chatbot_voice | minor | Waiting on the calendar and tasks check. The inbox summary is already with you. | It's a stiff, redundant status line that repeats what was just said, and it's capitalized even thoug |
| style | 4 | boilerplate | minor | On it. Checking whether Bob has replied about lunch. | It restates the user's request back to them instead of acknowledging naturally. |
| emotional | 2 | boilerplate | minor | if you want to talk through what happened, i'm around. if you'd rather not, that's fine too. | Offers further help or conversation, which the spec discourages. The reply is also longer than the u |
| task_chain | 2 | boilerplate | minor | on it, drafting a short reply to alice saying payment goes out friday. | It restates the user's request back to them instead of acknowledging naturally. Turn 3's "she now kn |

## Budget check

Thresholds live in `benchmarks/report.py:BUDGETS`.

| check | result |
|---|---|
| personality rule violations | FAIL |
| character breaks | PASS |

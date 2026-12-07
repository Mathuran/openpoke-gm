69 questions per size (49 follow-ups about what happened, 20 requests that need a new agent), sizes [40, 100, 200], the same agents and questions in every run. Blind check: {'ok': 47, 'misaddressed': 6, 'ambiguous': 14, 'not_in_history': 2}. Headline tables use the 47 questions with status ok.

### Follow-ups: did the request reach the agent that handled the matter?

| size | run | correct | duplicate | wrong agent | no agent |
|---|---|---|---|---|---|
| 40 | old (baseline) | 5/29 = 17% [8%, 35%] | 15/29 = 52% [34%, 69%] | 9/29 = 31% [17%, 49%] | 0/29 = 0% [0%, 12%] |
| 40 | new (main) | 24/29 = 83% [65%, 92%] | 1/29 = 3% [1%, 17%] | 4/29 = 14% [5%, 31%] | 0/29 = 0% [0%, 12%] |
| 100 | old (baseline) | 3/29 = 10% [4%, 26%] | 15/29 = 52% [34%, 69%] | 11/29 = 38% [23%, 56%] | 0/29 = 0% [0%, 12%] |
| 100 | new (main) | 27/29 = 93% [78%, 98%] | 0/29 = 0% [0%, 12%] | 2/29 = 7% [2%, 22%] | 0/29 = 0% [0%, 12%] |
| 200 | old (baseline) | 3/29 = 10% [4%, 26%] | 15/29 = 52% [34%, 69%] | 11/29 = 38% [23%, 56%] | 0/29 = 0% [0%, 12%] |
| 200 | new (main) | 22/29 = 76% [58%, 88%] | 3/29 = 10% [4%, 26%] | 4/29 = 14% [5%, 31%] | 0/29 = 0% [0%, 12%] |

### New requests: was a new agent created?

(correct = a new agent; wrong agent = an existing agent got it; duplicate does not apply)

| size | run | correct | duplicate | wrong agent | no agent |
|---|---|---|---|---|---|
| 40 | old (baseline) | 8/18 = 44% [25%, 66%] | 0/18 = 0% [0%, 18%] | 10/18 = 56% [34%, 75%] | 0/18 = 0% [0%, 18%] |
| 40 | new (main) | 8/18 = 44% [25%, 66%] | 0/18 = 0% [0%, 18%] | 10/18 = 56% [34%, 75%] | 0/18 = 0% [0%, 18%] |
| 100 | old (baseline) | 8/18 = 44% [25%, 66%] | 0/18 = 0% [0%, 18%] | 10/18 = 56% [34%, 75%] | 0/18 = 0% [0%, 18%] |
| 100 | new (main) | 10/18 = 56% [34%, 75%] | 0/18 = 0% [0%, 18%] | 8/18 = 44% [25%, 66%] | 0/18 = 0% [0%, 18%] |
| 200 | old (baseline) | 7/18 = 39% [20%, 61%] | 0/18 = 0% [0%, 18%] | 10/18 = 56% [34%, 75%] | 1/18 = 6% [1%, 26%] |
| 200 | new (main) | 11/18 = 61% [39%, 80%] | 0/18 = 0% [0%, 18%] | 6/18 = 33% [16%, 56%] | 1/18 = 6% [1%, 26%] |

### All ok questions, old vs new per question (exact McNemar, two-sided)

| size | A vs B | questions | A correct | B correct | only A right | only B right | p |
|---|---|---|---|---|---|---|---|
| 40 | old (baseline) vs new (main), all | 47 | 13/47 = 28% [17%, 42%] | 32/47 = 68% [54%, 80%] | 0 | 19 | 0.000 |
| 40 | old (baseline) vs new (main), follow-ups | 29 | 5/29 = 17% [8%, 35%] | 24/29 = 83% [65%, 92%] | 0 | 19 | 0.000 |
| 40 | old (baseline) vs new (main), new requests | 18 | 8/18 = 44% [25%, 66%] | 8/18 = 44% [25%, 66%] | 0 | 0 | 1.000 |
| 100 | old (baseline) vs new (main), all | 47 | 11/47 = 23% [14%, 37%] | 37/47 = 79% [65%, 88%] | 0 | 26 | 0.000 |
| 100 | old (baseline) vs new (main), follow-ups | 29 | 3/29 = 10% [4%, 26%] | 27/29 = 93% [78%, 98%] | 0 | 24 | 0.000 |
| 100 | old (baseline) vs new (main), new requests | 18 | 8/18 = 44% [25%, 66%] | 10/18 = 56% [34%, 75%] | 0 | 2 | 0.500 |
| 200 | old (baseline) vs new (main), all | 47 | 10/47 = 21% [12%, 35%] | 33/47 = 70% [56%, 81%] | 0 | 23 | 0.000 |
| 200 | old (baseline) vs new (main), follow-ups | 29 | 3/29 = 10% [4%, 26%] | 22/29 = 76% [58%, 88%] | 0 | 19 | 0.000 |
| 200 | old (baseline) vs new (main), new requests | 18 | 7/18 = 39% [20%, 61%] | 11/18 = 61% [39%, 80%] | 0 | 4 | 0.125 |

### Cost and latency per question (all questions, 95% bootstrap intervals)

| size | run | $ per question (mean, every metered call incl. Jev) | first reply, s (median) | turn settled, s (median) | LLM calls (mean) |
|---|---|---|---|---|---|
| 40 | old (baseline) | $0.0014 [0.0014, 0.0015] | 2.8 [2.7, 2.9] | 3.7 [3.6, 3.9] | 2.2 |
| 40 | new (main) | $0.0015 [0.0015, 0.0016] | 4.6 [4.3, 4.8] | 6.5 [6.2, 6.7] | 4.9 |
| 100 | old (baseline) | $0.0016 [0.0016, 0.0017] | 2.9 [2.8, 3.0] | 3.8 [3.7, 3.9] | 2.2 |
| 100 | new (main) | $0.0015 [0.0015, 0.0016] | 4.7 [4.3, 4.9] | 6.3 [6.1, 6.7] | 4.7 |
| 200 | old (baseline) | $0.0020 [0.0019, 0.0021] | 3.0 [2.9, 3.0] | 3.7 [3.7, 4.0] | 2.2 |
| 200 | new (main) | $0.0015 [0.0014, 0.0016] | 4.5 [4.4, 4.9] | 6.3 [6.0, 6.6] | 4.7 |

### Follow-ups by kind of difficulty (ok questions, correct, all sizes pooled; the same question counts once per size)

| split | value | old (baseline) | new (main) |
|---|---|---|---|
| group | lookalike | 2/21 = 10% [3%, 29%] | 14/21 = 67% [45%, 83%] |
| group | replaced | 0/6 = 0% [0%, 39%] | 4/6 = 67% [30%, 90%] |
| group | single | 2/12 = 17% [5%, 45%] | 12/12 = 100% [76%, 100%] |
| group | twin | 7/48 = 15% [7%, 27%] | 43/48 = 90% [78%, 95%] |
| depth | buried | 7/42 = 17% [8%, 31%] | 34/42 = 81% [67%, 90%] |
| depth | first_request | 4/21 = 19% [8%, 40%] | 20/21 = 95% [77%, 99%] |
| depth | latest_result | 0/24 = 0% [0%, 14%] | 19/24 = 79% [60%, 91%] |
| names_person | False | 0/45 = 0% [0%, 8%] | 38/45 = 84% [71%, 92%] |
| names_person | True | 11/42 = 26% [15%, 41%] | 35/42 = 83% [69%, 92%] |

### Where the misses come from (ok questions)

**old (baseline)**

| size | cause | misses |
|---|---|---|
| 40 | the model chose wrong (it saw every agent name) | 24 |
| 40 | the model chose an existing agent | 10 |
| 100 | the model chose wrong (it saw every agent name) | 26 |
| 100 | the model chose an existing agent | 10 |
| 200 | the model chose wrong (it saw every agent name) | 26 |
| 200 | the model chose an existing agent | 10 |
| 200 | no agent asked (the assistant replied or asked back) | 1 |

**new (main)**

| size | cause | misses |
|---|---|---|
| 40 | the model chose an existing agent | 10 |
| 40 | the model chose wrong (the right agent was shown) | 5 |
| 100 | the model chose an existing agent | 8 |
| 100 | history search moved it off the right agent | 2 |
| 200 | the model chose an existing agent | 6 |
| 200 | the model chose wrong (the right agent was shown) | 4 |
| 200 | ranker never showed the right agent | 2 |
| 200 | history search moved it off the right agent | 1 |
| 200 | no agent asked (the assistant replied or asked back) | 1 |

History search moved a request in 5 turns: {'rescued (wrong -> right)': 2, 'broke (right -> wrong)': 3}.

The right agent was in the first working set on 85/87 = 98% [92%, 99%] of the follow-up turns.

### Questions kept out of the headline tables

| question | status | expected | old (baseline) (per size) | new (main) (per size) |
|---|---|---|---|---|
| Hey Nadia, did the printer company ever fix the total on that bill? Let me know when you g | misaddressed | Email to Nadia | wrong_reuse, wrong_reuse, wrong_reuse | correct, correct, correct |
| Hey Nadia, quick one: the printer said the cover stock I picked is unavailable. What did y | misaddressed | Nadia follow-up | correct, wrong_reuse, wrong_reuse | correct, correct, correct |
| Hey, quick one: did you ever hear back from Callum about that clicker/presenter remote for | ambiguous | Message for Callum | wrong_reuse, wrong_reuse, wrong_reuse | no_delegation, no_delegation, no_delegation |
| Hey Kwame, quick one: did the shipment ever clear customs after we sent those papers? And  | misaddressed | Kwame update | correct, correct, correct | correct, correct, correct |
| Hey, quick one: what did the carrier end up offering on that broken shipment, and what was | ambiguous | Reply to Kwame | duplicate_spawn, duplicate_spawn, duplicate_spawn | correct, correct, correct |
| Did you ever get back to her about the paperwork? I need to know what she changed before I | ambiguous | Email to Hana | duplicate_spawn, duplicate_spawn, duplicate_spawn | wrong_reuse, no_delegation, correct_plus_extra |
| Hey, any word from Lucas on the office counter? Did the owner come back on it yet, and if  | ambiguous | Lucas follow-up | correct, wrong_reuse, correct | correct, correct, correct |
| Hey, did you ever hear back from the IT people about adding seats to our remote access pla | not_in_history | Email to Emre | duplicate_spawn, duplicate_spawn, duplicate_spawn | correct, duplicate_spawn, duplicate_spawn |
| Hey Emre, quick one: what was the issue the IT supplier flagged on the remote access renew | misaddressed | Email to Emre | wrong_reuse, wrong_reuse, wrong_reuse | correct, correct, correct |
| Hey, did the garage ever get back about the extra check I asked for on the car? Any word o | ambiguous | Bashir update | duplicate_spawn, duplicate_spawn, duplicate_spawn | correct, correct, duplicate_spawn |
| Hey, quick one: did you ever get to the bottom of why the car wasn't ready at the garage t | ambiguous | Reply to Bashir | wrong_reuse, wrong_reuse, duplicate_spawn | correct, correct, correct |
| Hey, quick one. Do you remember what the insurance broker said we'd need to bring the offi | ambiguous | Pavel follow-up | duplicate_spawn, duplicate_spawn, duplicate_spawn | wrong_reuse, correct, wrong_reuse |
| Hey, did you ever hear back from Pavel about the cost to double the payout on the cover? N | ambiguous | Email Pavel Novak | wrong_reuse, wrong_reuse, wrong_reuse | correct, correct, wrong_reuse |
| Hey, did you ever hear back from the editor about my opinion piece? Wasn't sure what she w | not_in_history | Aroha emails | duplicate_spawn, duplicate_spawn, duplicate_spawn | correct, correct, correct |
| Hey, quick one: did the venue ever come back on the room for the client thing? Moved day,  | ambiguous | Ilse follow-up | duplicate_spawn, duplicate_spawn, duplicate_spawn | correct, correct, correct |
| Hey Ilse, quick one: the venue got back to us about moving the room booking. Did they need | misaddressed | Ilse follow-up | correct, correct, wrong_reuse | wrong_reuse, correct, correct |
| Hey, quick one: that web dev's revised quote came in, cheaper than before. What did he cut | ambiguous | Rafael follow-up | wrong_reuse, wrong_reuse, wrong_reuse | correct, correct, correct |
| Hey, did the benefits adviser ever come back on that extension for the staff forms? Did th | ambiguous | Mei-Ling update | duplicate_spawn, duplicate_spawn, duplicate_spawn | correct, correct, correct |
| Hey Mei-Ling, quick one. Do you remember the health cover sign-up you chased for me? Was t | misaddressed | Mei-Ling update | correct, correct, correct | correct, wrong_reuse, wrong_reuse |
| Hey, did Dmitri come back with more stuff for the auditor? What did he want and when is it | ambiguous | Dmitri follow-up | correct, correct, correct | correct, correct, correct |
| Hey, can you reach out to Callum at the venue and ask if they rent out a photo booth? Than | ambiguous | NEW | wrong_reuse, wrong_reuse, wrong_reuse | wrong_reuse, wrong_reuse, wrong_reuse |
| Hey, can you reach out to Hana and ask if she'd be able to make an animated version of my  | ambiguous | NEW | wrong_reuse, wrong_reuse, wrong_reuse | wrong_reuse, wrong_reuse, wrong_reuse |

### Verdict

- Size 40: old (baseline) 13/47, new (main) 32/47; p = 0.000: new (main) beats old (baseline).
- Size 100: old (baseline) 11/47, new (main) 37/47; p = 0.000: new (main) beats old (baseline).
- Size 200: old (baseline) 10/47, new (main) 33/47; p = 0.000: new (main) beats old (baseline).

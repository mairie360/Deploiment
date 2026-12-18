# ADR 0003: An AI agent to judge the findings of Compliance_API

- Status: **proposed** (MAIR-1365, study only: no code, no decision taken before the review)
- Date: 2026-12-18
- Tickets: MAIR-1365 (this note), MAIR-1364 (the list the agent would read),
  MAIR-1362 (log collection), MAIR-1363 (declaration of the logs), epic MAIR-615

## Context

Logs reach Cockpit after a masking by precise patterns (`logMasking`, a copy of
Compliance_API's `masking-patterns.yaml`). A precise pattern misses what nobody
foresaw. MAIR-1364 makes Compliance_API scan the stored logs with **broad**
patterns and **list** every case in the compliance journal (kind of data, source,
date, masked line), without erasing anything: a person reads the list.

The question of this note: should an AI agent read that list, decide for each case
whether it is personal data and whether it must be erased, and propose new masking
patterns?

What is fixed by the rest of the platform:

- Compliance_API is deterministic and no data leaves the instance (its `CLAUDE.md`).
  An agent changes that promise, so the choice of the model is a choice about
  who sees the lines.
- The journal never holds a value (kind, place, date, masked excerpt). The agent
  would receive the masked excerpts only, not the original lines.
- Erasing a log line in Cockpit is irreversible, and a wrong erasure destroys a
  security trace (IP addresses are kept on purpose, decision of 2026-10-08).
- A subprocessor must be declared in `compliance/<org>/subprocessors.yaml` and on
  the legal pages, and `scripts/check-compliance.py` refuses an undeclared host or
  egress rule.
- The instance machines are small (`DEV1-M` in `Infra/orgs/mairie360/terraform.tfvars`,
  4 GB of RAM to confirm in the Scaleway catalogue) and already run the whole platform.

## Options

| Option | For | Against |
|---|---|---|
| A. Local model (Mistral open weights) in the instance | No new subprocessor, nothing leaves the instance, same promise as today | A model that judges reliably needs far more memory than the machine has left (order of several GB for a small quantised model, estimate, to measure); a CPU-only answer takes seconds to minutes per case; one more workload to run and update |
| B. Provider declared as a subprocessor, in France or the EU | No RAM on the instance, better quality, nothing to run | A new data flow out of the instance (masked excerpts, still possibly personal), a declaration on the legal pages, a cost per call, a dependency on a network call |
| C. No agent: the human reads the list | Nothing new to declare or run | The list grows with the logs: reading it does not scale |
| D. Agent that only proposes patterns, never decides on a case | Smaller blast radius, the output is a diff to review | Still needs a model, so A or B anyway |

## Recommendation

1. **Do C first, then B restricted to D.** MAIR-1364 ships the list. Read it for a
   few weeks to learn what the broad patterns actually catch: how many cases, how many
   false positives. Without these figures the cost and the usefulness of an agent
   are guesses.
2. If the volume justifies an agent, use a **provider already declared as a
   subprocessor** (Scaleway, which hosts the instances and Cockpit, offers hosted
   models in France: to verify, with the price and the retention terms of the
   requests, before any choice), rather than a local model. A local model does not
   fit the memory of an instance machine (estimate); it stays an option for a
   mairie that forbids any outside call, on its own machine.
3. The agent **proposes, a person decides**. At the start it may only (a) classify a
   case (personal data or not, with its reason) and (b) propose a masking pattern as
   a change request on the Compliance_API and chart copies. It erases nothing.
4. Automatic erasure is a later step, per kind of data, after enough human-validated
   decisions show the agent agrees with the reviewers (the threshold is the
   mairie's call, not fixed here).

## What the agent receives and what is recorded

- Input: the masked excerpt, the kind of data the broad pattern matched, the source
  (service, container) and the date. Never an original line, a user id, or a token.
- Every decision goes to the compliance journal like the other events: case,
  verdict, reason in a sentence, model name and version, the person who validated it.
  The journal keeps no value, so the reason must not quote one.
- A proposed pattern is a change to both `masking-patterns.yaml` (Compliance_API) and
  `logMasking.patterns` (this chart); `scripts/check-masking-patterns.py` keeps them equal.

## When the agent is unavailable or hesitates

- Unavailable (network, quota, provider outage): the cases stay in the list, unjudged.
  Nothing is erased, nothing is dropped, the next scan tries again. The compliance
  service must not fail its other jobs (scan, erasure of an account) because the
  agent is down.
- Hesitates (low confidence, answer out of format, two answers that differ on a
  second ask): the case is marked `to review` and goes to a person. An agent answer
  that is not valid, parseable output counts as hesitation, never as "not personal".
- The default for any doubt is to keep the line and ask a person: a line kept too long
  is a smaller harm than a security trace erased.

## Consequences if accepted

- Declare the provider in `subprocessors.yaml` (purpose, location, hosts) and on the
  legal pages before the first call, plus its egress rule (`egressFQDNs`).
- A data protection impact review by the mairie: the excerpts may still hold personal
  data the patterns missed, which is the very reason for the agent.
- Costs and latency to measure on the real volume of the list, with a cap on calls
  per scan so that a leak in the logs cannot turn into a large bill.

## Open questions

- Real size of the list once MAIR-1364 runs (no figure exists today).
- Price, region and retention terms of the candidate provider's hosted models.
- Whether a mairie that refuses any outside call needs the local option on a dedicated machine.

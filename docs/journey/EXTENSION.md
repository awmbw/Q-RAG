# Question clusters, passage networks and MILP scalability

**Research extension · November 28, 2026**

Open `/journey/extension` or select **◆ New extension** in the original journey header. From that page, **Back to Chapter 4** returns to the same chapter you were reading. It covers the two MILP questions, the new retrieval pipeline, and two sets of measured results. This page reads saved research tables and has two illustrative controls. The original ten chapters and the historical in-site reference bundle are the November 12 edition. The maintained Markdown references include this extension.

## The two MILP questions

**What gets minimized or maximized?** The solver minimizes one energy score, `−relevance + 0.2 × redundancy − 0.2 × complementarity`. Increasing relevance or complementarity helps lower it. Increasing repetition raises it. The count or token limit is a constraint. The benchmark evaluates the generator's answer after selection; that answer F1 never enters the MILP objective.

**How does MILP scale?** With *n* candidates, the model has *n* binary decisions, up to *n(n−1)/2* continuous pair variables and three linking constraints for each pair. The number of potential pairs goes from 300 at 25 candidates to 4,950 at 100. The five selected passages stay fixed. The solver can return a valid group before it proves that group optimal. The matched reanalysis reports certification, solve time and the remaining optimality gap on 30 common questions per dataset at 25/50/100 candidates. [Paired results](../RESEARCH_PROGRESS_REPORT.md#matched-milp-scalability-reanalysis)

## What the extension means by reuse

A **question cluster** groups development questions by their embeddings. A **centroid** is a representative unit vector for that group. The **cluster ID** identifies the local group inside a fitted artifact. The **cluster signature** fingerprints its centroid and candidate list. The current question has its own embedding for matching and its own **query signature** that hashes the exact text and embedding recipe. These enable traceability even when two queries use the same shortlist.

Each cluster's training questions retrieve from the same corpus. Their top hits vote into the cluster shortlist. For a new question, prioritize clusters by cosine similarity, use the highest-scoring cluster if it clears the threshold, optionally explore graph neighbors, then rank candidates against the current question and apply the requested cap. Existing MILP selects a group and Qwen answers the current question. Weak matches and undersized shortlists use ordinary hybrid search. There is a separate explicit fallback for a missing artifact. The graph uses shared names and titles to propose additional candidates. It stores passage–entity connections, downweights common names and limits expansion to one hop with a maximum number of additions. The earlier question-specific complementarity graph still supplies selection scores.

The [pilot](../RESEARCH_PROGRESS_REPORT.md#paired-pilot-on-cluster-retrieval) measures four conditions on identical held-out questions. Stronger shortcut latency on one dataset came with lower evidence recall. Graph neighbors reached the final pools frequently when routing succeeded, but the pilot did not show improved answer F1. These results support leaving hybrid as the default. The bounded benchmark is a first test of topic routing with only 100 training queries per dataset. A deployment with repeated query intents could behave differently and would need its own evaluation.

## Try or reproduce it

- [Service commands](../SERVICE_GUIDE.md#cluster-based-corpus-queries) give an API example using fictional sources.
- [Technical foundations](../TECHNICAL_FOUNDATIONS.md#cluster-routing-passage-networks-and-milp-scaling) explain the maths and implementation.
- [Frozen pilot config](../../configs/extensions/cluster_retrieval_v1.json) and [compact evaluation receipt](../research_report/evidence/cluster_retrieval_20261128.json) identify the inputs, implementation and per-question outcomes.
- The saved result page is served by FastAPI without inference. Run `node scripts/check_cluster_extension.cjs` with the existing journey development tools to check that the controls and displayed numbers agree with the receipts.

The historical journey can be rebuilt in a separate checkout at `1a5371104874f5001e7c738a05a485a9cad2c2f3`. On the current checkout, pass that revision to `node scripts/check_journey.cjs` to validate the immutable bundle against its original sources. Extend the new page and current Markdown independently.

## Verification

The real local API check ingested four fictional passages, used hybrid fallback before a cluster artifact existed, fitted two question clusters and completed `cluster` and `cluster_graph` queries. Both routes returned “India” for the direct birthplace question with its source available. An initial two-passage multi-hop check returned `Noanswer` under both ordinary hybrid fallback and cluster retrieval after the common three-candidate pool missed the biography. This illustrates the difference between pipeline completion and finding the right evidence. The separate indexed fixture verifies that the network adds a candidate through a shared name and skips a high-degree hub.

The extension's tables and controls passed DOM checks. HTTP verification covered the installed loopback container and cold reading. The wheel includes the extension files and result data. The previous saved job and status counts matched after updating the container. Chrome attachment reported a missing network policy before loading the preview, leaving desktop and mobile visual appearance unverified.

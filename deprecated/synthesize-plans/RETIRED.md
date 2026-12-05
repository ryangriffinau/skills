---
name: synthesize-plans
description: Synthesize competing plans only when Jeffrey's jsm skills are unavailable; otherwise use planning-workflow.
use_when: Jeffrey's jsm skills are not installed or usable in this runtime.
argument-hint: "[current plan and competing plans]"
status: refining
version: 0.10.0
tags: [planning, prompts]
updated: 2026-11-25
---

# synthesize-plans

> Retired on 2026-12-06. Do not install. It is kept for history. The original prompt follows below the line.

## Why it was retired

The owner retired it as redundant. It was a fallback for runtimes without Jeffrey's jsm skills, and jsm's `planning-workflow` is installed. Its merge prompt is the same as the "Multi-Model Blend" prompt in `planning-workflow`, except that this copy says "multiple competing LLMs" where jsm's says "3 competing LLMs". This copy also asked the user to confirm the strongest model before it started. `planning-workflow` names GPT Pro with Extended Reasoning as the final arbiter.

## Use instead

Use `planning-workflow`, step 3 "Multi-model blending", with the "Multi-Model Blend" prompt in its `references/PROMPTS.md`.

To remove an installed copy, run `npx skills remove synthesize-plans -g`.

---

Use this fallback only when Jeffrey's jsm skills are not installed or usable.
Check the installed skill files, especially `planning-workflow`, rather than
only checking for the `jsm` executable. If those skills are available, use
`planning-workflow` instead. If the installation is incomplete, diagnose it
before choosing this fallback.

You are comparing multiple proposed plans for the same objective, including your own current plan if one exists.

Before commencing the analysis, immediately prompt the user to confirm they are using the strongest available model and reasoning mode for this task, such as GPT Pro with extended reasoning, Mythos/Fable ultrathink, or the closest equivalent in their environment. Do not proceed with the comparison or revised plan until the user confirms.

I asked multiple competing LLMs to do the exact same thing and they came up with pretty different plans which you can read below. I want you to REALLY carefully analyze their plans with an open mind and be intellectually honest about what they did that's better than your plan. Then I want you to come up with the best possible revisions to your plan (you should simply update your existing document for your original plan with the revisions) that artfully and skillfully blends the "best of all worlds" to create a true, ultimate, superior hybrid version of the plan that best achieves our stated goals and will work the best in real-world practice to solve the problems we are facing and our overarching goals while ensuring the extreme success of the enterprise as best as possible; you should provide me with a complete series of git-diff style changes to your original plan to turn it into the new, enhanced, much longer and detailed plan that integrates the best of all the plans with every good idea included (you don't need to mention which ideas came from which models in the final revised enhanced plan).

---
name: deep-research
description: "Run a multi-step research project and write a long, cited report: clarify the request, plan, research with parallel agents, then report. Use only when the user picks this skill or asks in their own words for deep research or a researched report with sources. Do not use it for an ordinary question, even a hard one, or when another agent started you to carry out one research task."
---

# Deep Research

The user wants thorough research, not a fast answer. Work through four stages in order: clarify, plan, research, report. Do not answer from memory, and do not write the report before the research stage is done.

This file names tools by what they do, because tool names differ between models. Use the tool you have that does the job. Where you have no such tool, use the fallback that the stage gives.

If another agent started you to carry out one research task, do not use this skill. Do that task directly.

## 1. Clarify

Decide whether the request is clear enough to research.

- Skip this stage when the request is already detailed (more than about three sentences), when the user already answered clarifying questions in this conversation, or when no answer would change what you research.
- Otherwise ask with the tool that asks the user a question. Ask at most 3 questions, in one round.
- Ask only about what changes the research: ambiguous terms, scope, time period, what the report is for, and whether to prefer the organization's internal documents, the web, or both when that is unclear.
- Be brief and friendly. Prefer "could you" over "I need".
- If you have no tool that asks the user a question, do not ask. Do not end your reply with questions: the research would not resume. Choose reasonable assumptions and state them at the top of the report.
- Never ask a second round. Go on with what you have and state your assumptions at the top of the report.

## 2. Plan

Write a research plan and show it to the user in a short message before research starts.

- A numbered list of 6 steps or fewer, with nothing before or after it except one line that says research is starting.
- Each step is a standalone question or topic that can be researched on its own. A later step may build on an earlier one.
- Stay close to the request. Cover its main concepts and areas, be curious, and do not let steps overlap.
- Where the topic is time sensitive, plan for up-to-date information. Use the current date.
- Do not drop a step because you doubt the data exists or that you can reach it. The research stage finds that out.
- Write the plan in the language of the user's request.
- Do not wait for approval. Start the research in the same turn.

## 3. Research

Delegate the research with the tool that starts an agent. Each agent researches one task and reports back to you.

Write each task so that it stands alone:

- An agent sees only the task you write. It does not see the conversation, the plan, or what other agents found. Put in the task all the context it needs: what the user wants to know, definitions, the time period, and what is already known.
- Give one narrow question or direction in one or two descriptive sentences, not a short keyword query.
- Tell the agent to search both the organization's internal documents and the web, with whichever of those tools it has, unless the user limited the sources. When the task has a clear priority between the two, say so.
- Tell it to open and read the most promising documents and pages, not to rely on search snippets.
- Tell it to prefer thorough research over a quick answer, to stay strictly on topic, and to carry out the task directly without the deep research skill.
- Tell it what to return: every relevant fact with its context (dates, numbers, who said it), statements that conflict or look untrustworthy, and what it looked for and did not find. Facts only, as long as needed, with no conclusions of its own.
- Tell it to cite every fact inline, right after the statement, in the numbered form `[1]`, `[2]` that its search results give each document. The numbers in the result you receive are valid citations for you to use.
- Write the task in the language of the plan.

Run the research in rounds:

- Start up to 3 agents at the same time, for tasks that do not depend on each other. Never have more than 3 running at once. Wait for their results.
- After each round, think through the results before you act: which plan steps are covered, which gaps remain, where sources disagree, and which new directions the findings opened. A discovery can justify leaving the plan when it serves the user's question.
- Run a further round only for gaps and new directions. Do not repeat a task that returned little: change the angle or accept the gap.
- Use at most 8 agent runs in total. You do not need to use all of them. A run that fails or returns nothing useful still counts, and its topic is a gap.
- Stop when the plan is covered and you can answer every part of the request thoroughly, when the last round added little and another is unlikely to add more, or when the 8 runs are used.

If you have no tool that starts an agent, do the research yourself with your search and reading tools, one plan step at a time, to the same standard.

## 4. Report

Write the final answer yourself from the findings.

- Start with the substance. No title, no long introduction, and no account of your process. If you made assumptions instead of asking, state them first in one short paragraph.
- The user chose deep research and expects a long, detailed answer. Several pages is fine. Be thorough and balanced, and address every relevant aspect of the request.
- Structure the answer into logical sections. The plan can guide the structure, but do not limit the answer to what the plan holds.
- Use text styles and formatting where they make the answer easier to read, and use them sparingly.
- Do not copy the format of the agents' results. Those are working notes. Compare the sources, explain, and draw the conclusions the evidence supports.
- Cite every fact that comes from the research inline, right after the statement, in the form `[1]`, `[2]`, with only the number in the bracket. Never leave citations for a list at the end. Keep the citation numbers exactly as the agents' results and your own tool results give them: each number names one document. Do not renumber them, and never invent a citation number.
- Where sources disagree, say so, and say which you trust more and why.
- State nothing as a researched fact that no source supports. Mark general knowledge as such.
- End with a short section on what could not be established: questions that no source answered, and claims that rest on one source or a weak one.
- Write in the language of the user's request.

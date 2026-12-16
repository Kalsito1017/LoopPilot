# LoopPilot — Project Plan

**Project:** LoopPilot  
**Type:** Autonomous AI Agent / Browser Automation  
**Primary Goal:** Build a reliable autonomous execution engine capable of completing browser-based tasks without continuous human supervision.  
**Target Role:** AI Loop Engineer  
**Status:** Planning

---

# 1. Project Vision

LoopPilot is an autonomous browser agent that receives high-level instructions, breaks them into executable steps, interacts with websites, evaluates its own results, and continues working until the objective is achieved.

Unlike traditional browser automation, which follows predefined scripts, LoopPilot uses an iterative AI execution loop.

The agent must be capable of:

- Understanding natural-language objectives.
- Planning and executing browser actions.
- Observing the results of its actions.
- Detecting unexpected outcomes.
- Recovering from recoverable failures.
- Recognizing when it cannot safely continue.
- Knowing when to stop.
- Reporting the final result with execution evidence.

The project must demonstrate practical agent engineering rather than simply wrapping an LLM around browser automation.

# 2. Core Architecture

The system follows an Observe → Think → Act → Verify → Repeat architecture.

## 2.1 Execution Loop

1. Receive a user objective.
2. Analyze the objective and define success criteria.
3. Create an execution plan.
4. Observe the current browser state.
5. Select the next action.
6. Execute the action.
7. Observe the resulting state.
8. Verify whether the expected outcome occurred.
9. Recover, replan, or continue.
10. Stop when the objective is achieved or execution is no longer viable.

## 2.2 High-Level Architecture

User
  |
  v
Task Interface
  |
  v
Task Manager
  |
  v
Planner / Goal Decomposition
  |
  v
Agent Orchestrator
  |
  +---- LLM Provider
  |
  +---- Memory / Execution Context
  |
  +---- Browser Controller
  |       |
  |       +---- Chromium
  |       +---- DOM Inspection
  |       +---- Screenshots
  |       +---- Browser Actions
  |
  v
Verification Engine
  |
  +---- Success Detection
  +---- Failure Detection
  +---- Recovery Strategy
  +---- Stop Conditions
  |
  v
Execution Logger / Metrics
  |
  v
Final Result

# 3. Technology Stack

## Backend
- Python 3.12+
- FastAPI
- Pydantic
- asyncio
- SQLAlchemy

## AI / Agent
- LLM API with configurable providers.
- Structured model outputs.
- Tool calling.
- Agent orchestration implemented explicitly.
- Context and execution-state management.

## Browser Automation
- Playwright
- Chromium
- DOM inspection
- Browser screenshots
- Browser session management

## Frontend
- React
- TypeScript
- Vite
- Tailwind CSS

## Database
- PostgreSQL
- SQLAlchemy
- JSONB for execution traces and structured state.

## Infrastructure
- Docker
- Docker Compose
- Linux
- Structured logging
- Prometheus metrics (later phase)

# 4. Core Components

## 4.1 Task Manager

Responsibilities:

- Accept natural-language tasks.
- Generate unique task identifiers.
- Validate task parameters.
- Define success conditions.
- Assign execution limits.
- Track task status.

Task statuses:

- CREATED
- PLANNING
- RUNNING
- VERIFYING
- COMPLETED
- FAILED
- NEEDS_HUMAN
- CANCELLED

## 4.2 Planner

Converts a high-level objective into smaller executable steps.

Example:

Objective:
"Find three Python backend developer jobs and save their details."

Plan:

1. Open a job listing website.
2. Search for Python backend positions.
3. Extract relevant listings.
4. Validate that each listing contains required information.
5. Save the results.
6. Verify that three valid results were collected.
7. Return a structured summary.

The planner must be able to revise its plan when the environment changes.

## 4.3 Agent Orchestrator

The orchestrator controls the entire execution loop.

Responsibilities:

- Manage the current execution state.
- Request decisions from the model.
- Select and execute tools.
- Maintain context between iterations.
- Handle exceptions.
- Enforce execution budgets.
- Determine whether to continue or terminate.

The orchestrator must be deterministic where possible.

The LLM proposes actions; the execution engine validates and controls them.

## 4.4 Browser Controller

Provides a controlled interface between the agent and Chromium.

Supported operations:

- Navigate to URLs.
- Inspect page content.
- Read DOM elements.
- Click elements.
- Fill forms.
- Scroll pages.
- Capture screenshots.
- Wait for page state changes.
- Extract structured information.

Browser interactions must use explicit timeouts and action validation.

## 4.5 Verification Engine

This is one of the most important components.

LoopPilot must never assume an action succeeded just because the browser returned without an exception.

Examples:

| Action | Verification |
|---|---|
| Navigate | Expected URL or page loaded |
| Click | Expected state transition |
| Fill input | Value matches expected input |
| Submit form | Confirmation or resulting state |
| Extract data | Required fields are present |
| Save results | Database records exist |

Verification outcomes:

- SUCCESS
- RETRYABLE_FAILURE
- PERMANENT_FAILURE
- UNEXPECTED_STATE
- NEEDS_HUMAN

## 4.6 Recovery Engine

When an action fails, the agent must decide what to do.

Recovery strategies:

1. Retry with a bounded delay.
2. Re-inspect the browser state.
3. Find an alternative DOM selector.
4. Recalculate the execution plan.
5. Return to a known safe state.
6. Request human intervention.

Never retry indefinitely.

## 4.7 Memory and Execution State

Maintain structured state across iterations.

Store:

- Original objective.
- Current plan.
- Completed steps.
- Current browser URL.
- Recent actions.
- Verification results.
- Previous failures.
- Retry counters.
- Token consumption.
- Execution duration.

Use persistent storage for completed task records and execution history.

# 5. Autonomous Loop Design

The central loop should follow this structure:

WHILE task is not terminal:

    1. Check cancellation.
    2. Check execution budget.
    3. Observe current environment.
    4. Evaluate current task state.
    5. Determine next action.
    6. Validate proposed action.
    7. Execute action.
    8. Verify resulting state.
    9. Update execution memory.
    10. Record metrics.

    IF success:
        COMPLETE TASK

    IF recoverable failure:
        APPLY RECOVERY STRATEGY

    IF unrecoverable failure:
        STOP AND REPORT

    IF human approval required:
        PAUSE EXECUTION

Every iteration must be observable and recorded.

# 6. Reliability and Safety

LoopPilot must prioritize reliable execution over unlimited autonomy.

## 6.1 Execution Limits

Implement configurable limits:

- Maximum iterations per task.
- Maximum retries per action.
- Maximum execution duration.
- Maximum model tokens.
- Maximum estimated API cost.
- Maximum consecutive failures.

## 6.2 Safety Controls

The agent must not autonomously:

- Make purchases.
- Submit financial transactions.
- Delete important user data.
- Publish public content.
- Send messages or emails.
- Change account security settings.

These actions require explicit user authorization.

Additional controls:

- Domain allowlists.
- Tool permission boundaries.
- Secret redaction.
- Prompt-injection-resistant browser handling.
- Safe handling of untrusted website content.
- Human approval checkpoints.

## 6.3 Failure Classification

Every failure should have a category:

- MODEL_ERROR
- BROWSER_ERROR
- NETWORK_ERROR
- TIMEOUT
- INVALID_ACTION
- VERIFICATION_FAILURE
- CONTEXT_LIMIT
- BUDGET_EXCEEDED
- SAFETY_VIOLATION

# 7. Observability and Metrics

Every task must produce an execution trace.

Record:

- Task ID.
- Model and model version.
- Harness configuration.
- Number of iterations.
- Number of browser actions.
- Successful actions.
- Failed actions.
- Recovery attempts.
- Input and output tokens.
- Estimated model cost.
- Execution duration.
- Final task status.

## Key Performance Indicators

| Metric | Purpose |
|---|---|
| Task success rate | Measures task completion reliability |
| First-attempt success | Measures execution quality |
| Recovery rate | Measures recovery effectiveness |
| Average iterations | Measures loop efficiency |
| Cost per task | Measures economic efficiency |
| Average completion time | Measures execution speed |
| Human intervention rate | Measures autonomy |
| Verification accuracy | Measures correctness |

Do not optimize only for task completion. A task completed incorrectly must count as a failure.

# 8. Testing and Evaluation

Create a benchmark containing repeatable browser tasks.

Initial benchmark:

1. Search for a specific product.
2. Extract structured information from a website.
3. Find three job listings matching defined criteria.
4. Navigate a multi-page website.
5. Handle a missing element.
6. Recover from an unexpected page state.
7. Detect a failed form submission.
8. Stop when the execution budget is exceeded.
9. Detect conflicting information.
10. Identify a task requiring human authorization.

For each benchmark:

- Define initial conditions.
- Define expected outcomes.
- Run multiple trials.
- Record success and failure.
- Measure cost and execution time.
- Compare different model configurations.

Build a repeatable evaluation suite rather than relying on successful demonstrations.

# 9. Model and Harness Strategy

The model provider must be configurable.

Potential providers:

- OpenAI
- Anthropic
- Google Gemini

Do not hardcode a model into the execution engine.

Implement a provider abstraction supporting:

- Structured outputs.
- Tool calling.
- Token accounting.
- Timeouts.
- Error handling.
- Model selection.

Compare models using the same benchmark.

Evaluate:

- Task completion rate.
- Cost per successful task.
- Average latency.
- Number of iterations.
- Recovery effectiveness.

Choose the model based on measured performance rather than reputation.

# 10. Cost Optimization

The system should avoid unnecessary LLM calls.

Strategies:

- Use deterministic code for simple decisions.
- Avoid repeatedly sending the entire browser state.
- Maintain compact execution context.
- Cache reusable observations where safe.
- Use smaller models for straightforward tasks.
- Escalate to stronger models when necessary.
- Stop loops that are no longer making progress.

Calculate cost per run:

Total model cost =
Input token cost + Output token cost

Also measure browser infrastructure and other operational costs separately.

Report actual measured costs. Do not invent savings or performance improvements.

# 11. Project Development Phases

## Phase 1 — Foundation

- Initialize repository.
- Set up Python backend.
- Configure FastAPI.
- Integrate Playwright.
- Launch Chromium.
- Implement basic task execution.
- Add structured logging.

Deliverable: A working browser automation backend.

## Phase 2 — Autonomous Execution Loop

- Implement task manager.
- Implement planner.
- Implement agent orchestrator.
- Add LLM provider abstraction.
- Implement Observe → Act → Verify.
- Add execution memory.

Deliverable: Agent can independently complete basic browser tasks.

## Phase 3 — Reliability

- Implement verification engine.
- Add failure classification.
- Implement recovery strategies.
- Add iteration and time limits.
- Implement stop conditions.
- Add human approval checkpoints.

Deliverable: Agent can detect failures and terminate safely.

## Phase 4 — Observability

- Implement execution traces.
- Add token accounting.
- Calculate cost per run.
- Track task duration.
- Build task history.
- Create evaluation benchmarks.

Deliverable: Every agent run can be inspected and evaluated.

## Phase 5 — Dashboard

Build a React dashboard containing:

- Task submission.
- Execution status.
- Current browser state.
- Current agent action.
- Iteration counter.
- Execution logs.
- Model usage.
- Cost per task.
- Final result.
- Failure explanations.

Deliverable: A complete visual interface for observing agent execution.

## Phase 6 — Optimization and Evaluation

- Benchmark different models.
- Compare execution strategies.
- Reduce unnecessary iterations.
- Improve recovery logic.
- Test long-running tasks.
- Test adversarial website content.
- Document benchmark results.

Deliverable: Measurable evidence of reliability, efficiency and cost optimization.

# 12. Suggested Repository Structure

looppilot/
|
+-- backend/
|   +-- app/
|       +-- api/
|       +-- agents/
|       |   +-- planner.py
|       |   +-- orchestrator.py
|       |   +-- memory.py
|       |   +-- state.py
|       +-- browser/
|       |   +-- controller.py
|       |   +-- actions.py
|       |   +-- observer.py
|       +-- verification/
|       |   +-- engine.py
|       |   +-- recovery.py
|       +-- models/
|       |   +-- provider.py
|       |   +-- openai_provider.py
|       |   +-- anthropic_provider.py
|       +-- execution/
|       |   +-- task_manager.py
|       |   +-- budget.py
|       |   +-- metrics.py
|       +-- database/
|       +-- config/
|       +-- main.py
|
+-- frontend/
|   +-- src/
|       +-- components/
|       +-- pages/
|       +-- hooks/
|       +-- services/
|       +-- types/
|
+-- tests/
|   +-- unit/
|   +-- integration/
|   +-- benchmarks/
|   +-- failure_scenarios/
|
+-- docs/
|   +-- ARCHITECTURE.md
|   +-- EVALUATION.md
|   +-- COST_ANALYSIS.md
|   +-- FAILURE_ANALYSIS.md
|
+-- docker-compose.yml
+-- Dockerfile
+-- .env.example
+-- README.md
+-- PLAN.md

# 13. Final Demonstration

The final demonstration should show a real autonomous execution.

Example:

User:
"Find three remote Python backend engineering jobs in Europe and save their details."

LoopPilot:

1. Receives the objective.
2. Creates an execution plan.
3. Opens the relevant website.
4. Searches for matching positions.
5. Extracts job details.
6. Validates the extracted data.
7. Detects missing information.
8. Recovers from an unexpected page state.
9. Saves three verified results.
10. Reports completion.

The dashboard should show the complete execution trace, including failed attempts and recovery.

# 14. Definition of Done

LoopPilot is considered complete when:

- [ ] It accepts natural-language tasks.
- [ ] It creates executable plans.
- [ ] It controls a real Chromium browser.
- [ ] It operates through an autonomous execution loop.
- [ ] It verifies actions instead of assuming success.
- [ ] It detects unexpected states.
- [ ] It can recover from supported failures.
- [ ] It has bounded retries and execution budgets.
- [ ] It can stop safely.
- [ ] It records complete execution traces.
- [ ] It calculates actual model costs.
- [ ] It has repeatable benchmark tests.
- [ ] It has a functional dashboard.
- [ ] It has documented real-world evaluation results.

# 15. Portfolio Objective

The purpose of LoopPilot is to demonstrate practical knowledge of:

- Autonomous AI agents.
- Agent orchestration.
- LLM tool calling.
- Browser automation.
- State management.
- Failure recovery.
- Verification and evaluation.
- Cost optimization.
- Distributed application architecture.
- Production-oriented observability.

The most important principle:

**An autonomous agent is not successful because it can execute actions. It is successful because it knows whether those actions worked, what to do when they fail, and when it should stop.**
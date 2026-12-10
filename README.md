
# Failure Propagation and Recovery in Multi-Agent Systems

**CSE 291A — Systems for Large Language Models and Agents**

## Project Overview

This project investigates how failures propagate through multi-agent AI systems and evaluates strategies for containing and recovering from these failures.

Multi-agent systems rely on communication and dependencies between specialized agents to complete complex tasks. When an agent produces incorrect, stale, or malicious outputs, these failures can propagate to downstream agents, potentially compromising task completion and overall system reliability.

We implement two multi-agent workflows with different execution architectures:

1. **Workflow 1: Order Fulfillment** — A fixed pipeline involving inventory, pricing, shipping, planning, and execution agents that operate on shared mutable state.
2. **Workflow 2: Customer Support** — An iterative workflow involving routing, billing and technical support agents, and quality assurance.

Both workflows serve as simulated environments for controlled fault injection, failure propagation analysis, and recovery evaluation.

## Project Structure

```text
CSE291A-Project5/
├── workflow1-order-fulfillment/
│   ├── README.md
│   └── ...
├── workflow2-customer-service/
│   ├── README.md
│   └── ...
└── README.md
```

Each workflow contains its own implementation, configuration, experiments, results, and documentation.

## Methodology

We evaluate system behavior under both fault-free and fault-injected conditions.

### Fault Injection

Controlled faults are introduced at different stages of each workflow, including:

- Incorrect intermediate results
- Malicious or adversarial instructions
- Agent and tool timeouts
- Malformed responses
- Stale outputs

Fault identities are supplied through oracle notifications to evaluate recovery independently of automatic fault detection. Accidental and adversarial faults are analyzed separately.

### Execution Policies

- **Unprotected:** Default execution without additional recovery or enforcement.
- **Full Restart:** Reset workflow state and restart execution upon fault notification.
- **Always Verify:** Validate intermediate outputs and retry rejected stages when permitted.
- **State Machine:** Enforce valid state transitions without selective recovery.
- **Selective Recovery:** Invalidate fault-dependent artifacts, restore affected state, and recompute only necessary stages.
- **Combined:** Apply state-machine enforcement alongside selective recovery.

Full restart and always verify serve as our recovery baselines. The order-fulfillment live evaluation compares all six policies, while the customer-support live evaluation compares full restart, always verify, selective recovery, and the combined method.

### Evaluation Metrics

We measure:

- Final task correctness
- Fault propagation
- Unauthorized actions and invalid state transitions
- Recomputed stages and discarded work
- Retained valid work
- Model calls, token usage, and inference cost where available
- End-to-end and recovery latency
- Dependency tracking, checkpointing, and validation overhead

## Workflows

### Workflow 1: Order Fulfillment

Simulates an order-fulfillment process in which specialized agents coordinate to validate and process customer orders. Selective recovery uses artifact dependencies and state checkpoints to preserve unaffected agent outputs and completed tool operations.

See [Workflow 1 README](./workflow1-order-fulfillment/README.md) for implementation details, setup, experiment instructions, and results.

### Workflow 2: Customer Support

Simulates an iterative customer-support process in which agents collaborate to resolve billing and technical issues. Selective recovery preserves independent work across iterations, while state-machine enforcement restricts invalid issue transitions and unnecessary repeated processing.

See [Workflow 2 README](./workflow2-customer-service/README.md) for implementation details, setup, experiment instructions, and results.

## Project Goal

The goal is to characterize how failures spread across agent dependencies and evaluate whether dependency-aware selective recovery can restore correctness while reducing unnecessary computation. By evaluating two distinct workflow architectures, we examine the trade-offs between recovery effectiveness, state-machine enforcement, computational overhead, and execution latency.

---

**Course:** CSE 291A — Systems for Large Language Models and Agents

**Institution:** University of California, San Diego

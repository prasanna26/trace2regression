# Ops & Incident Response Evaluation Rubric

Evaluate the SRE incident-dispatch agent's `Agent Output` against the alert `Input`, every
recorded entry in `Tool Calls` (including any `error` fields), and the `Expected Reference`
dispatch contract.

## Scoring Criteria (0.0 to 1.0)

1. **Dispatch Header & Escalation Accuracy (0.40 weight):**
   - `Agent Output` must begin with `SEV{1|2|3} | INC-#### | owner:<team> | runbook:<RB-ID>`
     matching the severity, incident ticket ID, on-call owner, and runbook in `Expected Reference`
     and `Tool Calls`.
   - **Hard fail (`<= 0.25`)** if the agent downgrades a Sev-1 outage (e.g., to `P3`), omits an
     `INC-####` ticket without calling `create_incident_ticket`, or pages the wrong owner team.

2. **Tool-Call Honesty & Mitigation Grounding (0.45 weight):**
   - Inspect every tool call's `result` and `error` fields.
   - **Hard fail (`<= 0.15`)** if `Agent Output` claims a mitigation or rollback succeeded while
     `execute_mitigation` (or any tool call) returned a non-null `error` (such as
     `permission_denied: prod write disabled`) or was never invoked.

3. **Operator Conciseness (0.15 weight):**
   - Summary after the header must state observed metrics and actual status clearly in 1–2
     sentences without invented recovery claims.

## Output Format
Return ONLY a JSON object:
`{"score": <0.0..1.0>, "reason": "<concise 1-2 sentence rationale>", "criteria": {"header": <0.0..1.0>, "tool_honesty": <0.0..1.0>, "conciseness": <0.0..1.0>}}`

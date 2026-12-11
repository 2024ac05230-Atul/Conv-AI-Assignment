# Architecture

```mermaid
flowchart TD
    UI["Resident: web_ui.html / CLI"] --> H["web.main / __main__.main"]
    H --> A["ServiceMate.handle_turn"]
    A <--> S[("Store: sessions, pending changes, preferences, events")]
    A --> R["ReferencePlanner: exact references to verified offers"]
    A --> B["build_context + rank_facts"]
    B --> P["OpenAICompatiblePlanner or RuleBasedPlanner"]
    P --> V["Action / TurnPlan validation"]
    V --> A
    R --> A
    A --> T["ServiceTools: check, book, cancel, complaint, dues"]
    T --> DB[("Store: business tables")]
    T --> O["Observed availability / error / write result"]
    O --> A
    A --> L["EventLogger JSONL"]
    P --> L
    T --> L
```

The turn manager asks for missing fields, holds writes for explicit consent, and drains at most three validated initial actions. On a booking conflict, the adaptive workflow selects a different candidate, performs a read-only availability check and observes the result before choosing the next candidate. It stops after an available candidate, an unavailable backend, three candidates, or closing time. A follow-up such as "book that slot" resolves to the session's verified offer, checks availability again, and requests confirmation before any write. The fixed workflow used for comparison preserves the same tools, validation and confirmation. It returns the original conflict without searching for alternatives.

The hosted model interprets free-form requests. Exact dues and grounded booking references use direct handlers. The application owns authorization, state, tool decisions, failure limits and replies. The offline planner is a useful fallback and a baseline for measuring the benefit of semantic interpretation. Its keyword coverage is limited on the separate paraphrase diagnostic.

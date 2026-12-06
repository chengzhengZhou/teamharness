# Convention Profile

A system's interface style and database constraints differ from system to system. Before designing, establish the target system's convention profile so the design stays consistent with that system's reality. Never impose another system's conventions on this one.

## Resolution Order

1. Consult relevant documented conventions via the project and global knowledge indexes, and reconcile them with current code and project constraints.
2. Infer from the target system's real code and database schema.
3. If still unclear and it affects a contract or table structure, ask (blocking). Otherwise apply a sensible default and mark it `assumed`.

At a cross-system touchpoint, follow the provider system's interface convention.

## Interface Conventions Checklist

- Protocol and style: REST / RPC / gRPC / GraphQL / message / event.
- Naming: path style, method naming, field naming (camelCase / snake_case).
- Error model: error-code system, protocol status mapping, exception structure, unified response wrapper, retryability and side-effect semantics.
- Field semantics: request field locations, required vs nullable vs omitted, defaults, nested types, enum/date/time/decimal formats.
- Pagination and sorting conventions.
- ID strategy: auto-increment / UUID / snowflake / business ID.
- Idempotency: whether required, key placement/scope/window, duplicate results, and same-key/different-payload behavior.
- Auth: authentication and authorization mechanism, required headers/tokens, tenant and resource scope; never record actual credentials.
- Versioning: how interface versions are expressed, backward compatibility for added/changed fields and consumers.
- Synchronous calls: endpoint/signature conventions, timeout budgets, retries, and handling unknown outcomes.
- Messages/events (only when applicable): topic and event naming, envelope/IDs, payload versioning, partition/order scope, delivery semantics, acknowledgement, deduplication/replay, retries and dead-letter/recovery conventions.

## Database Conventions Checklist

- Naming: table names, field names, index names.
- Mandatory audit fields: e.g. `create_time`, `update_time`, `creator`, `operator`.
- Soft-delete convention: flag field vs hard delete.
- Charset and collation.
- Index conventions: primary key, business uniqueness, composite index ordering, supported query patterns, and validation evidence.
- Relationship and lifecycle rules: reference integrity, retention/archival/deletion, sensitive data handling.
- Large-table / sharding rules: partitioning, sharding key.
- Migration constraints: online change limits, non-null/default transitions, old/new application coexistence, backfill and validation requirements, and irreversible change/recovery constraints.

## Recording

- Write the convention snapshot actually used this round into the design document (section 2: 系统约定剖面), marking each item `confirmed` or `assumed` and referencing source IDs, repository/document-relative locators, and inspected versions from section 1.3. Confirm contract-affecting uncertainty before the final output; do not bypass P0/P1 questions by labeling them `assumed`.
- Add protocol-specific and lifecycle/recovery rows only when applicable; reference unchanged conventions rather than reproducing unrelated checklists.
- For newly discovered reusable conventions, record a knowledge write-back suggestion (section 11) for Archive or `domain-knowledge`, not an edit. Distinguish verified existing conventions from proposed conventions that need implementation and validation before becoming current facts.

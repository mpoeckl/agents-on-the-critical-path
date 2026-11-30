# ADR-0010: One SQL engine family in both zones

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P10, P12 |

## Context

The solution needs transactional operational data, retrieval over approved documents (vector and full-text search with access filters) and a tamper-evident decision log. A state change and its log entry must commit in one local transaction. The local zone runs on Azure Local, where many cloud data services are not available.

## Decision

- **Local zone:** SQL Server 2025 on Azure Local, enabled by Azure Arc for inventory and security, holds the operational store, the retrieval index and the decision log. The operational store and the decision log are separate schemas of one database, so that a state change and its audit record commit together. It is an ordinary database whose audit record tables are ledger tables; a ledger database would admit only ledger tables.
- **Cloud zone:** Azure SQL Database holds the exchange store with its outbox.
- Retrieval uses ordinary tables, because ledger tables support neither the vector data type nor full-text indexes. It combines exact vector search after attribute filtering with full-text search over plain-text segments with an explicit language. Embeddings use the generally available single-precision vector type, which allows at most 1,998 dimensions; the embedding model role stays within that limit. Half-precision vectors and the approximate vector index are preview features and stay off.
- The decision log uses ledger tables, which SQL Server 2022 and later and Azure SQL Database support.

## Consequences

- One engine, one skill set and one set of tools for data, retrieval and audit.
- Local availability (availability groups across data centres) and backups are the operator's responsibility; native database backups keep working without Azure connectivity.
- Very large retrieval corpora may later need the approximate vector index or a dedicated search service.
- SQL Server 2025 and Azure SQL Database share T-SQL and ledger tables but are different products; features, limits and support are checked per product. The cloud zone needs only ledger tables.
- A change of the embedding model rebuilds the retrieval index before the new model serves queries.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Azure AI Search for retrieval | Not available on Azure Local |
| A separate vector database | A second engine to operate, secure and back up |
| SQL Managed Instance enabled by Azure Arc in the local zone | Not equivalent: it lacks full-text search and extensible key management, which retrieval and the HSM-held keys need, and its support for ledger tables and the vector data type was not established. To be reconsidered only with release-specific evidence for every required feature; not supported on K3s |
| A document or key-value store | No ledger tables and no single transaction with the relational state |

---

Reviewed and curated with the help of AI.
